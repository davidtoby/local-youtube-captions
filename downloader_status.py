"""Check the installed downloader and compare it with yt-dlp's stable release."""

import http.client
import json
import re
import subprocess
import threading
import time
from urllib.request import Request, urlopen

RELEASE_URL = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
VERSION = re.compile(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}(?:\.[0-9]{1,8})?")
_release_lock = threading.Lock()
_release_version = None
_release_expires = 0


def version_string(value):
    return value if isinstance(value, str) and VERSION.fullmatch(value) else None


def installed_version():
    try:
        result = subprocess.run(
            ["yt-dlp", "--ignore-config", "--version"], capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=True, timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return version_string(result.stdout.strip())


def stable_release():
    global _release_version, _release_expires
    with _release_lock:
        if time.monotonic() < _release_expires:
            return _release_version
        request = Request(RELEASE_URL, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "Local-YouTube-Captions"})
        try:
            with urlopen(request, timeout=2) as response:
                data = json.loads(response.read(128 * 1024))
            _release_version = version_string(data.get("tag_name")) if isinstance(data, dict) else None
        except (OSError, ValueError, http.client.HTTPException):
            _release_version = None
        _release_expires = time.monotonic() + (6 * 60 * 60 if _release_version else 5 * 60)
        return _release_version


def update_available(installed, latest):
    if not installed or not latest:
        return False
    return tuple(map(int, installed.split("."))) < tuple(map(int, latest.split(".")))
