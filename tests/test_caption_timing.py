import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from batch_jobs import BatchJobs
from studio import StudioError

SRT = "1\n00:00:00,000 --> 00:00:01,000\nExample.\n示例。\n"
ORIGINAL = "1\n00:00:00,000 --> 00:00:01,000\nExample.\n"
VIDEO = "caption0001"
TIMED_WORKER = """
import sys
from pathlib import Path
out=Path(sys.argv[sys.argv.index('--output-dir')+1])
out.mkdir()
(out/'caption0001.en-zh.srt').write_text(%r)
print('local-captions-timing:'+%r, flush=True)
"""


class RemoteFixture:
    label = "Mac Studio"

    def __init__(self, *, hybrid=False):
        self.hybrid = hybrid
        self.ready = {"state": "ready", "asr": "qwen-0.6b", "editor": "" if hybrid else "gemma",
                      "sourceType": "audio"}
        text = ORIGINAL if hybrid else SRT
        self.artifact = {
            **self.ready,
            "srt": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "language": "en", "duration": 2.0,
            "transcribeMs": 42000,
        }
        if not hybrid:
            self.artifact.update(translateMs=31000, elapsedMs=81200)

    def request(self, path, payload=None):
        if path.endswith("/artifact"):
            return self.artifact
        if not path.startswith(("/batch/", "/transcript/")):
            raise StudioError("Unexpected path")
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
        self.fixture_worker({"transcribeMs": 10000, "translateMs": 23000})
        with patch("batch_jobs.ROOT", self.folder):
            self.start("local", "gemma")
        reopened = BatchJobs(self.folder / "cache", self.folder / "Downloads")
        state = reopened.status(VIDEO)
        self.assertEqual((state["transcribeMs"], state["translateMs"]), (10000, 23000))
        self.assertEqual(reopened.export(VIDEO, {})["translateMs"], 23000)
        self.assertEqual(reopened.artifact(VIDEO)["transcribeMs"], 10000)

    def test_studio_cache_reuse_preserves_original_generation_time(self):
        self.jobs.studio = RemoteFixture()
        state = self.start("studio", "studio:gemma")
        self.assertEqual(state["elapsedMs"], 81200)
        self.assertNotEqual(state.get("timingMode"), "cache")
        self.assertEqual((state["transcribeMs"], state["translateMs"]), (42000, 31000))

    def test_hybrid_combines_studio_transcription_and_local_translation_timing(self):
        self.jobs.studio = RemoteFixture(hybrid=True)
        self.fixture_worker({"translateMs": 19000})
        with patch("batch_jobs.ROOT", self.folder):
            state = self.start("studio", "gemma")
        self.assertEqual((state["transcribeMs"], state["translateMs"]), (42000, 19000))
