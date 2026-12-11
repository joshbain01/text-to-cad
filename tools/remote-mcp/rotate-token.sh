#!/usr/bin/env bash
# Atomically rotate CAD_GATEWAY_TOKEN in a config.env file.
#
# Serialized via flock; replaces config.env via 0600 temp file + fsync + os.replace + dir fsync
# so readers always observe either the complete old token or the complete new token.
set -euo pipefail

CONFIG="${1:-${CAD_GATEWAY_CONFIG:-}}"
if [[ -z "$CONFIG" ]]; then
  echo "usage: rotate-token.sh <path-to-config.env> [restart-cmd]" >&2
  exit 2
fi
RESTART_CMD="${2:-}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
LOCK_FILE="${CONFIG}.rotate.lock"

exec 9>>"$LOCK_FILE"
flock 9

NEW_TOKEN="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_urlsafe(48))')"
"$PYTHON_BIN" - "$CONFIG" "$NEW_TOKEN" <<'PY'
import os, re, sys, tempfile

path, token = sys.argv[1:]
mode = 0o600
if os.path.exists(path):
    st = os.stat(path)
    mode = st.st_mode & 0o7777
    text = open(path, encoding="utf-8").read()
else:
    text = ""
text, n = re.subn(
    r"^(export\s+)?CAD_GATEWAY_TOKEN=.*$",
    lambda m: f"{m.group(1) or ''}CAD_GATEWAY_TOKEN={token}",
    text,
    flags=re.M,
)
if not n:
    sep = "" if (not text or text.endswith("\n")) else "\n"
    text += f"{sep}CAD_GATEWAY_TOKEN={token}\n"
folder = os.path.dirname(os.path.abspath(path))
os.makedirs(folder, exist_ok=True)
fd, tmp = tempfile.mkstemp(prefix=".config.env.", dir=folder)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)
except BaseException:
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    raise
dfd = os.open(folder, os.O_RDONLY)
try:
    os.fsync(dfd)
finally:
    os.close(dfd)
PY

# Release lock before running restart so child processes cannot inherit fd 9.
flock -u 9
exec 9>&-

# Print the rotated token before running restart so a restart failure never loses it.
echo "$NEW_TOKEN"

if [[ -n "$RESTART_CMD" ]]; then
  bash -c "$RESTART_CMD"
fi
