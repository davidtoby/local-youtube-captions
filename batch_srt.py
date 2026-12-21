"""Create a synchronized bilingual SRT from existing captions or audio."""

import argparse
import hashlib
import json
import math
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from datetime import UTC, datetime
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from context_translation import flatten, gemma_request, local_gemma, polish_and_translate
from model_config import ASR_NAMES, CACHE, DEFAULTS, GEMMA_MODELS, QWEN_ALIGNER, QWEN_PYTHON, QWEN_REPOS, cached_snapshot, providers
from translation import EnglishToChinese
from youtube_captions import (
    AUDIO, NATIVE_DUAL, NATIVE_PARTIAL, SOURCES, native_languages, native_pair_source, timecode, youtube_captions,
)

TIMED_STAGES = {"captions": "captionsMs", "download": "downloadMs", "prepare": "prepareMs", "save": "publishMs"}

ROOT = Path(__file__).resolve().parent
ARGOS = ROOT / ".local/translate-en_zh-1_9"
TIMECODE = r"[0-9]{2,}:[0-5][0-9]:[0-5][0-9],[0-9]{3}"
TIMING = re.compile(rf"({TIMECODE}) --> ({TIMECODE})")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


@dataclass(frozen=True)
class Cue:
    start: str
    end: str
    text: str


def youtube_url(value):
    url = urlsplit(value)
    host = url.netloc.lower()
    query = parse_qs(url.query)
    identifier = ""
    if url.scheme == "https":
        if host == "youtu.be":
            identifier = url.path.lstrip("/")
        elif host in {"www.youtube.com", "youtube.com", "m.youtube.com"}:
            if url.path == "/watch":
                identifiers = query.get("v", [])
                identifier = identifiers[0] if len(identifiers) == 1 else ""
            elif url.path.startswith("/shorts/"):
                identifier = url.path.removeprefix("/shorts/")
    if not VIDEO_ID.fullmatch(identifier):
        raise argparse.ArgumentTypeError("请输入单条 YouTube HTTPS 视频链接。")
    return f"https://www.youtube.com/watch?v={identifier}"


def run(*arguments):
    subprocess.run(arguments, check=True)


def download_audio(url, job):
    print("获取 YouTube 音轨…", flush=True)
    for name, checks in (("source", ()), ("retry", ("--check-formats",))):
        metadata = job / f"{name}.json"
        try:
            result = subprocess.run(
                ("yt-dlp", "--ignore-config", "--no-playlist", "--retries", "0",
                 "--fragment-retries", "0", "--extractor-retries", "0",
                 "--abort-on-unavailable-fragments", "--no-simulate", *checks,
                 "--no-progress", "-f", "bestaudio", "-o", str(job / f"{name}.%(ext)s"),
                 "--print-to-file", "after_move:%(.{filepath,duration})j", str(metadata),
                 "--", url),
                check=True, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            )
        except FileNotFoundError as error:
            raise RuntimeError("执行字幕任务的 Mac 缺少 yt-dlp。请运行 brew install yt-dlp。") from error
        except subprocess.CalledProcessError as error:
            diagnostics = error.stderr or ""
            if diagnostics:
                print(diagnostics, file=sys.stderr, end="", flush=True)
            forbidden = re.search(r"(?im)^ERROR:.*HTTP Error 403\b", diagnostics)
            if not checks and forbidden:
                print("YouTube 音轨返回 HTTP 403，重新检查可用音轨并重试一次…", flush=True)
                continue
            if forbidden or checks:
                raise RuntimeError(
                    "YouTube 拒绝下载音轨（HTTP 403），检查候选音轨后重试仍失败。"
                    "请在执行字幕任务的 Mac 上检查版本，必要时运行 brew upgrade yt-dlp。"
                ) from error
            raise RuntimeError("YouTube 音轨提取失败。可用 --file 处理已有的本地音视频。") from error
        if result.stderr:
            print(result.stderr, file=sys.stderr, end="", flush=True)
        source = json.loads(metadata.read_text(encoding="utf-8"))
        return Path(source["filepath"]), source.get("duration")


def audio_duration(audio):
    with wave.open(str(audio), "rb") as wav:
        return wav.getnframes() / wav.getframerate()


