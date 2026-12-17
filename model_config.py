"""Names and local checkpoints for the subtitle service."""

import os
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
TOKEN_FILE = Path.home() / ".key/LLM-API-Key.token"
QWEN_PYTHON = ROOT / ".local/qwen-venv/bin/python"
QWEN_ALIGNER = "Qwen/Qwen3-ForcedAligner-0.6B"
QWEN_REPOS = {
    "qwen-0.6b": "moona3k/mlx-qwen3-asr-0.6b-8bit",
    "qwen-1.7b": "moona3k/mlx-qwen3-asr-1.7b-8bit",
}
GEMMA_MODELS = {
    "gemma": ("Gemma 4 E4B", "unsloth/gemma-4-E4B-it-UD-MLX-4bit"),
    "gemma-26b": ("Gemma 4 26B-A4B · MLX 4-bit", "mlx-community/gemma-4-26b-a4b-it-4bit"),
}
ASR_NAMES = {
    "large-v3": "Whisper Large v3",
    "large-v3-turbo": "Whisper Large v3 Turbo",
    "qwen-0.6b": "Qwen3-ASR 0.6B · MLX 8-bit",
    "qwen-1.7b": "Qwen3-ASR 1.7B · MLX 8-bit",
}
DEFAULTS = {"asr": "large-v3", "editor": "gemma"}
PROVIDER_URL_FIELDS = {
    "openai_chat_completions": "chat_completions_url",
    "openai_responses": "responses_url",
    "anthropic_messages": "messages_url",
    "ollama_chat": "chat_url",
}


def cached_snapshot(repo):
    home = Path(os.environ.get("HF_HOME", Path.home() / ".cache/huggingface"))
    hub = Path(os.environ.get("HF_HUB_CACHE", home / "hub"))
    cache = hub / f"models--{repo.replace('/', '--')}"
    try:
        commit = (cache / "refs/main").read_text(encoding="utf-8").strip()
    except FileNotFoundError as error:
        raise FileNotFoundError(f"未安装本地模型 {repo}") from error
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError(f"无效的本地模型版本 {repo}")
    path = cache / "snapshots" / commit
    if not (path / "config.json").is_file():
        raise FileNotFoundError(f"本地模型未准备就绪：{repo}")
    return path


def asr_available(model):
    if model in QWEN_REPOS:
        try:
            if not QWEN_PYTHON.is_file():
                return False
            for repo in (QWEN_REPOS[model], QWEN_ALIGNER):
                snapshot = cached_snapshot(repo)
                if not any(p.is_file() for p in snapshot.glob("*.safetensors")):
                    return False
            return True
        except (ValueError, OSError):
            return False
    return (CACHE / "whisper" / f"{model}.pt").is_file()


def providers(path=None):
    path = TOKEN_FILE if path is None else path
    try:
        with path.open("rb") as config:
            settings = tomllib.load(config)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError("无法读取本机的字幕模型 API 配置，请检查配置文件格式。") from error
    entries = settings.get("providers", {})
    if not isinstance(entries, dict):
        return {}
    usable = {}
    for key, entry in entries.items():
        if not isinstance(entry, dict) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", key):
            continue
        api = entry.get("api_type")
        if not isinstance(api, str) or api not in PROVIDER_URL_FIELDS:
            continue
        token = entry.get("api_key", "")
        if not isinstance(token, str) or (api != "ollama_chat" and not token.strip()):
            continue
        endpoint = entry.get(PROVIDER_URL_FIELDS[api])
        if not isinstance(endpoint, str) or not isinstance(entry.get("model"), str):
            continue
        url = urlsplit(endpoint)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
            continue
        usable[f"api:{key}"] = {
            "api_type": api, "endpoint": endpoint, "model": entry["model"],
            "label": str(entry.get("display_name") or entry["model"]),
            "host": url.hostname, "key": token,
        }
    return usable
