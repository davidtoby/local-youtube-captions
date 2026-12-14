#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [ ! -x .local/venv/bin/python ] || [ ! -f .local/translate-en_zh-1_9/model/model.bin ]; then
    printf '请先运行 ./setup.command。\n' >&2
    exit 1
fi
exec .local/venv/bin/python -u server.py "$@"
