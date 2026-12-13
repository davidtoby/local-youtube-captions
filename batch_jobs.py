"""Full-video jobs, model preferences, aligned SRT cache, and local exports."""

import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from batch_srt import ROOT, milliseconds, read_srt
from model_config import ASR_NAMES, DEFAULTS, asr_available, providers

STAGES = ("download", "prepare", "transcribe", "translate", "save")
STAGE_MARKER = "local-captions-stage:"
PROGRESS_MARKER = "local-captions-progress:"
DURATION_MARKER = "local-captions-duration:"
ERROR_MARKER = "字幕生成失败："
CACHE_FILE = "captions.json"
RUNTIME_RATES = {"large-v3": 0.60, "large-v3-turbo": 0.34, "qwen-0.6b": 0.14, "qwen-1.7b": 0.16}


def captions_for_overlay(path):
    cues = []
    for cue in read_srt(path.read_bytes()):
        en, zh = cue.text.splitlines()
        cues.append({"start": milliseconds(cue.start) / 1000,
                     "end": milliseconds(cue.end) / 1000, "en": en, "zh": zh})
    return cues


def save_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".writing-", delete=False) as temp:
        staged = Path(temp.name)
        try:
            json.dump(payload, temp, ensure_ascii=False, separators=(",", ":"))
            temp.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def export_srt(source, downloads, title, video_id):
    title = re.sub(r'[/\\:*?"<>|\x00-\x1f]', " ", title)
    title = " ".join(title.split()).strip(" .")
    title = title.encode()[:165].decode(errors="ignore").rstrip() or "YouTube"
    stem = f"{title} [{video_id}]"
    downloads.mkdir(parents=True, exist_ok=True)
    data = source.read_bytes()
    with tempfile.NamedTemporaryFile(dir=downloads, prefix=".subtitle-", delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(data)
            temp.close()
            for index in range(1, 1000):
                suffix = f" ({index})" if index != 1 else ""
                destination = downloads / f"{stem}{suffix}.en-zh.srt"
                try:
                    os.link(staged, destination)
                    return destination.name
                except FileExistsError:
                    if destination.is_file() and not destination.is_symlink() and destination.read_bytes() == data:
                        return destination.name
            raise OSError("文件名已被占用。")
        finally:
            staged.unlink(missing_ok=True)


class BatchJobs:
    def __init__(self, cache, downloads=None):
        self.cache = cache
        self.downloads = Path.home() / "Downloads" if downloads is None else downloads
        self.preferences = cache.parent / "caption-defaults.json"
        self.lock = threading.Lock()
        self.current = None
        self.worker = None
        self.process = None
        self.closed = False
        self.failures = {}

    def config(self):
        warning = None
        try:
            api = providers()
        except ValueError as error:
            api, warning = {}, str(error)
        editors = [{"id": "gemma", "label": "Gemma 4 E4B · 本机"}]
        editors.extend({"id": key, "label": entry["label"], "host": entry["host"]}
                       for key, entry in api.items())
        defaults = DEFAULTS | {"autoSave": True}
        try:
            saved = json.loads(self.preferences.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                defaults.update({key: value for key, value in saved.items() if key in defaults})
        except (OSError, ValueError):
            pass
        if not isinstance(defaults["asr"], str) or defaults["asr"] not in ASR_NAMES or not asr_available(defaults["asr"]):
            defaults["asr"] = DEFAULTS["asr"]
        if not isinstance(defaults["editor"], str) or defaults["editor"] not in {entry["id"] for entry in editors}:
            defaults["editor"] = DEFAULTS["editor"]
        if not isinstance(defaults["autoSave"], bool):
            defaults["autoSave"] = True
        return {"asrs": [{"id": key, "label": label, "available": asr_available(key)}
                         for key, label in ASR_NAMES.items()],
                "editors": editors, "defaults": defaults, "warning": warning}

    def _selection(self, values):
        config = self.config()
        settings = config["defaults"] | {key: values[key] for key in config["defaults"] if key in values}
        if not isinstance(settings["asr"], str) or settings["asr"] not in ASR_NAMES or not asr_available(settings["asr"]):
            raise ValueError("所选本地转写模型尚未就绪。")
        editors = {item["id"]: item["label"] for item in config["editors"]}
        if not isinstance(settings["editor"], str) or settings["editor"] not in editors:
            raise ValueError("所选校准翻译模型未配置。")
        if not isinstance(settings["autoSave"], bool):
            raise ValueError("自动保存选项无效。")
        return settings, editors[settings["editor"]]

    def save_defaults(self, values):
        settings, _ = self._selection(values)
        with self.lock:
            save_json(self.preferences, settings)
        return settings

    def _cached(self, video_id):
        track = self.cache / video_id / CACHE_FILE
        if not track.is_file():
            return None
        entry = json.loads(track.read_text(encoding="utf-8"))
        if isinstance(entry, list):
            return {"cues": entry, "file": f"{video_id}.en-zh.srt",
                    "asr": "large-v3", "editorLabel": "Gemma 4 E4B · 本机"}
        return entry

    def _estimate(self, job):
        if not job["duration"]:
            return {"percent": None, "etaSeconds": None}
        duration = job["duration"]
        rates = (
            4 + min(100, duration * 0.018),
            1 + duration * 0.004,
            5 + RUNTIME_RATES[job["asr"]] * duration,
            5 + duration * (0.65 if job["editor"] == "gemma" else 0.18),
            2,
        )
        stage = STAGES.index(job["stage"])
        elapsed = max(0, time.monotonic() - job["stageStarted"])
        fraction = min(1, job["fraction"])
        if fraction >= 0.05:
            remaining = elapsed * (1.0 - fraction) / fraction
        else:
            remaining = max(rates[stage] - elapsed, rates[stage] * 0.18)
            fraction = min(0.75, max(fraction, elapsed / rates[stage]))
        progress = (sum(rates[:stage]) + rates[stage] * fraction) / sum(rates)
        return {"percent": min(99, round(100 * progress)),
                "etaSeconds": max(1, round(remaining + sum(rates[stage + 1:])))}

    def _status(self, video_id, include_cues=False):
        job = self.current
        if job and job["id"] == video_id:
            return {"state": "working", "stage": job["stage"], "asr": job["asr"],
                    "editorLabel": job["editorLabel"], "autoSave": job["autoSave"], **self._estimate(job)}
        cached = self._cached(video_id)
        if cached:
            status = {key: cached[key] for key in ("asr", "editorLabel", "download", "downloadError")
                      if key in cached}
            if video_id in self.failures:
                status["regenerationError"] = self.failures[video_id]
            if include_cues:
                status["cues"] = cached["cues"]
            return {"state": "ready", **status}
        if video_id in self.failures:
            return {"state": "failed", "error": self.failures[video_id]}
        return {"state": "idle"}

    def status(self, video_id, include_cues=False):
        with self.lock:
            return self._status(video_id, include_cues)

    def start(self, video_id, values=None):
        values = values or {}
        settings, editor_label = self._selection(values)
        duration = values.get("duration")
        duration = duration if isinstance(duration, (int, float)) and math.isfinite(duration) and 0 < duration <= 86400 else None
        title = values.get("title")
        title = title[:500] if isinstance(title, str) else ""
        with self.lock:
            status = self._status(video_id)
            if status["state"] == "working" or (status["state"] == "ready" and values.get("replace") is not True):
                return status
            if self.current or self.closed:
                raise RuntimeError("另一条视频正在生成字幕，请等当前任务完成。")
            self.failures.pop(video_id, None)
            job = {**settings, "id": video_id, "editorLabel": editor_label, "title": title,
                   "stage": "download", "stageStarted": time.monotonic(),
                   "duration": duration, "fraction": 0}
            self.current = job
            self.worker = threading.Thread(target=self._generate, args=(job,), daemon=True)
            self.worker.start()
            return self._status(video_id)

    def _download(self, source, entry, video_id):
        try:
            entry["download"] = export_srt(source, self.downloads, entry.get("title", ""), video_id)
            entry.pop("downloadError", None)
        except OSError:
            entry["downloadError"] = "无法写入 Downloads。请检查终端的文件访问权限后重试保存。"

    def export(self, video_id, values):
        with self.lock:
            if self.current and self.current["id"] == video_id:
                raise RuntimeError("字幕仍在生成。")
            entry = self._cached(video_id)
            if not entry:
                raise ValueError("当前视频还没有缓存字幕。")
            if not entry.get("title") and isinstance(values.get("title"), str):
                entry["title"] = values["title"][:500]
            directory = self.cache / video_id
            self._download(directory / entry["file"], entry, video_id)
            save_json(directory / CACHE_FILE, entry)
            return self._status(video_id)

    def _generate(self, job):
        video_id = job["id"]
        failure = None
        try:
            self.cache.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(prefix=".job-", dir=self.cache) as folder:
                staged = Path(folder) / "output"
                self._run(job, staged)
                output = staged / f"{video_id}.en-zh.srt"
                entry = {key: job[key] for key in ("asr", "editorLabel", "title")}
                entry["cues"] = captions_for_overlay(output)
                entry["file"] = f"{video_id}.{uuid.uuid4().hex}.en-zh.srt"
                if job["autoSave"]:
                    self._download(output, entry, video_id)
                with self.lock:
                    if not self.closed:
                        final = self.cache / video_id
                        old = self._cached(video_id)
                        final.mkdir(exist_ok=True, mode=0o700)
                        destination = final / entry["file"]
                        output.replace(destination)
                        try:
                            save_json(final / CACHE_FILE, entry)
                        except OSError:
                            destination.unlink(missing_ok=True)
                            raise
                        if old and re.fullmatch(rf"{re.escape(video_id)}\.[a-f0-9]{{32}}\.en-zh\.srt", old["file"]):
                            (final / old["file"]).unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError) as error:
            failure = str(error)
            print(f"字幕任务 {video_id} 失败：{failure}", file=sys.stderr, flush=True)
        finally:
            with self.lock:
                if failure:
                    self.failures[video_id] = failure
                    if len(self.failures) > 32:
                        self.failures.pop(next(iter(self.failures)))
                self.process = self.current = None

    def _run(self, job, staged):
        with self.lock:
            if self.closed:
                raise RuntimeError("本地服务已停止。")
            process = self.process = subprocess.Popen(
                [sys.executable, "-u", str(ROOT / "batch_srt.py"), "--report-progress",
                 "--url", f"https://www.youtube.com/watch?v={job['id']}",
                 "--asr", job["asr"], "--translator", job["editor"], "--output-dir", str(staged)],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", start_new_session=True,
            )
        failure = None
        with process:
            for line in process.stdout:
                line = line.strip()
                if line.startswith(STAGE_MARKER):
                    stage = line.removeprefix(STAGE_MARKER)
                    if stage in STAGES:
                        with self.lock:
                            job.update(stage=stage, stageStarted=time.monotonic(), fraction=0)
                elif line.startswith(DURATION_MARKER):
                    with self.lock:
                        job["duration"] = float(line.removeprefix(DURATION_MARKER))
                elif line.startswith(PROGRESS_MARKER) or re.match(r"^\d+%\|", line):
                    fraction = float(line.removeprefix(PROGRESS_MARKER)) if line.startswith(PROGRESS_MARKER) else int(line.split("%", 1)[0]) / 100
                    with self.lock:
                        job["fraction"] = max(job["fraction"], fraction)
                elif line:
                    print(line, flush=True)
                    if line.startswith(ERROR_MARKER):
                        failure = line.removeprefix(ERROR_MARKER)
        if process.returncode:
            raise RuntimeError(failure or "生成失败，请查看本地字幕服务的终端输出。")

    def close(self):
        with self.lock:
            self.closed = True
            worker, process = self.worker, self.process
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        if worker:
            worker.join(timeout=3)
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            worker.join(timeout=1)
