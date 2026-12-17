import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from batch_jobs import BatchJobs
from studio import StudioError
from youtube_captions import NATIVE_PARTIAL

SRT = "1\n00:00:00,000 --> 00:00:01,000\nExample.\n示例。\n"
ORIGINAL = "1\n00:00:00,000 --> 00:00:01,000\nExample.\n"
VIDEO = "caption0001"
TIMED_WORKER = """
import sys,time
from pathlib import Path
time.sleep(0.15)
out=Path(sys.argv[sys.argv.index('--output-dir')+1])
out.mkdir()
(out/'caption0001.en-zh.srt').write_text(%r)
print('local-captions-timing:'+%r, flush=True)
"""


class RemoteFixture:
    label = "Mac Studio"

    def __init__(self, *, hybrid=False, fresh=False):
        self.hybrid = hybrid
        self.fresh = fresh
        self.ready = {"state": "ready", "asr": "qwen-0.6b", "editor": "" if hybrid else "gemma",
                      "sourceType": "audio"}
        text = ORIGINAL if hybrid else SRT
        self.artifact = {
            **self.ready,
            "srt": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "language": "en", "duration": 2.0,
            "transcribeMs": 42000,
        }
        if not hybrid and not fresh:
            self.artifact.update(translateMs=31000, elapsedMs=81200, timingBreakdown={
                "captionsMs": 6000, "downloadMs": 2000, "transcribeMs": 42000,
                "translateMs": 31000, "publishMs": 100, "coordinationMs": 100,
            })
        if fresh:
            self.artifact.update(transcribeMs=42, elapsedMs=64, timingBreakdown={
                "queueMs": 5, "captionsMs": 4, "downloadMs": 7, "prepareMs": 2,
                "transcribeMs": 42, "publishMs": 3, "coordinationMs": 1,
            })

    def request(self, path, payload=None):
        if path.endswith("/artifact"):
            return self.artifact
        if not path.startswith(("/batch/", "/transcript/")):
            raise StudioError("Unexpected path")
        if self.fresh and payload is not None:
            return self.ready | {"state": "working", "startedNew": True, "stage": "transcribe"}
        return self.ready


class CaptionTimingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="caption-timing-test-")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.jobs = BatchJobs(self.folder / "cache", self.folder / "Downloads")
        self.addCleanup(self.jobs.close)

    def start(self, target, editor):
        with patch.object(self.jobs, "_selection", return_value=(
            {"target": target, "asr": "qwen-0.6b", "editor": editor, "autoSave": False}, "Editor"
        )):
            self.jobs.start(VIDEO)
            with self.jobs.lock:
                job = self.jobs.jobs.get((VIDEO, False))
            if job:
                job["worker"].join(5)
        state = self.jobs.status(VIDEO)
        self.assertEqual(state["state"], "ready", state)
        return state

    def fixture_worker(self, timing):
        (self.folder / "batch_srt.py").write_text(TIMED_WORKER % (SRT, json.dumps(timing)))

    def test_completed_phase_times_persist_after_reopen_and_export(self):
        self.fixture_worker({"captionsMs": 5, "downloadMs": 6, "prepareMs": 7,
                             "transcribeMs": 20, "translateMs": 30, "publishMs": 8})
        with patch("batch_jobs.ROOT", self.folder):
            self.start("local", "gemma")
        reopened = BatchJobs(self.folder / "cache", self.folder / "Downloads")
        state = reopened.status(VIDEO)
        self.assertEqual((state["transcribeMs"], state["translateMs"]), (20, 30))
        self.assertEqual(reopened.export(VIDEO, {})["translateMs"], 30)
        breakdown = state["timingBreakdown"]
        self.assertEqual(sum(breakdown.values()), state["elapsedMs"])
        self.assertEqual(breakdown["downloadMs"], 6)
        self.assertEqual(reopened.artifact(VIDEO)["timingBreakdown"], breakdown)

    def test_studio_cache_reuse_preserves_original_generation_time(self):
        self.jobs.studio = RemoteFixture()
        state = self.start("studio", "studio:gemma")
        self.assertEqual(state["elapsedMs"], 81200)
        self.assertNotEqual(state.get("timingMode"), "cache")
        self.assertEqual((state["transcribeMs"], state["translateMs"]), (42000, 31000))
        self.assertEqual(state["timingBreakdown"], self.jobs.studio.artifact["timingBreakdown"])

    def test_hybrid_combines_studio_transcription_and_local_translation_timing(self):
        self.jobs.studio = RemoteFixture(hybrid=True)
        self.fixture_worker({"translateMs": 19})
        with patch("batch_jobs.ROOT", self.folder):
            state = self.start("studio", "gemma")
        self.assertEqual((state["transcribeMs"], state["translateMs"]), (42000, 19))
        self.assertTrue(state["transcriptReused"])
        self.assertNotIn("transcribeMs", state["timingBreakdown"])
        self.assertEqual(sum(state["timingBreakdown"].values()), state["elapsedMs"])

    def test_fresh_hybrid_accounts_for_studio_phases_and_local_translation(self):
        self.jobs.studio = RemoteFixture(hybrid=True, fresh=True)
        self.fixture_worker({"translateMs": 19})
        with patch("batch_jobs.ROOT", self.folder):
            state = self.start("studio", "gemma")
        breakdown = state["timingBreakdown"]
        self.assertEqual((breakdown["studioQueueMs"], breakdown["transcribeMs"], breakdown["translateMs"]), (5, 42, 19))
        self.assertEqual(sum(breakdown.values()), state["elapsedMs"])

    def test_failed_job_reports_submitted_editor_after_default_changes(self):
        failed_settings = {"target": "local", "asr": "qwen-0.6b", "editor": "api:example", "autoSave": False}

        def failed_translation(job, staged):
            job["stage"] = "translate"
            raise RuntimeError("Example failed")

        def submit_failure(replace=False):
            with (
                patch.object(self.jobs, "_selection", return_value=(failed_settings, "Example API")),
                patch.object(self.jobs, "_run", side_effect=failed_translation),
            ):
                self.jobs.start(VIDEO, {"replace": replace})
                with self.jobs.lock:
                    job = self.jobs.jobs.get((VIDEO, False))
                if job:
                    job["worker"].join(5)

        submit_failure()
        failure = {"editor": "api:example", "editorLabel": "Example API", "asr": "qwen-0.6b",
                   "targetLabel": "本机", "stage": "translate", "sourceType": "audio", "error": "Example failed"}
        self.assertEqual(self.jobs.status(VIDEO), {"state": "failed", **failure})

        self.fixture_worker({"translateMs": 19})
        with patch("batch_jobs.ROOT", self.folder):
            self.start("local", "gemma")
        submit_failure(replace=True)
        status = self.jobs.status(VIDEO)
        self.assertEqual(status["state"], "ready")
        self.assertEqual(status["editor"], "gemma")
        self.assertEqual(status["regenerationError"], "Example failed")
        self.assertEqual(status["regenerationFailure"], failure)

    def test_incomplete_native_cache_is_replaced_and_exported_after_generation(self):
        folder = self.jobs.cache / VIDEO
        folder.mkdir(parents=True)
        old = folder / f"{VIDEO}.{'0' * 32}.en-zh.srt"
        old.write_text(ORIGINAL)
        (folder / "captions.json").write_text(json.dumps({
            "file": old.name, "sourceType": "native-bilingual", "asr": "qwen-0.6b", "editor": "gemma",
            "cues": [{"start": 0, "end": 1, "en": "Example.", "zh": ""}],
        }))
        self.assertEqual(self.jobs.status(VIDEO, include_cues=True), {"state": "idle"})
        self.assertIsNone(self.jobs.artifact(VIDEO))
        with self.assertRaises(ValueError):
            self.jobs.export(VIDEO, {})
        self.assertEqual(old.read_text(), ORIGINAL)

        def generate(job, staged):
            job["sourceType"] = NATIVE_PARTIAL
            staged.mkdir()
            (staged / f"{VIDEO}.en-zh.srt").write_text(SRT)

        selection = {"target": "local", "asr": "qwen-0.6b", "editor": "gemma", "autoSave": True}
        with (
            patch.object(self.jobs, "_selection", return_value=(selection, "Editor")),
            patch.object(self.jobs, "_run", side_effect=generate),
        ):
            self.jobs.start(VIDEO)
            with self.jobs.lock:
                job = self.jobs.jobs.get((VIDEO, False))
            if job:
                job["worker"].join(5)
        status = self.jobs.status(VIDEO, include_cues=True)
        self.assertEqual(status["state"], "ready")
        self.assertEqual(status["sourceType"], NATIVE_PARTIAL)
        self.assertEqual(status["cues"], [{"start": 0, "end": 1, "en": "Example.", "zh": "示例。"}])
        self.assertEqual((self.folder / "Downloads" / status["download"]).read_text(), SRT)
        self.assertFalse(old.exists())

    def test_downloads_native_studio_result_to_client_only(self):
        self.jobs.studio = RemoteFixture()
        for item in (self.jobs.studio.ready, self.jobs.studio.artifact):
            item["sourceType"] = NATIVE_PARTIAL
        selection = {"target": "studio", "asr": "qwen-0.6b", "editor": "studio:gemma", "autoSave": True}
        with (
            patch.object(self.jobs, "_selection", return_value=(selection, "Editor")),
            patch.object(self.jobs.studio, "request", wraps=self.jobs.studio.request) as request,
        ):
            self.jobs.start(VIDEO)
            with self.jobs.lock:
                job = self.jobs.jobs.get((VIDEO, False))
            if job:
                job["worker"].join(5)
        submitted = [call.args[1] for call in request.call_args_list if len(call.args) > 1]
        self.assertEqual(len(submitted), 1)
        self.assertFalse(submitted[0]["autoSave"])
        status = self.jobs.status(VIDEO, include_cues=True)
        self.assertEqual(status["state"], "ready")
        self.assertEqual(status["sourceType"], NATIVE_PARTIAL)
        self.assertEqual((self.folder / "Downloads" / status["download"]).read_text(), SRT)
