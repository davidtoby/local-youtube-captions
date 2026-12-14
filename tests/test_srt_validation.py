import contextlib
import io
import json
import unittest

from batch_srt import read_srt


class SrtValidationTest(unittest.TestCase):
    def test_zero_length_diagnostic_includes_timing_and_omits_caption_text(self):
        content = (
            "1\n00:00:00,200 --> 00:00:01,100\nPrivate line 1\n\n"
            "2\n00:00:01,180 --> 00:00:01,180\nPrivate line 2\n"
        ).encode()
        with contextlib.redirect_stderr(io.StringIO()) as log:
            with self.assertRaisesRegex(ValueError, "时长为零") as raised:
                read_srt(content, 4.0)
        fields = json.loads(log.getvalue())
        self.assertEqual(fields["cue"], 2)
        self.assertEqual(fields["start_ms"], 1180)
        self.assertEqual(fields["end_ms"], 1180)
        self.assertEqual(fields["previous_end_ms"], 1100)
        self.assertEqual(fields["audio_duration_ms"], 4000)
        self.assertNotIn("Private line", log.getvalue() + str(raised.exception))

    def test_timing_end_after_audio_reports_distinct_reason(self):
        content = b"1\n00:00:03,500 --> 00:00:04,250\nExample\n"
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "结束时间超过音轨"):
                read_srt(content, 4.0)
