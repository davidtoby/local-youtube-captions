"""Full-video jobs, model preferences, aligned SRT cache, and local exports."""

import hashlib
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

from batch_srt import ROOT, bilingual_lines, milliseconds, read_srt
from context_translation import available_gemma_models
from model_config import ASR_NAMES, DEFAULTS, asr_available, providers
from studio import Studio, StudioError
from youtube_captions import AUDIO, NATIVE_DUAL, NATIVE_PARTIAL, SOURCES, native_pair_source

STAGES = ("captions", "download", "prepare", "transcribe", "translate", "save")
STAGE_MARKER = "local-captions-stage:"
PROGRESS_MARKER = "local-captions-progress:"
DURATION_MARKER = "local-captions-duration:"
SOURCE_MARKER = "local-captions-source:"
TIMING_MARKER = "local-captions-timing:"
PHASE_TIMING_KEYS = ("transcribeMs", "translateMs")
WORKER_TIMING_KEYS = ("captionsMs", "downloadMs", "prepareMs", *PHASE_TIMING_KEYS, "publishMs")
TIMING_KEYS = ("queueMs", "studioQueueMs", "studioWaitMs", *WORKER_TIMING_KEYS,
               "returnMs", "coordinationMs")
ERROR_MARKER = "字幕生成失败："
CACHE_FILE = "captions.json"
RUNTIME_RATES = {"large-v3": 0.60, "large-v3-turbo": 0.34, "qwen-0.6b": 0.14, "qwen-1.7b": 0.16}
ASR_MEMORY = {"large-v3": 7, "large-v3-turbo": 5, "qwen-0.6b": 4, "qwen-1.7b": 5}
EDITOR_MEMORY = {"gemma": 11.5, "gemma-26b": 28.5}
MAX_PENDING = 24


def phase_timings(data, keys=PHASE_TIMING_KEYS):
    if not isinstance(data, dict):
        return {}
    return {key: data[key] for key in keys
            if type(data.get(key)) is int and data[key] >= 0}


def add_timings(job, durations):
    for key, duration in durations.items():
        job["timings"][key] = job["timings"].get(key, 0) + duration


def timing_breakdown(timings, total_ms):
    measured = phase_timings(timings, TIMING_KEYS[:-1])
    remainder = total_ms - sum(measured.values())
    if remainder < 0:
        return None
    return measured | {"coordinationMs": remainder}


