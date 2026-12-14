import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from batch_jobs import BatchJobs

WORKER = r"""
from pathlib import Path
import sys,time
video=sys.argv[sys.argv.index('--url')+1].rsplit('=',1)[1]
root=Path(__file__).parent
def wait(label):
    until=time.monotonic()+8
    while not (root/f'{video}.{label}').is_file():
        if time.monotonic()>until:
            raise SystemExit('Missing test gate')
        time.sleep(0.025)
print('local-captions-stage:transcribe',flush=True)
wait('translate')
print('local-captions-stage:translate',flush=True)
wait('save')
out=Path(sys.argv[sys.argv.index('--output-dir')+1])
out.mkdir()
(out/f'{video}.en-zh.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nExample.\n示例。\n')
"""


class ConcurrentCaptionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="caption-concurrency-")
        self.root = Path(self.tmp.name)
        (self.root / "batch_srt.py").write_text(WORKER)
        (self.root / "caption-capacity.json").write_text(json.dumps({"maxJobs": 2}))
        self.jobs = BatchJobs(self.root / "cache", self.root / "Downloads")
        self.jobs.memory_budget = 44
        self.start_models = patch.object(self.jobs, "_selection", side_effect=lambda payload: (
            {"target": "local", "asr": "qwen-0.6b", "editor": payload.get("editor", "gemma"),
             "autoSave": True}, "Fixture",
        ))
        self.path = patch("batch_jobs.ROOT", self.root)
        self.start_models.start()
        self.path.start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.start_models.stop)
        self.addCleanup(self.path.stop)
        self.addCleanup(self.jobs.close)

    def wait_for(self, video, key, expected):
        until = time.monotonic() + 4
        while time.monotonic() < until:
            status = self.jobs.status(video)
            if status.get(key) == expected:
                return status
            time.sleep(0.025)
        self.fail(f"{video} did not reach {expected}: {self.jobs.status(video)}")

    def unblock(self, video, stage):
        (self.root / f"{video}.{stage}").touch()

    def test_two_jobs_overlap_and_third_queues_then_starts(self):
        first, second, third = "caption0001", "caption0002", "caption0003"
        self.jobs.start(first)
        self.jobs.start(second)
        self.wait_for(first, "stage", "transcribe")
        self.wait_for(second, "stage", "transcribe")
        self.jobs.start(third)
        self.assertEqual(self.jobs.start(first)["state"], "working")
        self.wait_for(third, "stage", "queued")
        self.unblock(first, "translate")
        self.unblock(second, "translate")
        self.wait_for(first, "stage", "translate")
        self.wait_for(second, "stage", "translate")
        self.unblock(first, "save")
        self.wait_for(third, "stage", "transcribe")
        self.assertEqual(self.jobs.status(second)["stage"], "translate")
        self.unblock(second, "save")
        self.unblock(third, "translate")
        self.unblock(third, "save")
        for video in (first, second, third):
            result = self.wait_for(video, "state", "ready")
            self.assertTrue((self.root / "Downloads" / result["download"]).is_file())
        self.assertEqual(len(list((self.root / "Downloads").glob("*.srt"))), 3)

    def test_memory_budget_defers_second_26b_even_with_free_slot(self):
        self.jobs.start("caption0001", {"editor": "gemma-26b"})
        self.wait_for("caption0001", "stage", "transcribe")
        self.jobs.start("caption0002", {"editor": "gemma-26b"})
        self.wait_for("caption0002", "stage", "queued")
        with self.jobs.lock:
            self.assertEqual(len(self.jobs.processes), 1)
        self.unblock("caption0001", "translate")
        self.unblock("caption0001", "save")
        self.wait_for("caption0002", "stage", "transcribe")
        self.unblock("caption0002", "translate")
        self.unblock("caption0002", "save")
        self.wait_for("caption0002", "state", "ready")
