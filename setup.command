#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

for option in "$@"; do
    case "$option" in
        full|turbo|qwen|gemma-26b) ;;
        *) printf 'Usage: ./setup.command [full] [turbo] [qwen] [gemma-26b]\n' >&2; exit 2 ;;
    esac
done

for program in uv ffmpeg whisper-cli; do
    if ! command -v "$program" >/dev/null; then
        printf '缺少 %s。请先运行 brew install uv ffmpeg whisper-cpp。\n' "$program" >&2
        exit 1
    fi
done

download() {
    local url="$1" destination="$2" sha="$3" candidate
    for candidate in "$destination" "$destination.download"; do
        if [ -f "$candidate" ] && printf '%s  %s\n' "$sha" "$candidate" | shasum -a 256 -c --status; then
            [ "$candidate" = "$destination" ] || mv "$candidate" "$destination"
            return
        fi
    done
    curl --fail --location --retry 2 "$url" --output "$destination.download"
    printf '%s  %s\n' "$sha" "$destination.download" | shasum -a 256 -c
    mv "$destination.download" "$destination"
}

download_whisper() {
    local model="$1" sha="$2" model_cache="${XDG_CACHE_HOME:-$HOME/.cache}/whisper"
    mkdir -p "$model_cache"
    download "https://openaipublic.azureedge.net/main/whisper/models/$sha/$model.pt" \
        "$model_cache/$model.pt" "$sha"
}

download_snapshots() {
    local interpreter="$1"
    shift
    "$interpreter" - "$@" <<'PY'
import sys
from huggingface_hub import snapshot_download

for repository in sys.argv[1:]:
    snapshot_download(repository, allow_patterns=[
        "*.json", "*.safetensors", "*.txt", "*.model", "*.tiktoken", "*.jinja",
    ])
PY
}

mkdir -p .local
download 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin' \
    .local/ggml-base.en.bin a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002
download 'https://argos-net.com/v1/translate-en_zh-1_9.argosmodel' \
    .local/en_zh.argosmodel 433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab

unzip -oq .local/en_zh.argosmodel 'translate-en_zh-1_9/model/*' \
    'translate-en_zh-1_9/sentencepiece.model' -d .local
[ -x .local/venv/bin/python ] || uv venv --python 3.12 .local/venv
uv pip install --python .local/venv/bin/python -r requirements.txt

for option in "$@"; do
    case "$option" in
        full)
            download_whisper large-v3 e5b1a55b89c1367dacf97e3e19bfd829a01529dbfdeefa8caeb59b3f1b81dadb
            uv pip install --python .local/venv/bin/python 'mlx-lm==0.32.2'
            download_snapshots .local/venv/bin/python 'unsloth/gemma-4-E4B-it-UD-MLX-4bit'
            ;;
        turbo)
            download_whisper large-v3-turbo aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a
            ;;
        qwen)
            [ -x .local/qwen-venv/bin/python ] || uv venv --python 3.12 .local/qwen-venv
            uv pip install --python .local/qwen-venv/bin/python 'mlx-qwen3-asr==0.4.4'
            download_snapshots .local/qwen-venv/bin/python 'moona3k/mlx-qwen3-asr-0.6b-8bit' \
                'moona3k/mlx-qwen3-asr-1.7b-8bit' 'Qwen/Qwen3-ForcedAligner-0.6B'
            ;;
        gemma-26b)
            uv pip install --python .local/venv/bin/python 'mlx-lm==0.32.2'
            download_snapshots .local/venv/bin/python 'mlx-community/gemma-4-26b-a4b-it-4bit'
            ;;
    esac
done
printf '\nSetup complete. Run ./start.command to start the local service.\n'
