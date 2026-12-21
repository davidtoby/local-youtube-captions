import io
import unittest
from unittest.mock import patch
from urllib.error import URLError

import downloader_status


class DownloaderStatusTest(unittest.TestCase):
    def test_compares_stable_and_nightly_versions(self):
        self.assertTrue(downloader_status.update_available("2026.10.26", "2026.12.12"))
        for installed in ("2026.12.12", "2026.12.12.1234", "2026.12.18", None):
            with self.subTest(installed=installed):
                self.assertFalse(downloader_status.update_available(installed, "2026.12.12"))

    def test_stable_lookup_is_cached(self):
        with (
            patch.object(downloader_status, "_release_expires", 0),
            patch.object(downloader_status, "_release_version", None),
            patch("downloader_status.urlopen", return_value=io.BytesIO(b'{"tag_name":"2026.12.12"}')) as http,
        ):
            self.assertEqual(downloader_status.stable_release(), "2026.12.12")
            self.assertEqual(downloader_status.stable_release(), "2026.12.12")
            http.assert_called_once()

    def test_network_failure_does_not_report_a_new_version(self):
        with (
            patch.object(downloader_status, "_release_expires", 0),
            patch.object(downloader_status, "_release_version", None),
            patch("downloader_status.urlopen", side_effect=URLError("offline")),
        ):
            self.assertIsNone(downloader_status.stable_release())