def normalize_audio(source, audio, youtube):
    metadata = json.loads(subprocess.check_output((
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,start_time:format=duration", "-of", "json",
        str(source),
    )))
    if not metadata.get("streams"):
        raise ValueError("源文件没有可用音轨。")
    stream = metadata["streams"][0]
    print(f"源音轨 {stream['codec_name']}，起点 PTS {stream.get('start_time', '未知')} 秒", flush=True)
    timeline = () if youtube else ("-start_at_zero",)
    run(
        "ffmpeg", "-nostdin", "-v", "error", "-copyts", *timeline, "-i", str(source),
        "-map", "0:a:0", "-af", "aresample=16000:async=1:first_pts=0",
        "-ac", "1", "-c:a", "pcm_s16le", str(audio),
    )
    return audio_duration(audio)


def whisper_runtime():
    launcher = shutil.which("whisper")
    if launcher is None:
        raise FileNotFoundError("未找到已安装的 OpenAI Whisper 命令。")
    with Path(launcher).open("rb") as script:
        header = script.readline(4096).decode("utf-8", errors="replace").strip()
    if not header.startswith("#!"):
        raise RuntimeError("无法从 whisper 命令获取其 Python 解释器。")
    return shlex.split(header[2:])


def asr_command(model, audio, output, language, checkpoint=None):
    if model in QWEN_REPOS:
        if not QWEN_PYTHON.is_file():
            raise FileNotFoundError("Qwen3-ASR 运行环境尚未安装。")
        weights = cached_snapshot(QWEN_REPOS[model])
        aligner = cached_snapshot(QWEN_ALIGNER)
        return (str(QWEN_PYTHON), str(ROOT / "transcribe_qwen.py"), str(weights),
                str(aligner), str(audio), str(output), language)
    path = checkpoint or CACHE / "whisper" / f"{model}.pt"
    if not path.is_file():
        raise FileNotFoundError(f"未找到本地 Whisper 权重：{path}")
    return (*whisper_runtime(), str(ROOT / "transcribe_mps.py"), str(path),
            str(audio), str(output), language, model)


def milliseconds(timecode):
    hours, minutes, seconds, millis = map(int, re.split(r"[:,]", timecode))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def read_srt(data, duration=None, *, stage="srt-read"):
    cues = []
    last_start = 0
    last_end = None
    limit = math.ceil(duration * 1000) + 40 if duration is not None else math.inf
    for index, block in enumerate(re.split(r"\n[ \t]*\n", data.decode("utf-8-sig").strip()), 1):
        lines = block.splitlines()
        timing = TIMING.fullmatch(lines[1]) if len(lines) >= 3 else None
        if timing is None or lines[0] != str(index):
            raise ValueError(f"SRT 第 {index} 条的编号或时间码不合法。")
        start, end = timing.groups()
        start_ms, end_ms = milliseconds(start), milliseconds(end)
        if not last_start <= start_ms < end_ms <= limit:
            reasons = []
            if start_ms < last_start:
                reasons.append("开始时间倒序")
            if start_ms == end_ms:
                reasons.append("时长为零")
            elif end_ms < start_ms:
                reasons.append("结束时间早于开始时间")
            if end_ms > limit:
                reasons.append("结束时间超过音轨")
            print(json.dumps({
                "event": "srt_invalid_timing",
                "time": datetime.now(UTC).isoformat(timespec="seconds"),
                "stage": stage,
                "cue": index,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "previous_start_ms": last_start if last_end is not None else None,
                "previous_end_ms": last_end,
                "audio_duration_ms": round(duration * 1000) if duration is not None else None,
                "reasons": reasons,
            }, ensure_ascii=False, separators=(",", ":")), file=sys.stderr, flush=True)
            raise ValueError(f"SRT 第 {index} 条{'、'.join(reasons)}（{start} → {end}）。")
        text = "\n".join(lines[2:]).strip()
        if not text:
            raise ValueError(f"SRT 第 {index} 条没有字幕文本。")
        cues.append(Cue(start, end, text))
        last_start = start_ms
        last_end = end_ms
    return cues


def write_srt(cues, texts):
    return "".join(
        f"{index}\n{cue.start} --> {cue.end}\n{text}\n\n"
        for index, (cue, text) in enumerate(zip(cues, texts, strict=True), 1)
    ).encode("utf-8")


def bilingual_lines(text):
    lines = text.splitlines()
    if len(lines) != 2 or not all(line.strip() for line in lines):
        raise ValueError("双语字幕必须每条包含一行英文和一行中文。")
    return lines


