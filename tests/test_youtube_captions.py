import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import batch_srt
from batch_srt import read_srt
from youtube_captions import (
    AUDIO, NATIVE_DUAL, NATIVE_SINGLE, NativeCaptions, TimedText,
    choose_captions, parse_track,
)


class NativeCaptionTest(unittest.TestCase):
    def test_aligns_independent_native_tracks_and_preserves_gaps(self):
        info = {"duration": 10, "subtitles": {"en": [{"name": "english"}], "zh-CN": [{"name": "chinese"}]}}
        tracks = {
            "english": [TimedText(500, 4000, "English.")],
            "chinese": [TimedText(1000, 3000, "中文。")],
        }
        result = choose_captions(info, lambda items, *_: tracks[items[0]["name"]])
        self.assertEqual(result.source, NATIVE_DUAL)
        self.assertEqual(result.cues, [
            TimedText(500, 1000, "English."),
            TimedText(1000, 3000, "English.\n中文。"),
            TimedText(3000, 4000, "English."),
        ])

    def test_recognizes_an_embedded_bilingual_track(self):
        info = {"duration": 8, "subtitles": {"zh-en": [{"name": "Chinese / English"}]}}
        result = choose_captions(info, lambda *_: [
            TimedText(0, 2200, "中文字幕。\nEnglish captions."),
        ])
        self.assertEqual(result.source, NATIVE_DUAL)
        self.assertEqual(result.cues[0].text, "English captions.\n中文字幕。")

    def test_excludes_translated_automatic_track_and_uses_original(self):
        info = {"automatic_captions": {"en-orig": [{"name": "original"}], "zh-CN": [{"name": "auto-translated"}]}}
        selected = []

        def fetch(code, *_):
            selected.append(code[0]["name"])
            return [TimedText(20, 450, "Original.")]

        self.assertEqual(choose_captions(info, fetch).source, NATIVE_SINGLE)
        self.assertEqual(selected, ["original"])

    def test_reads_native_vtt_without_discarding_literal_comparisons(self):
        payload = b"WEBVTT\n\n00:00:00.100 --> 00:00:02.000 align:start\n<c.v>1 &lt; 2</c> and 3 < 4 > 2\n\n"
        self.assertEqual(parse_track(payload, "vtt", 4), [TimedText(100, 2000, "1 < 2 and 3 < 4 > 2")])

    def test_native_bilingual_bypasses_download_and_translation(self):
        native = NativeCaptions([TimedText(500, 2500, "English.\n中文。")], "en", 3, NATIVE_DUAL)
        with (
            tempfile.TemporaryDirectory() as root,
            patch("batch_srt.youtube_captions", return_value=native),
            patch("batch_srt.download_audio") as download,
            patch("batch_srt.polish_and_translate") as translate,
            patch("sys.argv", ["batch_srt", "--url", "https://www.youtube.com/watch?v=testdemo123",
                              "--translator", "api:unconfigured", "--output-dir", str(Path(root) / "out")]),
        ):
            batch_srt.main()
            download.assert_not_called()
            translate.assert_not_called()
            cues = read_srt((Path(root) / "out/testdemo123.en-zh.srt").read_bytes(), 3)
            self.assertEqual(cues[0].text, "English.\n中文。")

    def test_native_single_only_translates_and_keeps_source_timing(self):
        native = NativeCaptions([TimedText(500, 2500, "原始字幕。")], "zh", 3, NATIVE_SINGLE)
        with (
            tempfile.TemporaryDirectory() as root,
            patch("batch_srt.youtube_captions", return_value=native),
            patch("batch_srt.download_audio") as download,
            patch("batch_srt.local_gemma", return_value="mock-model"),
            patch("batch_srt.polish_and_translate", return_value=[("原始字幕。", "Original captions.")]) as translate,
            patch("sys.argv", ["batch_srt", "--url", "https://www.youtube.com/watch?v=testdemo123",
                              "--output-dir", str(Path(root) / "out")]),
        ):
            batch_srt.main()
            download.assert_not_called()
            self.assertFalse(translate.call_args.kwargs["correct_source"])
            cues = read_srt((Path(root) / "out/testdemo123.en-zh.srt").read_bytes(), 3)
            self.assertEqual((cues[0].start, cues[0].end), ("00:00:00,500", "00:00:02,500"))
            self.assertEqual(cues[0].text, "Original captions.\n原始字幕。")

    def test_studio_bilingual_source_passes_through_as_raw_artifact(self):
        native = NativeCaptions([TimedText(100, 1000, "English.\n中文。")], "en", 2, NATIVE_DUAL)
        with (
            tempfile.TemporaryDirectory() as root,
            patch("batch_srt.youtube_captions", return_value=native),
            patch("batch_srt.download_audio") as download,
            patch("sys.argv", ["batch_srt", "--url", "https://www.youtube.com/watch?v=testdemo123",
                              "--asr-only", "--output-dir", str(Path(root) / "raw")]),
        ):
            batch_srt.main()
            download.assert_not_called()
            metadata = json.loads((Path(root) / "raw/transcript.json").read_text())
            self.assertEqual(metadata["sourceType"], NATIVE_DUAL)
            source = Path(root) / "raw/testdemo123.source.srt"
            with (
                patch("batch_srt.polish_and_translate") as translate,
                patch("sys.argv", ["batch_srt", "--transcript", str(source),
                                   "--source-duration", "2", "--language", "en", "--source-type", NATIVE_DUAL,
                                   "--output-dir", str(Path(root) / "final")]),
            ):
                batch_srt.main()
                translate.assert_not_called()
                self.assertEqual((Path(root) / "final/testdemo123.source.en-zh.srt").read_bytes(), source.read_bytes())

    def test_missing_caption_uses_existing_audio_pipeline(self):
        args = batch_srt.argparse.Namespace(
            transcript=None, url="https://www.youtube.com/watch?v=testdemo123",
            file=None, asr="qwen-1.7b", language="auto", checkpoint=None, report_progress=False,
        )

        def transcribe(*_):
            work = normalize.call_args.args[1].parent
            (work / "normalized.srt").write_text("1\n00:00:00,500 --> 00:00:02,500\nSpeech.\n")
            (work / "language.txt").write_text("en")

        with (
            patch("batch_srt.youtube_captions", return_value=None),
            patch("batch_srt.download_audio", return_value=(Path("source.webm"), 3)) as download,
            patch("batch_srt.normalize_audio", return_value=3) as normalize,
            patch("batch_srt.asr_command", return_value=()) as asr,
            patch("batch_srt.run", side_effect=transcribe),
        ):
            _, _, language, cues, source = batch_srt.source_transcript(args, lambda _: None)
        download.assert_called_once()
        asr.assert_called_once()
        self.assertEqual((language, source, cues[0].text), ("en", AUDIO, "Speech."))
