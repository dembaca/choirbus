#!/bin/sh
# Starts the #1473 host inside a corral sandbox: `corral run claude --command <this file> -- <host args>`.
# It uses the Python of mcp/.venv (made beforehand with `uv sync --directory mcp`, outside the sandbox)
# and the experiment's source next to this file; it reads no other environment than corral passes.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../../.." && pwd)
py="$repo/mcp/.venv/bin/python"
[ -x "$py" ] || { echo "run-host.sh: $py is missing: run 'uv sync --directory mcp' outside the sandbox" >&2; exit 2; }
PYTHONPATH="$here/../src" exec "$py" -m acpx.host "$@"
