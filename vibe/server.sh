#!/bin/sh
# Starts the bus's MCP server for a choirbus-vibe plugin install.
#
# Two shapes of install:
#  - dev: this directory is the vibe/ directory of a choirbus checkout (or a
#    copy of it); the checkout is found one level up, or named by
#    CB_AGENT_BUS_ROOT when the copy sits elsewhere.
#  - package (later): the plugin carries the server start of the OpenCode and
#    pi packages (start.py with the commit's pins); not built yet.
#
# Vibe starts a plugin's MCP server with a default environment plus the
# mcp.json env: the CB_* settings of the session do NOT reach it, so the
# installed mcp.json carries them (scripts/vibe-probe-install.sh writes it).
set -eu

root="${CB_AGENT_BUS_ROOT:-}"
if [ -z "$root" ]; then
  here="$(cd "$(dirname "$0")" && pwd -P)"
  if [ -d "$here/../mcp" ]; then
    root="$(cd "$here/.." && pwd -P)"
  fi
fi
if [ -z "$root" ] || [ ! -f "$root/mcp/pyproject.toml" ]; then
  echo "choirbus-vibe: no choirbus checkout found; set CB_AGENT_BUS_ROOT in mcp.json env" >&2
  exit 1
fi

# uv writes its environment outside the checkout, as under OpenCode and pi.
if [ -z "${UV_PROJECT_ENVIRONMENT:-}" ]; then
  if command -v shasum >/dev/null 2>&1; then
    hash="$(printf '%s' "$root" | shasum -a 256 | cut -c1-12)"
  else
    hash="$(printf '%s' "$root" | sha256sum | cut -c1-12)"
  fi
  UV_PROJECT_ENVIRONMENT="${HOME}/.cache/choirbus/venv-vibe-$hash"
  export UV_PROJECT_ENVIRONMENT
fi

exec uv run --locked --directory "$root/mcp" choirbus-mcp
