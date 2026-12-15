import contextlib
import io
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from transcribe_qwen import main


class QwenTimingTest(unittest.TestCase):
    def run_transcription(self, words, text, language="Chinese"):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            audio = directory / "audio.wav"
            with wave.open(str(audio), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wav.writeframes(bytes(4 * 16000 * 2))
            result = SimpleNamespace(
                segments=[{"text": value, "start": start, "end": end}
                          for value, start, end in words],
                text=text, language=language, truncated=False,
            )
            with (
                patch("transcribe_qwen.transcribe", return_value=result),
                patch("sys.argv", ["transcribe_qwen.py", "model", "aligner",
                                   str(audio), str(directory), "auto"]),
                contextlib.redirect_stderr(io.StringIO()) as log,
            ):
                main()
            return (directory / "normalized.srt").read_text(encoding="utf-8"), log.getvalue()

    def test_isolated_zero_length_cue_in_measured_gap_keeps_all_text(self):
        text, log = self.run_transcription(
            [("上一句", 0.4, 1.1), ("中间一句", 1.18, 1.18), ("下一句", 2.14, 3.1)],
            "上一句。中间一句。下一句。",
        )
        self.assertEqual(
            text,
            "1\n00:00:00,400 --> 00:00:01,100\n上一句。\n\n"
            "2\n00:00:01,180 --> 00:00:02,140\n中间一句。\n\n"
            "3\n00:00:02,140 --> 00:00:03,100\n下一句。\n\n",
        )
        self.assertIn('"event":"qwen_srt_timing_repair"', log)
        self.assertNotIn("中间一句", log)

    def test_zero_length_cue_sharing_next_start_keeps_the_next_interval(self):
        text, log = self.run_transcription(
            [("上一句", 0.4, 1.1), ("中间一句", 1.18, 1.18), ("下一句", 1.18, 3.1)],
            "上一句。中间一句。下一句。",
        )
        self.assertEqual(
            text,
            "1\n00:00:00,400 --> 00:00:01,100\n上一句。\n\n"
            "2\n00:00:01,180 --> 00:00:03,100\n中间一句。下一句。\n\n",
        )
        self.assertIn('"event":"qwen_srt_timing_merge"', log)
        self.assertNotIn("qwen_srt_timing_repair", log)
        self.assertNotIn("中间一句", log)

    def test_consecutive_zero_length_cues_keep_their_text_in_order(self):
        text, _ = self.run_transcription(
            [("First", 0.5, 0.5), ("Second", 0.5, 0.5), ("Third", 0.5, 1.4)],
            "First. Second. Third.", language="English",
        )
        self.assertEqual(text, "1\n00:00:00,500 --> 00:00:01,400\nFirst. Second. Third.\n\n")

    def test_no_usable_interval_leaves_the_cue_for_strict_validation(self):
        text, log = self.run_transcription([("没有区间", 4.0, 4.0)], "没有区间。")
        self.assertIn("00:00:04,000 --> 00:00:04,000\n没有区间。", text)
        self.assertEqual(log, "")
