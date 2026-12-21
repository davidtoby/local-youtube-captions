"""Reach services on a remote loopback interface through a trusted SSH host."""

import json
import re
import shlex
import subprocess

SSH_DESTINATION = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*")
STUDIO_ROUTE = re.compile(r"/config\?target=local|/downloader|/(?:batch|transcript)/[A-Za-z0-9_-]{11}(?:/artifact)?")


class StudioError(RuntimeError):
    pass


class Studio:
    def __init__(self, destination, label, origin):
        self.destination = destination
        self.label = label
        self.origin = origin

    @classmethod
    def configured(cls, path, origin):
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Mac Studio 的连接配置无效。")
        destination = data.get("destination")
        label = data.get("label", "Mac Studio")
        if not isinstance(destination, str) or not SSH_DESTINATION.fullmatch(destination):
            raise ValueError("Mac Studio 的 SSH 地址无效。")
        if not isinstance(label, str) or not label.strip() or len(label) > 40:
            raise ValueError("Mac Studio 的显示名称无效。")
        return cls(destination, label.strip(), origin)

    def request(self, path, body=None, timeout=5):
        if not STUDIO_ROUTE.fullmatch(path):
            raise ValueError("Mac Studio 的请求路径无效。")
        return self._loopback_json("字幕服务", 8769, path, body, timeout, (
            "--header", "X-Local-Captions: 1", "--header", f"Origin: {self.origin}",
        ))

    def ollama_chat(self, body, timeout=180):
        return self._loopback_json("Ollama", 11434, "/api/chat", body, timeout)

    def _loopback_json(self, service, port, path, body, timeout, headers=()):
        args = [
            "/usr/bin/curl", "-q", "--noproxy", "*", "--silent", "--show-error",
            "--max-time", str(timeout), "--max-filesize", str(8 * 1024 * 1024),
            *headers, "--write-out", "\n%{http_code}", f"http://127.0.0.1:{port}{path}",
        ]
        data = ""
        if body is not None:
            args.extend(("--header", "Content-Type: application/json", "--data-binary", "@-"))
            data = json.dumps(body, ensure_ascii=False)
        try:
            response = subprocess.run(
                ["/usr/bin/ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                 "-oForwardAgent=no", "-oForwardX11=no", "-oClearAllForwardings=yes",
                 "-oConnectTimeout=3", "-oConnectionAttempts=1", self.destination, shlex.join(args)],
                input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", timeout=timeout + 3,
            )
        except subprocess.TimeoutExpired:
            raise StudioError(f"等待 {self.label} 上的{service}请求完成超时。") from None
        except OSError:
            raise StudioError(f"无法启动连接 {self.label} 所需的本机 SSH 命令。") from None
        if response.returncode == 255:
            raise StudioError(f"与 {self.label} 的 SSH 会话建立失败或中断（退出码 255）。")
        if response.returncode == 7:
            raise StudioError(f"无法连接 {self.label} 上的{service}（curl 退出码 7）。")
        if response.returncode == 28:
            raise StudioError(f"{self.label} 上的{service}请求超过 {timeout} 秒（curl 退出码 28）。")
        if response.returncode:
            raise StudioError(f"{self.label} 上的{service}请求失败（远端退出码 {response.returncode}）。")
        payload, _, status = response.stdout.rpartition("\n")
        try:
            result = json.loads(payload)
            code = int(status)
            if not isinstance(result, dict):
                raise ValueError
        except (ValueError, TypeError) as error:
            raise StudioError(f"{self.label} 上的{service}返回了无效的响应。") from error
        if not 200 <= code < 300:
            if service == "字幕服务" and isinstance(result.get("error"), str) and result["error"]:
                raise StudioError(result["error"])
            raise StudioError(f"{self.label} 上的{service}返回 HTTP {code}。")
        return result
