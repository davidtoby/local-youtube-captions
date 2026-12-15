"""Transcribe a local WAV with Qwen3-ASR and its MLX forced aligner."""

import json
import sys
import wave
from datetime import UTC, datetime
from pathlib import Path

from mlx_qwen3_asr import transcribe
from mlx_qwen3_asr.writers import _format_timestamp_srt, _join_subtitle_tokens, group_subtitle_segments


def write_qwen_srt(result, audio_ms, destination):
    if not result.segments:
        raise ValueError("Qwen3-ASR 没有返回带时间轴的字幕。")
    cues = group_subtitle_segments(result.segments, language=result.language, text=result.text)
    previous_end = 0
    pending = []
    number = 0
    with destination.open("w", encoding="utf-8") as output:
        for index, cue in enumerate(cues):
            start_ms = round(cue["start"] * 1000)
            end_ms = round(cue["end"] * 1000)
            next_cue = cues[index + 1] if index + 1 < len(cues) else None
            next_start = round(next_cue["start"] * 1000) if next_cue else audio_ms
            if start_ms == end_ms and next_cue and next_start == start_ms:
                next_end = round(next_cue["end"] * 1000)
                if next_end >= next_start:
                    # Hold the text until the shared start has a usable interval.
                    pending.append(cue)
                    print(json.dumps({
                        "event": "qwen_srt_timing_merge",
                        "time": datetime.now(UTC).isoformat(timespec="seconds"),
                        "stage": "qwen-srt-output",
                        "cue": index + 1,
                        "next_cue": index + 2,
                        "start_ms": start_ms,
                        "old_end_ms": end_ms,
                        "next_end_ms": next_end,
                        "audio_duration_ms": audio_ms,
                    }, separators=(",", ":")), file=sys.stderr, flush=True)
                    continue
            if start_ms == end_ms and previous_end <= start_ms:
                # Preserve the aligned start and neighboring cues. Infer at most
                # one second of display time from the free space after this cue.
                inferred_end = min(next_start, audio_ms, start_ms + 1000)
                if inferred_end > start_ms:
                    print(json.dumps({
                        "event": "qwen_srt_timing_repair",
                        "time": datetime.now(UTC).isoformat(timespec="seconds"),
                        "stage": "qwen-srt-output",
                        "cue": index + 1,
                        "start_ms": start_ms,
                        "old_end_ms": end_ms,
                        "end_ms": inferred_end,
                        "previous_end_ms": previous_end,
                        "next_start_ms": next_start,
                        "audio_duration_ms": audio_ms,
                    }, separators=(",", ":")), file=sys.stderr, flush=True)
                    end_ms = inferred_end
            start = _format_timestamp_srt(start_ms / 1000)
            end = _format_timestamp_srt(end_ms / 1000)
            text = cue["text"]
            if pending:
                text = _join_subtitle_tokens([*pending, cue], language=result.language)
                pending.clear()
            number += 1
            output.write(f"{number}\n{start} --> {end}\n{text}\n\n")
            previous_end = end_ms


def main():
    model, aligner, audio, directory, language = sys.argv[1:]
    output = Path(directory)

    def progress(event):
        if event.get("event") == "chunk_completed" and isinstance(event.get("progress"), (float, int)):
            print(f"local-captions-progress:{event['progress']:.4f}", flush=True)

    result = transcribe(
        audio, model=model, forced_aligner=aligner, return_timestamps=True,
        language={"auto": None, "en": "English", "zh": "Chinese"}[language],
        on_progress=progress,
    )
    if result.truncated:
        raise ValueError("Qwen3-ASR 的转写遇到输出长度限制。")
    with wave.open(audio, "rb") as wav:
        audio_ms = round(1000 * wav.getnframes() / wav.getframerate())
    write_qwen_srt(result, audio_ms, output / "normalized.srt")
    code = {"english": "en", "chinese": "zh", "mandarin": "zh", "cantonese": "yue"}.get(
        result.language.casefold(), result.language
    )
    (output / "language.txt").write_text(code, encoding="utf-8")


if __name__ == "__main__":
    main()
