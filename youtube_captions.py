"""Read and align YouTube's existing English and Chinese caption tracks."""

import html
import json
import math
import re
import subprocess
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_TRACK_BYTES = 8 * 1024 * 1024
HAN = re.compile(r"[\u3400-\u9fff]")
CLOCK = r"(?:(?:\d+):)?[0-5]\d:[0-5]\d[.,]\d{3}"
TIMING = re.compile(rf"^\s*({CLOCK})\s+-->\s+({CLOCK})(?:\s|$)")
FORMAT_ORDER = ("json3", "vtt", "srt")
CHINESE_CODES = {"zh", "cmn", "yue"}
NATIVE_SINGLE = "native-single"
NATIVE_DUAL = "native-bilingual"
NATIVE_PARTIAL = "native-partial"
AUDIO = "audio"
SOURCES = (AUDIO, NATIVE_SINGLE, NATIVE_DUAL, NATIVE_PARTIAL)


@dataclass(frozen=True)
class TimedText:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class NativeCaptions:
    cues: list[TimedText]
    language: str
    duration: float
    source: str


def _clock_ms(text):
    units = [int(value) for value in re.split(r"[:.,]", text)]
    hours, minutes, seconds, millis = [0] * (4 - len(units)) + units
    return (hours * 3600 + minutes * 60 + seconds) * 1000 + millis


def timecode(ms):
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"


def _plain(text):
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    markup = rf"<{CLOCK}>|</?(?:c|v|i|b|u|ruby|rt|lang|font)(?:[ .][^>\n]*)?>"
    text = html.unescape(re.sub(markup, "", text, flags=re.I))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def parse_track(payload, fmt, duration):
    text = payload.decode("utf-8-sig")
    parsed = []
    if fmt == "json3":
        for event in json.loads(text).get("events", []):
            if not isinstance(event, dict):
                continue
            start, length = event.get("tStartMs"), event.get("dDurationMs")
            if type(start) is not int or type(length) is not int:
                continue
            content = "".join(
                part.get("utf8", "") for part in (event.get("segs") or [])
                if isinstance(part, dict) and isinstance(part.get("utf8"), str)
            )
            parsed.append((start, start + length, content))
    else:
        for block in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n")):
            lines = block.splitlines()
            if not lines or lines[0].lstrip().startswith(("NOTE", "STYLE", "REGION")):
                continue
            for index, line in enumerate(lines[:2]):
                timing = TIMING.match(line)
                if timing:
                    start, end = map(_clock_ms, timing.groups())
                    parsed.append((start, end, "\n".join(lines[index + 1:])))
                    break
    latest = round(duration * 1000) + 1500 if duration else math.inf
    cues = []
    for start, end, raw in sorted(parsed, key=lambda cue: cue[0]):
        caption = _plain(raw)
        if caption and 0 <= start < end <= latest:
            cue = TimedText(start, end, caption)
            if not cues or cue != cues[-1]:
                cues.append(cue)
    return cues


def _language(key):
    prefix = key.lower().split("-", 1)[0]
    return "zh" if prefix in CHINESE_CODES else "en" if prefix == "en" else ""


def _paired(text):
    english, chinese = [], []
    for line in re.split(r"\n|\s*[|｜]\s*", text):
        line = line.strip()
        if HAN.search(line):
            chinese.append(line)
        elif line and re.search(r"[A-Za-z]", line):
            english.append(line)
    return " ".join(english), " ".join(chinese)


def _looks_bilingual(cues):
    count = sum(bool(en and zh) for en, zh in (_paired(cue.text) for cue in cues))
    return count > 0 and count * 2 >= len(cues)


def _native_text(en, zh):
    if en and zh:
        return f"{en}\n{zh}"
    # Keep the source language explicit when a raw SRT crosses machines.
    return f"<lang en>{en}</lang>" if en else f"<lang zh>{zh}</lang>"


def native_languages(text):
    lines = text.splitlines()
    if len(lines) == 2:
        return tuple(lines)
    tagged = re.fullmatch(r"<lang (en|zh)>(.+)</lang>", text)
    if tagged:
        language, line = tagged.groups()
        return (line, "") if language == "en" else ("", line)
    # v0.5.7 raw SRTs did not tag the language at gaps between tracks.
    return ("", text) if HAN.search(text) else (text, "")


def native_pair_source(cues):
    return NATIVE_PARTIAL if any(not all(native_languages(cue.text)) for cue in cues) else NATIVE_DUAL