def fill_native_gaps(original, translate, report):
    pairs = [list(native_languages(cue.text)) for cue in original]
    missing = sum(not line for pair in pairs for line in pair)
    completed = 0
    for index, target in enumerate(("英文", "简体中文")):
        gaps = [pair for pair in pairs if not pair[index]]
        if not gaps:
            continue
        translated = translate([pair[1 - index] for pair in gaps], target,
                               lambda fraction: report((completed + fraction * len(gaps)) / missing))
        for pair, (_, line) in zip(gaps, translated, strict=True):
            pair[index] = line
        completed += len(gaps)
    return pairs


def publish(directory, stem, tracks):
    directory.mkdir()
    created = []
    try:
        for language, data in tracks.items():
            path = directory / f"{stem}.{language}.srt"
            with path.open("xb") as file:
                created.append(path)
                file.write(data)
            digest = hashlib.sha256(data).hexdigest()
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise OSError(f"写入后 SHA-256 不一致：{path}")
            print(f"{path}\n  SHA-256 {digest}", flush=True)
    except BaseException:
        for path in created:
            path.unlink()
        directory.rmdir()
        raise


def source_transcript(args, progress, timings=None):
    if args.transcript:
        if args.source_duration is None or not math.isfinite(args.source_duration) or args.source_duration <= 0:
            raise ValueError("远端转写没有有效的音轨时长。")
        if args.language == "auto":
            raise ValueError("远端转写没有提供语种。")
        cues = read_srt(args.transcript.read_bytes(), args.source_duration, stage="input-transcript")
        return args.transcript.stem, args.source_duration, args.language, cues, args.source_type

    if args.url:
        progress("captions")
        native = youtube_captions(args.url)
        if native:
            print(f"使用 YouTube 已有字幕 · {native.source} · {len(native.cues)} 条", flush=True)
            cues = [Cue(timecode(item.start_ms), timecode(item.end_ms), item.text) for item in native.cues]
            return args.url.rsplit("=", 1)[-1], native.duration, native.language, cues, native.source

    with tempfile.TemporaryDirectory(prefix="local-batch-captions-") as folder:
        job = Path(folder)
        if args.url:
            progress("download")
            source, video_duration = download_audio(args.url, job)
            stem = args.url.rsplit("=", 1)[-1]
        else:
            source = args.file.resolve(strict=True)
            video_duration = None
            stem = source.stem

        progress("prepare")
        normalized = job / "normalized.wav"
        duration = normalize_audio(source, normalized, youtube=bool(args.url))
        if video_duration is not None and not isinstance(video_duration, (int, float)):
            raise ValueError("无法读取 YouTube 视频时长。")
        if video_duration is not None and abs(video_duration - duration) > 1.0:
            raise ValueError(f"音轨 {duration:.3f}s，YouTube 视频 {video_duration}s，时长差超过 1 秒。")
        if args.report_progress:
            print(f"local-captions-duration:{duration:.3f}", flush=True)
        progress("transcribe")
        print(f"标准化音轨 {duration:.3f} 秒。开始 {ASR_NAMES[args.asr]} 转写与对齐…", flush=True)
        started = time.monotonic()
        run(*asr_command(args.asr, normalized, job, args.language, args.checkpoint))
        if timings is not None:
            timings["transcribeMs"] = int((time.monotonic() - started) * 1000)
        original = read_srt((job / "normalized.srt").read_bytes(), duration, stage=f"asr:{args.asr}")
        language = (job / "language.txt").read_text(encoding="utf-8").strip()
        return stem, duration, language, original, AUDIO


