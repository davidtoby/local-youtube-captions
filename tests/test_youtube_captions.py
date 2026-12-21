import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import call, patch

import batch_srt
from batch_srt import read_srt
from youtube_captions import (
    AUDIO, NATIVE_DUAL, NATIVE_PARTIAL, NATIVE_SINGLE, NativeCaptions, TimedText,
    choose_captions, parse_track,
)


class NativeCaptionTest(unittest.TestCase):
    def test_audio_http_403_reports_download_refusal_and_keeps_diagnostics(self):
        for stderr in (
            "ERROR: unable to download video data: HTTP Error 403: Forbidden\n",
            "WARNING: n challenge solving failed\nERROR: unable to download video data: HTTP Error 403: Forbidden\n",
        ):
            with self.subTest(stderr=stderr):
                log = io.StringIO()
                problem = subprocess.CalledProcessError(1, ["yt-dlp"], stderr=stderr)
                with (
                    tempfile.TemporaryDirectory() as root,
                    patch("batch_srt.subprocess.run", side_effect=problem) as run_download,
                    redirect_stderr(log),
                    self.assertRaisesRegex(RuntimeError, r"HTTP 403.*重试仍失败.*brew upgrade yt-dlp"),
                ):
                    batch_srt.download_audio("https://www.youtube.com/watch?v=testdemo123", Path(root))
                self.assertIn(stderr, log.getvalue())
                self.assertEqual(run_download.call_count, 2)
                self.assertNotIn("--check-formats", run_download.call_args_list[0].args[0])
                self.assertIn("--check-formats", run_download.call_args.args[0])

    def test_audio_retry_returns_fresh_checked_download(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            (folder / "source.json").write_text('{"filepath": "stale"}')
            final = folder / "retry.webm"

            def download(command, **kwargs):
                if "--check-formats" not in command:
                    raise subprocess.CalledProcessError(1, command, stderr="ERROR: HTTP Error 403\n")
                (folder / "retry.json").write_text(json.dumps({"filepath": str(final), "duration": 64}))
                return subprocess.CompletedProcess(command, 0, stderr="")

            with patch("batch_srt.subprocess.run", side_effect=download), redirect_stderr(io.StringIO()):
                self.assertEqual(batch_srt.download_audio("https://www.youtube.com/watch?v=testdemo123", folder),
                                 (final, 64))

    def test_other_download_failures_do_not_retry(self):
        problem = subprocess.CalledProcessError(1, ["yt-dlp"], stderr="ERROR: Video unavailable\n")
        with (
            tempfile.TemporaryDirectory() as root,
            patch("batch_srt.subprocess.run", side_effect=problem) as run_download,
            redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(RuntimeError, "YouTube 音轨提取失败"),
        ):
            batch_srt.download_audio("https://www.youtube.com/watch?v=testdemo123", Path(root))
        run_download.assert_called_once()

    def test_aligns_independent_native_tracks_and_preserves_gaps(self):
        info = {"duration": 10, "subtitles": {"en": [{"name": "english"}], "zh-CN": [{"name": "chinese"}]}}
        tracks = {
            "english": [TimedText(500, 4000, "English.")],
            "chinese": [TimedText(1000, 3000, "中文。")],
        }
        result = choose_captions(info, lambda items, *_: tracks[items[0]["name"]])
        self.assertEqual(result.source, NATIVE_PARTIAL)
        self.assertEqual(result.cues, [
            TimedText(500, 1000, "<lang en>English.</lang>"),
            TimedText(1000, 3000, "English.\n中文。"),
            TimedText(3000, 4000, "<lang en>English.</lang>"),
        ])

    def test_recognizes_an_embedded_bilingual_track(self):
        info = {"duration": 8, "subtitles": {"zh-en": [{"name": "Chinese / English"}]}}
        result = choose_captions(info, lambda *_: [
            TimedText(0, 2200, "中文字幕。\nEnglish captions."),
        ])
        self.assertEqual(result.source, NATIVE_DUAL)
        self.assertEqual(result.cues[0].text, "English captions.\n中文字幕。")

    def test_declared_bilingual_track_can_have_most_cues_missing_one_language(self):
        info = {"subtitles": {"zh-en": [{"name": "中英双语"}]}}
        result = choose_captions(info, lambda *_: [
            TimedText(0, 1000, "原文。"),
            TimedText(1000, 2000, "中文字幕。\nEnglish captions."),
            TimedText(2000, 3000, "One language."),
        ])
        self.assertEqual(result.source, NATIVE_PARTIAL)
        self.assertEqual([cue.text for cue in result.cues], [
            "<lang zh>原文。</lang>", "English captions.\n中文字幕。", "<lang en>One language.</lang>",
        ])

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
            patch("batch_srt.gemma_request"),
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

    def test_mixed_tracks_fill_both_directions_and_preserve_languages_through_studio_raw_srt(self):
        info = {"duration": 5, "subtitles": {"en": [{"name": "English"}], "zh": [{"name": "Chinese"}]}}
        tracks = {
            "English": [TimedText(0, 3000, "English.")],
            "Chinese": [TimedText(1000, 3000, "原生中文。"), TimedText(3000, 4000, "2026")],
        }
        native = choose_captions(info, lambda items, *_: tracks[items[0]["name"]])
        with (
            tempfile.TemporaryDirectory() as root,
            patch("batch_srt.youtube_captions", return_value=native),
            patch("batch_srt.download_audio") as download,
            patch("batch_srt.local_gemma", return_value="mock-model"),
            patch("batch_srt.gemma_request") as load_model,
            patch("batch_srt.polish_and_translate", side_effect=[
                [("2026", "2026")], [("English.", "补译中文。")],
            ]) as translate,
        ):
            folder = Path(root)
            raw = folder / "raw"
            with patch("sys.argv", ["batch_srt", "--url", "https://www.youtube.com/watch?v=testdemo123",
                                    "--asr-only", "--output-dir", str(raw)]):
                batch_srt.main()
            self.assertEqual(json.loads((raw / "transcript.json").read_text())["sourceType"], NATIVE_PARTIAL)
            with patch("sys.argv", ["batch_srt", "--transcript", str(raw / "testdemo123.source.srt"),
                                    "--source-duration", "5", "--language", "en", "--source-type", NATIVE_PARTIAL,
                                    "--output-dir", str(folder / "final")]):
                batch_srt.main()
            download.assert_not_called()
            load_model.assert_called_once_with("mock-model")
            self.assertEqual([call(*invocation.args) for invocation in translate.call_args_list],
                             [call(["2026"], "英文"), call(["English."], "简体中文")])
            self.assertTrue(all(not invocation.kwargs["correct_source"] for invocation in translate.call_args_list))
            cues = read_srt((folder / "final/testdemo123.source.en-zh.srt").read_bytes(), 5)
            self.assertEqual([(cue.start, cue.end, cue.text) for cue in cues], [
                ("00:00:00,000", "00:00:01,000", "English.\n补译中文。"),
                ("00:00:01,000", "00:00:03,000", "English.\n原生中文。"),
                ("00:00:03,000", "00:00:04,000", "2026\n2026"),
            ])

    def test_old_bilingual_raw_srt_with_a_gap_is_translated(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch("batch_srt.providers", return_value={"api:fixture": {"label": "Fixture"}}),
            patch("batch_srt.polish_and_translate", return_value=[("原文。", "Original.")]) as translate,
        ):
            root = Path(root)
            source = root / "old.srt"
            source.write_text("1\n00:00:00,000 --> 00:00:01,000\n原文。\n", encoding="utf-8")
            with patch("sys.argv", ["batch_srt", "--transcript", str(source), "--source-duration", "2",
                                    "--language", "en", "--source-type", NATIVE_DUAL,
                                    "--translator", "api:fixture", "--output-dir", str(root / "final")]):
                batch_srt.main()
            self.assertEqual(translate.call_args.args, (["原文。"], "英文"))
            self.assertEqual(read_srt((root / "final/old.en-zh.srt").read_bytes())[0].text, "Original.\n原文。")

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
