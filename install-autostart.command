#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [ "$#" -ne 0 ]; then
    printf 'Usage: ./install-autostart.command\n' >&2
    exit 2
fi
if [ ! -x .local/venv/bin/python ]; then
    printf 'Run setup.command before installing autostart.\n' >&2
    exit 1
fi
exec .local/venv/bin/python - <<'PY'
import shlex
import subprocess
from pathlib import Path

root = Path.cwd()
marker = "# local-youtube-captions-autostart"
result = subprocess.run(["/usr/bin/crontab", "-l"], capture_output=True, text=True)
if result.returncode and "no crontab for" not in result.stderr:
    raise SystemExit(result.stderr.strip() or "Unable to read the existing crontab.")
rules = result.stdout.splitlines()
start = shlex.quote(str(root / "start.command"))
log = shlex.quote(str(root / ".local/autostart.log"))
command = f"umask 077; /bin/bash {start} --ensure-running >>{log} 2>&1 {marker}"
if "%" in command or "\n" in command:
    raise SystemExit("The project path cannot contain a percent sign or a newline.")
updated = [line for line in rules if not line.endswith(marker)]
updated.extend((f"@reboot {command}", f"* * * * * {command}"))
if rules != updated:
    subprocess.run(["/usr/bin/crontab", "-"], input="\n".join(updated) + "\n", text=True, check=True)
print(f"Startup and recovery scheduled. Log: {root / '.local/autostart.log'}")
PY