def batch(args):
    timings = {}
    current_stage = None
    stage_started = None

    def finish_stage(now):
        key = TIMED_STAGES.get(current_stage)
        if key:
            timings[key] = timings.get(key, 0) + int((now - stage_started) * 1000)

    def progress(stage):
        nonlocal current_stage, stage_started
        now = time.monotonic()
        finish_stage(now)
        current_stage, stage_started = stage, now
        if args.report_progress:
            print(f"local-captions-stage:{stage}", flush=True)

    def report_timings():
        finish_stage(time.monotonic())
        if args.report_progress and timings:
            print(f"local-captions-timing:{json.dumps(timings)}", flush=True)

    if args.output_dir.exists():
        raise FileExistsError(f"输出目录已存在：{args.output_dir}")
    if not args.output_dir.parent.is_dir():
        raise FileNotFoundError(f"输出目录的上级目录不存在：{args.output_dir.parent}")
    stem, duration, language, original, source = source_transcript(args, progress, timings)
    if source in {NATIVE_DUAL, NATIVE_PARTIAL}:
        source = native_pair_source(original)
    if args.report_progress:
        print(f"local-captions-source:{source}", flush=True)
        print(f"local-captions-duration:{duration:.3f}", flush=True)
    if language not in {"en", "zh", "yue"}:
        raise ValueError(f"识别到原声语种 {language}。当前支持英语和中文原声。")
    if args.asr_only:
        progress("save")
        publish(args.output_dir, stem, {"source": write_srt(original, (cue.text for cue in original))})
        (args.output_dir / "transcript.json").write_text(
            json.dumps({"language": language, "duration": duration, "sourceType": source}), encoding="utf-8"
        )
        report_timings()
        return

    if source == NATIVE_DUAL:
        lines = (cue.text for cue in original)
    else:
        provider = None
        request = None
        progress("translate")
        started = time.monotonic()
        if args.translator in GEMMA_MODELS:
            request = gemma_request(local_gemma(args.translation_model, model=args.translator))
            label = GEMMA_MODELS[args.translator][0]
        elif args.translator == "argos":
            label = "Argos Translate"
        else:
            provider = providers().get(args.translator)
            if not provider:
                raise ValueError("所选 API 模型未在本机配好。")
            label = provider["label"]

        def translation_progress(fraction):
            if args.report_progress:
                print(f"local-captions-progress:{fraction:.4f}", flush=True)

        def translate(texts, target, report):
            action = "校准原文并译成" if source == AUDIO else "将已有字幕译成"
            print(f"使用 {label} {action}{target}…", flush=True)
            if args.translator == "argos":
                if target == "英文":
                    raise ValueError("中文原声的英文翻译需要 Gemma 或 API 模型。")
                return list(zip(texts, EnglishToChinese(ARGOS).translate(texts), strict=True))
            return polish_and_translate(texts, target, request=request, provider=provider,
                                        progress=report, correct_source=source == AUDIO)

        if source == NATIVE_PARTIAL:
            lines = ("\n".join(pair) for pair in fill_native_gaps(original, translate, translation_progress))
        else:
            is_english = language == "en"
            target = "简体中文" if is_english else "英文"
            pairs = translate([flatten(cue.text) for cue in original], target, translation_progress)
            lines = (f"{text}\n{translated}" if is_english else f"{translated}\n{text}"
                     for text, translated in pairs)
        timings["translateMs"] = int((time.monotonic() - started) * 1000)

    bilingual = write_srt(original, lines)
    actual = read_srt(bilingual, duration, stage="bilingual-output")
    if [(cue.start, cue.end) for cue in actual] != [(cue.start, cue.end) for cue in original]:
        raise ValueError("输出字幕的时间轴不一致。")
    for cue in actual:
        bilingual_lines(cue.text)
    progress("save")
    publish(args.output_dir, stem, {"en-zh": bilingual})
    report_timings()
    print(f"双语字幕 {len(original)} 条 · {original[0].start} → {original[-1].end}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="本机 Whisper Large v3 转写和中英双语 SRT")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--url", type=youtube_url, help="单个 YouTube 视频的链接")
    source.add_argument("--file", type=Path, help="已有的本地音频或视频文件")
    source.add_argument("--transcript", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--asr-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--source-duration", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--source-type", choices=SOURCES, default=AUDIO, help=argparse.SUPPRESS)
    parser.add_argument("--output-dir", type=Path, required=True, help="尚未创建的输出目录")
    parser.add_argument("--asr", choices=ASR_NAMES, default=DEFAULTS["asr"], help="本地转写模型")
    parser.add_argument("--checkpoint", type=Path, help="指定所选 Whisper 模型的本地 .pt 文件")
    parser.add_argument("--language", choices=("auto", "en", "zh", "yue"), default="auto", help="原声语种")
    parser.add_argument("--translator", default=DEFAULTS["editor"],
                        help="校准与翻译模型，gemma、gemma-26b、argos 或 api:配置项")
    parser.add_argument("--translation-model", type=Path, help="Gemma 的本地模型目录")
    parser.add_argument("--report-progress", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        batch(args)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"字幕生成失败：{error}\n")


if __name__ == "__main__":
    main()
