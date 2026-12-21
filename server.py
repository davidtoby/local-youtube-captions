"""Loopback service for Local YouTube Captions."""

import base64
import fcntl
import hashlib
import json
import logging
import re
import signal
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from batch_jobs import BatchJobs
from downloader_status import installed_version, stable_release, update_available, version_string
from studio import StudioError
from translation import EnglishToChinese

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / ".local"
PORT = 8769
HOST = f"127.0.0.1:{PORT}"
MANIFEST = json.loads((ROOT / "extension/manifest.json").read_text())
KEY = base64.b64decode(MANIFEST["key"])
EXTENSION_ID = hashlib.sha256(KEY).hexdigest()[:32].translate(
    str.maketrans("0123456789abcdef", "abcdefghijklmnop")
)
ORIGIN = f"chrome-extension://{EXTENSION_ID}"
MAX_SECONDS = 8
VIDEO_JOB = re.compile(r"/(batch|transcript)/([A-Za-z0-9_-]{11})(/export|/artifact)?")


class CaptionEngine:
    def __init__(self):
        self.translator = EnglishToChinese(MODELS / "translate-en_zh-1_9")
        self.whisper_model = MODELS / "ggml-base.en.bin"
        if not self.whisper_model.is_file():
            raise FileNotFoundError("请先运行 ./setup.command 下载 Whisper 模型。")

    def captions(self, pcm, sample_rate):
        duration_ms = len(pcm) / (2 * sample_rate) * 1000
        with tempfile.TemporaryDirectory(prefix="local-captions-") as directory:
            audio = Path(directory) / "audio.wav"
            output = Path(directory) / "captions"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "s16le",
                 "-ar", str(sample_rate), "-ac", "1", "-i", "pipe:0",
                 "-ar", "16000", str(audio)],
                input=pcm, check=True, stderr=subprocess.PIPE, timeout=10,
            )
            subprocess.run(
                ["whisper-cli", "-m", str(self.whisper_model), "-f", str(audio),
                 "-l", "en", "-sns", "-ml", "90", "-sow", "-oj", "-of", str(output)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20,
            )
            transcription = json.loads(output.with_suffix(".json").read_text())["transcription"]

        cues = []
        for segment in transcription:
            text = segment["text"].strip()
            start = max(0, segment["offsets"]["from"])
            end = min(duration_ms, segment["offsets"]["to"])
            if text and end > start and any(letter.isalnum() for letter in text):
                cues.append({"start": start / 1000, "end": end / 1000, "en": text})

        if cues:
            translations = self.translator.translate([cue["en"] for cue in cues])
            for cue, translation in zip(cues, translations, strict=True):
                cue["zh"] = translation
        return cues


class CaptionServer(ThreadingHTTPServer):
    def __init__(self, port=PORT, cache=MODELS / "caption-cache", downloads=None):
        self.batch_jobs = BatchJobs(cache, downloads, ORIGIN)
        super().__init__(("127.0.0.1", port), CaptionHandler)
        self.engine = CaptionEngine()
        self.inference = threading.Lock()

    def server_close(self):
        self.batch_jobs.close()
        super().server_close()

    def get_request(self):
        connection, client = super().get_request()
        connection.settimeout(10)
        return connection, client


class CaptionHandler(BaseHTTPRequestHandler):
    def write_json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Origin")
        if self.headers.get("Origin") == ORIGIN:
            self.send_header("Access-Control-Allow-Origin", ORIGIN)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def valid_host(self):
        if self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}":
            return True
        self.write_json(403, {"error": "Forbidden host"})
        return False

    def valid_extension(self):
        if self.valid_host():
            if self.headers.get("Origin") == ORIGIN:
                return True
            self.write_json(403, {"error": "Forbidden origin"})
        return False

    def do_GET(self):
        if not self.valid_host():
            return
        request = urlsplit(self.path)
        if request.path == "/health":
            self.write_json(200, {"service": "local-youtube-captions"})
            return
        if self.headers.get("X-Local-Captions") != "1" or self.headers.get("Origin") not in (None, ORIGIN):
            self.write_json(403, {"error": "Forbidden origin"})
            return
        if request.path == "/config":
            self.write_json(200, self.server.batch_jobs.config(parse_qs(request.query).get("target", [None])[0]))
            return
        if request.path == "/downloader":
            self.downloader(parse_qs(request.query).get("target", [None])[0])
            return
        batch = VIDEO_JOB.fullmatch(request.path)
        if not batch or batch[3] == "/export":
            self.write_json(404, {"error": "Not found"})
            return
        raw = batch[1] == "transcript"
        if (raw or batch[3] == "/artifact") and self.headers.get("Origin") != ORIGIN:
            self.write_json(403, {"error": "Forbidden origin"})
            return
        try:
            if batch[3] == "/artifact":
                status = self.server.batch_jobs.artifact(batch[2], raw=raw)
                if status is None:
                    self.write_json(404, {"error": "字幕文件尚未生成。"})
                    return
            else:
                status = self.server.batch_jobs.status(batch[2], include_cues=request.query == "cues=1", raw=raw)
        except (OSError, ValueError):
            self.write_json(500, {"error": "无法读取本地字幕缓存。"})
            return
        self.write_json(200, status)

    def downloader(self, target):
        if target is None:
            self.write_json(200, {"installed": installed_version()})
            return
        if target == "studio":
            studio = self.server.batch_jobs.studio
            if not studio:
                self.write_json(400, {"error": "未配置 Mac Studio。"})
                return
            try:
                installed = version_string(studio.request("/downloader", timeout=3).get("installed"))
            except StudioError:
                self.write_json(200, {"device": studio.label, "unreachable": True})
                return
            device = studio.label
        elif target == "local":
            installed, device = installed_version(), "本机"
        else:
            self.write_json(400, {"error": "计算设备选项无效。"})
            return
        latest = stable_release() if installed else None
        self.write_json(200, {"device": device, "installed": installed, "latest": latest,
                              "updateAvailable": update_available(installed, latest)})

    def do_OPTIONS(self):
        if not self.valid_extension():
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Local-Captions")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Vary", "Origin")
        self.end_headers()

    def read_job_options(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 <= size <= 8192:
            raise ValueError("选项大小无效。")
        if not size:
            return {}
        options = json.loads(self.rfile.read(size))
        if not isinstance(options, dict):
            raise ValueError("字幕选项格式无效。")
        return options

    def do_POST(self):
        if not self.valid_extension():
            return
        request = urlsplit(self.path)
        batch = VIDEO_JOB.fullmatch(request.path)
        if batch or request.path == "/config":
            try:
                values = self.read_job_options()
                if not batch:
                    self.write_json(200, {"defaults": self.server.batch_jobs.save_defaults(values)})
                    return
                raw = batch[1] == "transcript"
                if batch[3] == "/artifact" or (raw and batch[3] == "/export"):
                    self.write_json(405, {"error": "请使用 GET 读取字幕文件。"})
                    return
                if batch[3] == "/export":
                    status = self.server.batch_jobs.export(batch[2], values)
                else:
                    status = self.server.batch_jobs.start(batch[2], values, raw=raw)
            except ValueError as error:
                self.write_json(400, {"error": str(error)})
                return
            except OSError:
                self.write_json(500, {"error": "本地字幕配置或缓存写入失败。"})
                return
            except RuntimeError as error:
                self.write_json(409, {"error": str(error)})
                return
            self.write_json(202 if status["state"] == "working" else 200, status)
            return
        if request.path != "/caption":
            self.write_json(404, {"error": "Not found"})
            return
        try:
            rate, = parse_qs(request.query).get("rate", ())
            rate = int(rate)
            size = int(self.headers.get("Content-Length", ""))
            if not (
                16000 <= rate <= 96000 and 0 < size <= rate * 2 * MAX_SECONDS
                and size % 2 == 0
                and self.headers.get("Content-Type") == "application/octet-stream"
            ):
                raise ValueError
        except ValueError:
            self.write_json(400, {"error": "Expected up to eight seconds of mono PCM16."})
            return

        try:
            pcm = self.rfile.read(size)
            if len(pcm) != size:
                self.write_json(400, {"error": "Incomplete audio"})
                return
            if not self.server.inference.acquire(blocking=False):
                self.write_json(503, {"error": "Whisper 正在处理上一段音频。"})
                return
            try:
                cues = self.server.engine.captions(pcm, rate)
            finally:
                self.server.inference.release()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            details = getattr(error, "stderr", None)
            logging.error("Audio processing failed: %s", details[-1500:] if details else error)
            self.write_json(500, {"error": "本地字幕生成失败。请查看终端窗口。"})
            return
        self.write_json(200, {"cues": cues})

    def log_request(self, code="-", size="-"):
        if not str(code).startswith("2"):
            super().log_request(code, size)


def main():
    def stop(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    with (MODELS / "caption-service.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if "--ensure-running" not in sys.argv:
                print(f"本地字幕服务已在 http://{HOST} 运行。")
            return
        try:
            with CaptionServer() as server:
                print(f"本地字幕服务已启动 · http://{HOST} · Ctrl+C 停止")
                server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