def align_tracks(english, chinese):
    """Use both native time axes and keep whichever track exists in each interval."""
    edges = {}
    for lang, track in enumerate((english, chinese)):
        for index, cue in enumerate(track):
            edges.setdefault(cue.start_ms, []).append((lang, index, cue.text))
            edges.setdefault(cue.end_ms, []).append((lang, index, None))
    times = sorted(edges)
    active = ({}, {})
    cues = []
    for begin, end in zip(times, times[1:]):
        for lang, index, text in edges[begin]:
            if text is None:
                active[lang].pop(index, None)
            else:
                active[lang][index] = " ".join(text.split())
        lines = [" ".join(dict.fromkeys(track.values())) for track in active]
        if not any(lines):
            continue
        text = _native_text(*lines)
        if cues and cues[-1].text == text and cues[-1].end_ms == begin:
            cues[-1] = TimedText(cues[-1].start_ms, end, text)
        else:
            cues.append(TimedText(begin, end, text))
    return cues


def _caption_url(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    return (
        parsed.scheme == "https" and (host == "youtube.com" or host.endswith(".youtube.com"))
        and parsed.path == "/api/timedtext" and not parsed.username and not parsed.password
        and parsed.port in (None, 443)
    )


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_track(track, headers, duration):
    opener = build_opener(NoRedirect())
    for fmt in FORMAT_ORDER:
        for item in track:
            if not isinstance(item, dict) or item.get("ext") != fmt:
                continue
            url = item.get("url")
            if not isinstance(url, str):
                continue
            try:
                if not _caption_url(url) or "tlang" in parse_qs(urlsplit(url).query):
                    continue
                with opener.open(Request(url, headers=headers), timeout=8) as response:
                    payload = response.read(MAX_TRACK_BYTES + 1)
                if len(payload) <= MAX_TRACK_BYTES:
                    cues = parse_track(payload, fmt, duration)
                    if cues:
                        return cues
            except (OSError, ValueError, AttributeError):
                continue
    return []


def _rank(lang, key):
    preferred = ("zh-hans", "zh-cn", "zh", "zh-hant", "zh-tw") if lang == "zh" else ("en", "en-us", "en-gb")
    key = key.lower().removesuffix("-orig")
    return preferred.index(key) if key in preferred else len(preferred)


def choose_captions(info, fetch=fetch_track):
    seconds = info.get("duration")
    duration = float(seconds) if type(seconds) in (float, int) and math.isfinite(seconds) and seconds > 0 else None
    meta_headers = info.get("http_headers") or {}
    headers = {key: val for key, val in meta_headers.items()
               if key.lower() in {"user-agent", "accept-language", "referer"}}
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    found = {}
    for key, formats in manual.items():
        pieces = set(re.split(r"[-_]", key.lower()))
        label = formats[0].get("name", "") if formats else ""
        if ("en" in pieces and pieces & CHINESE_CODES) or re.search(r"bilingual|双语|雙語|中英", label or "", re.I):
            cues = fetch(formats, headers, duration)
            if cues:
                return _dual_from_track(cues, duration, _language(key))
    for language in ("en", "zh"):
        keys = sorted((key for key in manual if _language(key) == language), key=lambda key: _rank(language, key))
        for key in keys[:2]:
            cues = fetch(manual[key], headers, duration)
            if cues:
                if _looks_bilingual(cues):
                    return _dual_from_track(cues, duration, language)
                found[language] = cues
                break
    if len(found) < 2:
        # An original auto-caption track is useful; translated auto tracks
        # are deliberately excluded, including those carrying a tlang query.
        for key in sorted(auto):
            language = _language(key)
            if language and language not in found and key.endswith("-orig"):
                cues = fetch(auto[key], headers, duration)
                if cues:
                    found[language] = cues
                    if len(found) == 2:
                        break
    if len(found) == 2:
        cues = align_tracks(found["en"], found["zh"])
        return NativeCaptions(cues, "en", max(duration or 0, cues[-1].end_ms / 1000), native_pair_source(cues))
    if found:
        language, cues = next(iter(found.items()))
        # Keep source text and timing independent of the translation model.
        cues = [TimedText(c.start_ms, c.end_ms, " ".join(c.text.split())) for c in cues]
        return NativeCaptions(cues, language, max(duration or 0, max(c.end_ms for c in cues) / 1000), NATIVE_SINGLE)
    return None


def _dual_from_track(cues, duration, language):
    aligned = []
    for cue in cues:
        en, zh = _paired(cue.text)
        if not (en or zh):
            line = " ".join(cue.text.split())
            en, zh = ("", line) if language == "zh" else (line, "")
        aligned.append(TimedText(cue.start_ms, cue.end_ms, _native_text(en, zh)))
    return NativeCaptions(aligned, "en", max(duration or 0, max(c.end_ms for c in aligned) / 1000),
                          native_pair_source(aligned))


def youtube_captions(url):
    command = (
        "yt-dlp", "--ignore-config", "--no-playlist", "--skip-download", "--dump-single-json",
        "--no-warnings", "--socket-timeout", "10", "--retries", "0", "--extractor-retries", "0", "--", url,
    )
    try:
        result = subprocess.run(command, capture_output=True, check=True, timeout=30)
        return choose_captions(json.loads(result.stdout))
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError, TypeError):
        print("未能读取 YouTube 字幕，后续使用音轨。", flush=True)
        return None