def captions_for_overlay(path):
    cues = []
    for cue in read_srt(path.read_bytes(), stage="bilingual-cache"):
        en, zh = bilingual_lines(cue.text)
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
    def __init__(self, cache, downloads=None, origin=None):
        self.cache = cache
        self.downloads = Path.home() / "Downloads" if downloads is None else downloads
        self.preferences = cache.parent / "caption-defaults.json"
        try:
            self.studio = Studio.configured(cache.parent / "caption-executor.json", origin)
            self.studio_warning = None
        except (OSError, ValueError):
            self.studio = None
            self.studio_warning = "Mac Studio 的连接配置无效。"
        self.lock = threading.Lock()
        self.slots = threading.Condition(self.lock)
        self.jobs = {}
        self.waiting = {}
        self.processes = {}
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024**3
        self.memory_budget = min(memory * 0.68, memory - 8)
        self.max_jobs = 3 if memory >= 60 else 2 if memory >= 24 else 1
        try:
            capacity = json.loads((cache.parent / "caption-capacity.json").read_text(encoding="utf-8"))
            count = capacity.get("maxJobs") if isinstance(capacity, dict) else None
            if type(count) is int and 1 <= count <= 8:
                self.max_jobs = count
        except (OSError, ValueError):
            pass
        self.closed = False
        self.failures = {}

    def config(self, target=None):
        warning = self.studio_warning
        try:
            api = providers()
        except ValueError as error:
            api, warning = {}, str(error)
        editors = [{"id": key, "label": f"{label} · 本机", "name": label, "kind": "local"}
                   for key, label in available_gemma_models()]
        editors.extend({"id": key, "label": entry["label"], "host": entry["host"]}
                       for key, entry in api.items())
        defaults = DEFAULTS | {"autoSave": True, "target": "local"}
        try:
            saved = json.loads(self.preferences.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                if saved.get("target") == "studio" and saved.get("editor") == "gemma" and "editorRouting" not in saved:
                    saved["editor"] = "studio:gemma"
                defaults.update({key: value for key, value in saved.items() if key in defaults})
        except (OSError, ValueError):
            pass
        targets = [{"id": "local", "label": "本机"}]
        if self.studio:
            targets.append({"id": "studio", "label": self.studio.label})
        if defaults["target"] not in [item["id"] for item in targets]:
            defaults["target"] = "local"
        target = defaults["target"] if target is None else target
        asrs = [{"id": key, "label": label, "available": asr_available(key)}
                for key, label in ASR_NAMES.items()]
        connected = True
        max_jobs = self.max_jobs
        if target == "studio" and self.studio:
            try:
                remote = self.studio.request("/config?target=local", timeout=3)
                max_jobs = remote.get("maxJobs", 1)
                available = {item["id"] for item in remote.get("asrs", []) if item.get("available")}
                for item in asrs:
                    item["available"] = item["id"] in available
                studio_editors = [
                    {"id": f"studio:{entry['id']}", "label": f"{entry['name']} · {self.studio.label}"}
                    for entry in remote.get("editors", []) if entry.get("kind") == "local"
                ]
                editors = studio_editors + editors
            except StudioError as error:
                warning, connected = str(error), False
                for item in asrs:
                    item["available"] = False
        elif target != "local":
            target, warning, connected = "local", "未配置所选的计算设备。", False
        if defaults["asr"] not in [item["id"] for item in asrs if item["available"]]:
            defaults["asr"] = DEFAULTS["asr"]
        editor_ids = [item["id"] for item in editors]
        if defaults["editor"] not in editor_ids or (target == "studio" and defaults["target"] != target):
            defaults["editor"] = editor_ids[0] if editor_ids else ""
        if not isinstance(defaults["autoSave"], bool):
            defaults["autoSave"] = True
        return {"asrs": asrs, "editors": editors, "defaults": defaults, "warning": warning,
                "targets": targets, "target": target, "connected": connected, "maxJobs": max_jobs}

    def _selection(self, values):
        target = values.get("target")
        if target not in (None, "local", "studio"):
            raise ValueError("计算设备选项无效。")
        config = self.config(target)
        if not config["connected"]:
            raise RuntimeError(config["warning"])
        settings = config["defaults"] | {key: values[key] for key in config["defaults"] if key in values}
        settings["target"] = config["target"]
        if settings["asr"] not in [item["id"] for item in config["asrs"] if item["available"]]:
            raise ValueError("所选设备上的转写模型尚未就绪。")
        editors = {item["id"]: item["label"] for item in config["editors"]}
        if not isinstance(settings["editor"], str) or settings["editor"] not in editors:
            raise ValueError("所选校准翻译模型未配置。")
        if not isinstance(settings["autoSave"], bool):
            raise ValueError("自动保存选项无效。")
        return settings, editors[settings["editor"]]

    def save_defaults(self, values):
        settings, _ = self._selection(values)
        with self.lock:
            save_json(self.preferences, settings | {"editorRouting": 1})
        return settings

    def _directory(self, video_id, raw):
        root = self.cache.parent / "transcript-cache" if raw else self.cache
        return root / video_id

    def _cached(self, video_id, raw=False, *, include_incomplete=False):
        track = self._directory(video_id, raw) / CACHE_FILE
        if not track.is_file():
            return None
        entry = json.loads(track.read_text(encoding="utf-8"))
        if isinstance(entry, list):
            entry = {"cues": entry, "file": f"{video_id}.en-zh.srt",
                     "asr": "large-v3", "editorLabel": "Gemma 4 E4B · 本机"}
        if not raw and not include_incomplete:
            cues = entry.get("cues") or []
            if not cues or any(not cue.get("en", "").strip() or not cue.get("zh", "").strip() for cue in cues):
                return None
        return entry

    def _estimate(self, job):
        if not job["duration"] or job["stage"] == "queued":
            return {"percent": None, "etaSeconds": None}
        duration = job["duration"]
        has_audio = job["sourceType"] == AUDIO
        rates = (
            4,
            4 + min(100, duration * 0.018) if has_audio else 0,
            1 + duration * 0.004 if has_audio else 0,
            5 + RUNTIME_RATES[job["asr"]] * duration if has_audio else 0,
            0 if job["raw"] or job["sourceType"] == NATIVE_DUAL else self._translation_seconds(job),
            2,
        )
        stage = STAGES.index(job["stage"])
        elapsed = max(0, time.monotonic() - job["stageStarted"])
        fraction = min(1, job["fraction"])
        if fraction >= 0.05:
            remaining = elapsed * (1.0 - fraction) / fraction
        else:
            remaining = max(rates[stage] - elapsed, rates[stage] * 0.18)
            fraction = min(0.75, max(fraction, elapsed / max(1, rates[stage])))
        progress = (sum(rates[:stage]) + rates[stage] * fraction) / sum(rates)
        return {"percent": min(99, round(100 * progress)),
                "etaSeconds": max(1, round(remaining + sum(rates[stage + 1:])))}

    def _translation_seconds(self, job):
        model = job["editor"].removeprefix("studio:")
        return 5 + (job["duration"] or 0) * (0.65 if model.startswith("gemma") else 0.18)

    def _working(self, video_id, raw):
        return (video_id, raw) in self.jobs

    def _status(self, video_id, include_cues=False, raw=False):
        job = self.jobs.get((video_id, raw))
        if job:
            progress = job.get("remoteProgress") or self._estimate(job)
            return {"state": "working", "stage": job["stage"], "asr": job["asr"],
                    "editor": job["editor"], "editorLabel": job["editorLabel"], "autoSave": job["autoSave"],
                    "targetLabel": job["targetLabel"], "sourceType": job["sourceType"], **progress}
        failure_key = (video_id, raw)
        failure = self.failures.get(failure_key)
        cached = self._cached(video_id, raw)
        if cached:
            status = {key: cached[key] for key in (
                "asr", "editor", "editorLabel", "download", "downloadError", "targetLabel",
                "elapsedMs", "timingMode", "sourceType", "timingBreakdown", "transcriptReused", *PHASE_TIMING_KEYS,
            ) if key in cached}
            if failure:
                status["regenerationError"] = failure["error"]
                status["regenerationFailure"] = failure
            if include_cues and not raw:
                status["cues"] = cached["cues"]
            return {"state": "ready", **status}
        if failure:
            return {"state": "failed", **failure}
        return {"state": "idle"}

    def status(self, video_id, include_cues=False, raw=False):
        with self.lock:
            return self._status(video_id, include_cues, raw)

    def artifact(self, video_id, raw=False):
        with self.lock:
            if self._working(video_id, raw):
                return None
            cached = self._cached(video_id, raw)
            if not cached:
                return None
            data = (self._directory(video_id, raw) / cached["file"]).read_bytes()
            artifact = {"srt": data.decode("utf-8"), "sha256": hashlib.sha256(data).hexdigest(),
                        "asr": cached["asr"], "editor": cached.get("editor", "gemma"),
                        "title": cached.get("title", ""), "sourceType": cached.get("sourceType", AUDIO)}
            artifact.update(phase_timings(cached))
            artifact.update({key: cached[key] for key in ("elapsedMs", "timingMode", "timingBreakdown") if key in cached})
            if raw:
                artifact.update(language=cached["language"], duration=cached["duration"])
            return artifact

    def start(self, video_id, values=None, raw=False):
        started = time.monotonic()
        values = values or {}
        with self.lock:
            status = self._status(video_id, raw=raw)
            if status["state"] == "working" or (status["state"] == "ready" and values.get("replace") is not True):
                return status
        if raw:
            asr = values.get("asr")
            if not isinstance(asr, str) or asr not in ASR_NAMES or not asr_available(asr):
                raise ValueError("转写模型尚未就绪。")
            settings, editor_label = {"asr": asr, "editor": "", "target": "local", "autoSave": False}, ""
        else:
            settings, editor_label = self._selection(values)
        duration = values.get("duration")
        duration = duration if isinstance(duration, (int, float)) and math.isfinite(duration) and 0 < duration <= 86400 else None
        title = values.get("title")
        title = title[:500] if isinstance(title, str) else ""
        with self.lock:
            status = self._status(video_id, raw=raw)
            if status["state"] == "working" or (status["state"] == "ready" and values.get("replace") is not True):
                return status
            if self.closed:
                raise RuntimeError("本地字幕服务正在停止。")
            if len(self.jobs) >= MAX_PENDING:
                raise RuntimeError("已有太多任务在处理或排队，请稍后再试。")
            self.failures.pop((video_id, raw), None)
            target_label = self.studio.label if settings["target"] == "studio" else "本机"
            job = {**settings, "id": video_id, "editorLabel": editor_label, "title": title,
                   "started": started, "stage": "queued", "stageStarted": time.monotonic(),
                   "duration": duration, "fraction": 0, "targetLabel": target_label,
                   "replace": values.get("replace") is True, "raw": raw, "sourceType": AUDIO,
                   "timings": {}}
            job["worker"] = threading.Thread(target=self._generate, args=(job,), daemon=True)
            self.jobs[(video_id, raw)] = job
            job["worker"].start()
            return self._status(video_id, raw=raw) | {"startedNew": True}

    def _download(self, source, entry, video_id):
        try:
            entry["download"] = export_srt(source, self.downloads, entry.get("title", ""), video_id)
            entry.pop("downloadError", None)
        except OSError:
            entry["downloadError"] = "无法写入 Downloads。请检查终端的文件访问权限后重试保存。"

    def export(self, video_id, values):
        with self.lock:
            if self._working(video_id, False):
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
        raw = job["raw"]
        final = self._directory(video_id, raw)
        suffix = "source" if raw else "en-zh"
        failure = None
        try:
            final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(prefix=".job-", dir=final.parent) as folder:
                staged = Path(folder) / "output"
                if job["target"] == "studio":
                    self._run_remote(job, staged)
                else:
                    self._run(job, staged)
                publish_started = time.monotonic()
                output = staged / f"{video_id}.{suffix}.srt"
                entry = {key: job[key] for key in ("asr", "editor", "editorLabel", "title", "targetLabel")}
                if raw:
                    meta = json.loads((staged / "transcript.json").read_text(encoding="utf-8"))
                    entry.update(language=meta["language"], duration=meta["duration"])
                    job["sourceType"] = meta.get("sourceType", AUDIO)
                    read_srt(output.read_bytes(), entry["duration"], stage="transcript-cache")
                else:
                    entry["cues"] = captions_for_overlay(output)
                entry["sourceType"] = job["sourceType"]
                entry.update(phase_timings(job))
                entry["file"] = f"{video_id}.{uuid.uuid4().hex}.{suffix}.srt"
                if job["autoSave"]:
                    self._download(output, entry, video_id)
                with self.lock:
                    if not self.closed:
                        old = self._cached(video_id, raw, include_incomplete=True)
                        final.mkdir(exist_ok=True, mode=0o700)
                        destination = final / entry["file"]
                        output.replace(destination)
                        finished = time.monotonic()
                        add_timings(job, {"publishMs": int((finished - publish_started) * 1000)})
                        entry["elapsedMs"] = job.get("elapsedMs", round((finished - job["started"]) * 1000))
                        if "elapsedMs" in job:
                            breakdown = job.get("originalBreakdown")
                        else:
                            breakdown = timing_breakdown(job["timings"], entry["elapsedMs"])
                        if breakdown is not None:
                            entry["timingBreakdown"] = breakdown
                        for key in ("timingMode", "transcriptReused"):
                            if key in job:
                                entry[key] = job[key]
                        try:
                            save_json(final / CACHE_FILE, entry)
                        except OSError:
                            destination.unlink(missing_ok=True)
                            raise
                        if old and re.fullmatch(rf"{re.escape(video_id)}\.[a-f0-9]{{32}}\.{suffix}\.srt", old["file"]):
                            (final / old["file"]).unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError) as error:
            failure = str(error)
            print(f"字幕任务 {video_id} 失败：{failure}", file=sys.stderr, flush=True)
        finally:
            with self.lock:
                if failure:
                    self.failures[(video_id, raw)] = {
                        **{key: job[key] for key in ("stage", "asr", "editor", "editorLabel",
                                                     "targetLabel", "sourceType")},
                        "error": failure,
                    }
                    if len(self.failures) > 32:
                        self.failures.pop(next(iter(self.failures)))
                self.jobs.pop((video_id, raw), None)

    def _run_remote(self, job, staged):
        target = self.studio
        on_studio = job["editor"].startswith("studio:")
        endpoint = "batch" if on_studio else "transcript"
        path = f"/{endpoint}/{job['id']}"
        remote_editor = job["editor"].removeprefix("studio:") if on_studio else ""
        previous = target.request(path)

        def matches(status):
            return status.get("asr") == job["asr"] and status.get("editor", "gemma") == remote_editor

        needs_replacement = previous["state"] == "ready" and (
            not matches(previous) or (on_studio and job["replace"]) or previous.get("regenerationError")
            or "sourceType" not in previous
        )
        remote_started = time.monotonic()
        status = target.request(path, {
            "target": "local", "asr": job["asr"], "editor": remote_editor,
            "autoSave": False, "replace": bool(needs_replacement),
            "title": job["title"], "duration": job["duration"],
        })
        remote_new = status.get("startedNew") is True
        remote_cached = status.get("state") == "ready"
        if on_studio and remote_cached:
            job["timingMode"] = "cache"
        elif on_studio and not remote_new and previous.get("state") == "working" and matches(previous):
            job["timingMode"] = "resume"
        misses = 0
        while status.get("state") == "working":
            with self.lock:
                if self.closed:
                    raise RuntimeError("本地服务已停止。")
                if not matches(status):
                    raise RuntimeError(f"{target.label} 正在用另一组模型处理该视频。")
                stage = status.get("stage")
                if stage in (*STAGES, "queued"):
                    job["stage"] = stage if on_studio or stage != "save" else "transcribe"
                job["sourceType"] = status.get("sourceType", AUDIO)
                progress = {key: status.get(key) for key in ("percent", "etaSeconds")}
                if not on_studio:
                    if progress["percent"] is not None:
                        progress["percent"] = round(progress["percent"] * 0.55)
                    if progress["etaSeconds"] is not None:
                        progress["etaSeconds"] += round(self._translation_seconds(job))
                job["remoteProgress"] = progress
            time.sleep(2)
            try:
                status = target.request(path)
                misses = 0
            except StudioError:
                misses += 1
                if misses >= 3:
                    raise
        if status.get("state") != "ready" or status.get("regenerationError"):
            reason = status.get("error") or status.get("regenerationError") or "字幕任务未完成。"
            raise RuntimeError(f"{target.label}：{reason}")
        return_started = time.monotonic()
        artifact = target.request(path + "/artifact")
        srt = artifact.get("srt")
        if not isinstance(srt, str) or not matches(artifact):
            raise RuntimeError(f"{target.label} 返回了错误的字幕或模型。")
        data = srt.encode("utf-8")
        if hashlib.sha256(data).hexdigest() != artifact.get("sha256"):
            raise RuntimeError("Mac Studio 字幕文件的 SHA-256 校验失败。")
        with self.lock:
            source_type = artifact.get("sourceType", AUDIO)
            if source_type not in SOURCES:
                raise RuntimeError("Mac Studio 返回了无效的字幕来源。")
            job["sourceType"] = source_type
            job.update(phase_timings(artifact))
            original_elapsed = artifact.get("elapsedMs")
            remote_breakdown = phase_timings(artifact.get("timingBreakdown"), TIMING_KEYS)
            if type(original_elapsed) is not int or sum(remote_breakdown.values()) != original_elapsed:
                remote_breakdown = {}
            if remote_new:
                if remote_breakdown:
                    add_timings(job, phase_timings(remote_breakdown, WORKER_TIMING_KEYS))
                    add_timings(job, {"studioQueueMs": remote_breakdown.get("queueMs", 0)})
                else:
                    # Older Studio services only return model-phase measurements.
                    add_timings(job, phase_timings(artifact))
            elif not remote_cached:
                add_timings(job, {"studioWaitMs": int((return_started - remote_started) * 1000)})
            if not on_studio and remote_cached and source_type == AUDIO:
                job["transcriptReused"] = True
            if (on_studio and job.get("timingMode") in {"cache", "resume"}
                    and artifact.get("timingMode") not in {"cache", "resume"}
                    and type(original_elapsed) is int and original_elapsed >= 0):
                job["elapsedMs"] = original_elapsed
                job["originalBreakdown"] = remote_breakdown or None
                job.pop("timingMode", None)
        if on_studio:
            staged.mkdir()
            (staged / f"{job['id']}.en-zh.srt").write_bytes(data)
            add_timings(job, {"returnMs": int((time.monotonic() - return_started) * 1000)})
            return
        language, duration = artifact.get("language"), artifact.get("duration")
        if language not in {"en", "zh", "yue"} or not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
            raise RuntimeError("Mac Studio 转写没有完整的时长或语种信息。")
        cues = read_srt(data, duration, stage="studio-transcript")
        if source_type in {NATIVE_DUAL, NATIVE_PARTIAL}:
            source_type = native_pair_source(cues)
        transcript = staged.parent / f"{job['id']}.srt"
        transcript.write_bytes(data)
        with self.lock:
            add_timings(job, {"returnMs": int((time.monotonic() - return_started) * 1000)})
            job.update(duration=duration, sourceType=source_type, stage="translate",
                       stageStarted=time.monotonic(), fraction=0)
            job.pop("remoteProgress", None)
        self._run(job, staged, ("--transcript", str(transcript), "--source-duration", str(duration),
                                "--language", language, "--source-type", source_type))

    def _start_process(self, job, staged, source):
        key = (job["id"], job["raw"])
        has_transcript = source is not None and source[0] == "--transcript"
        if source is None:
            source = ("--url", f"https://www.youtube.com/watch?v={job['id']}")
        translator = ("--asr-only",) if job["raw"] else ("--translator", job["editor"])
        asr_memory = 0 if has_transcript else ASR_MEMORY[job["asr"]]
        editor_memory = 0 if job["raw"] or job["sourceType"] == NATIVE_DUAL else EDITOR_MEMORY.get(job["editor"], 0)
        memory = max(1, asr_memory, editor_memory)
        queued_at = time.monotonic()
        with self.slots:
            self.waiting[key] = memory
            job.update(stage="queued", remoteProgress=None)
            try:
                while not self.closed:
                    has_slot = len(self.processes) < self.max_jobs
                    used = sum(reserved for _, reserved in self.processes.values())
                    fits = not self.processes or used + memory <= self.memory_budget
                    if key == next(iter(self.waiting)) and has_slot and fits:
                        break
                    self.slots.wait()
                if self.closed:
                    raise RuntimeError("本地服务已停止。")
                add_timings(job, {"queueMs": int((time.monotonic() - queued_at) * 1000)})
                job.update(stage="translate" if has_transcript else "captions",
                           stageStarted=time.monotonic(), fraction=0)
                process = subprocess.Popen(
                    [sys.executable, "-u", str(ROOT / "batch_srt.py"), "--report-progress",
                     *source, "--asr", job["asr"], *translator, "--output-dir", str(staged)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", start_new_session=True,
                )
                self.processes[key] = (process, memory)
                return process
            finally:
                self.waiting.pop(key, None)
                self.slots.notify_all()

    def _run(self, job, staged, source=None):
        process = self._start_process(job, staged, source)
        failure = None
        try:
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
                    elif line.startswith(SOURCE_MARKER):
                        kind = line.removeprefix(SOURCE_MARKER)
                        if kind in SOURCES:
                            with self.lock:
                                job["sourceType"] = kind
                    elif line.startswith(TIMING_MARKER):
                        try:
                            timing = phase_timings(json.loads(line.removeprefix(TIMING_MARKER)), WORKER_TIMING_KEYS)
                        except ValueError:
                            continue
                        with self.lock:
                            add_timings(job, timing)
                            job.update(phase_timings(timing))
                    elif line.startswith(PROGRESS_MARKER) or re.match(r"^\d+%\|", line):
                        fraction = float(line.removeprefix(PROGRESS_MARKER)) if line.startswith(PROGRESS_MARKER) else int(line.split("%", 1)[0]) / 100
                        with self.lock:
                            job["fraction"] = max(job["fraction"], fraction)
                    elif line:
                        sys.stdout.write(f"[{job['id']}{' 原声' if job['raw'] else ''}] {line}\n")
                        sys.stdout.flush()
                        if line.startswith(ERROR_MARKER):
                            failure = line.removeprefix(ERROR_MARKER)
            if process.returncode:
                raise RuntimeError(failure or "生成失败，请查看本地字幕服务的终端输出。")
        finally:
            with self.slots:
                self.processes.pop((job["id"], job["raw"]), None)
                self.slots.notify_all()

    def close(self):
        with self.slots:
            self.closed = True
            workers = [job["worker"] for job in self.jobs.values()]
            processes = [process for process, _ in self.processes.values()]
            self.slots.notify_all()

        def stop(process, signum):
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signum)
                except ProcessLookupError:
                    pass

        for process in processes:
            stop(process, signal.SIGTERM)
        deadline = time.monotonic() + 3
        for worker in workers:
            worker.join(timeout=max(0, deadline - time.monotonic()))
        for process in processes:
            stop(process, signal.SIGKILL)
        deadline = time.monotonic() + 1
        for worker in workers:
            worker.join(timeout=max(0, deadline - time.monotonic()))
