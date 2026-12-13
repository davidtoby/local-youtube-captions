#!/bin/bash
set -euo pipefail
script_dir="$(cd "$(dirname "$0")" && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [ ! -x "$script_dir/.local/venv/bin/python" ]; then
    printf '请先运行项目内的 setup.command。\n' >&2
    exit 1
fi
exec "$script_dir/.local/venv/bin/python" "$script_dir/batch_srt.py" "$@"
