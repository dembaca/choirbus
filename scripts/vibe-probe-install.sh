#!/bin/bash
# Installs the choirbus-vibe probe plugin into a Vibe plugins directory.
#
# Probe only (issue #532): copies vibe/ (dereferencing the skill symlink) and
# merges the CB_* settings into the installed mcp.json — Vibe starts a
# plugin's MCP server with a default environment plus that file's env, so
# the session's CB_* values must be written there at install time. No secret
# and no machine path belongs in the repository copy; this script adds them
# to the installed copy only.
#
# Then run /reload-plugins in Vibe.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: vibe-probe-install.sh --checkout /ABS/PATH/choirbus --workspace /ABS/PATH/project
                             [--plugins-dir DIR] [--join-url URL]
                             [--responsible-human NAME] [--venv DIR]
  --plugins-dir       Vibe plugins directory (default: ${VIBE_HOME:-~/.vibe}/plugins)
  --checkout          the choirbus checkout the server runs from (CB_AGENT_BUS_ROOT)
  --source            the vibe/ plugin directory to copy (default: <checkout>/vibe)
  --server-home       HOME for the MCP server process, pinned into its env: the
                      server's login store is $HOME/.local/state/choirbus, so pinning
                      it keeps one login across sandboxed and bare sessions
  --workspace         the project directory the bus session serves (CB_WORKSPACE)
  --join-url          CB_JOIN_URL of the console (default: $CB_JOIN_URL from the
                      environment, if set)
  --responsible-human CB_RESPONSIBLE_HUMAN (Vibe needs it beside CB_JOIN_URL,
                      adapters/vibe.md)
  --venv              UV_PROJECT_ENVIRONMENT for the server (default: a venv-vibe-<hash>
                      under ~/.cache/choirbus, as server.sh computes)
EOF
}

plugins_dir="${VIBE_HOME:-$HOME/.vibe}/plugins"
checkout=""
source_dir=""
server_home=""
workspace=""
join_url="${CB_JOIN_URL:-}"
responsible_human=""
venv=""

while [ $# -gt 0 ]; do
  case "$1" in
    --plugins-dir) plugins_dir="$2"; shift 2 ;;
    --checkout) checkout="$2"; shift 2 ;;
    --source) source_dir="$2"; shift 2 ;;
    --server-home) server_home="$2"; shift 2 ;;
    --workspace) workspace="$2"; shift 2 ;;
    --join-url) join_url="$2"; shift 2 ;;
    --responsible-human) responsible_human="$2"; shift 2 ;;
    --venv) venv="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -z "$checkout" ] || [ -z "$workspace" ]; then
  usage >&2
  exit 2
fi
checkout="$(cd "$checkout" && pwd)"
[ -n "$source_dir" ] || source_dir="$checkout/vibe"
source_dir="$(cd "$source_dir" && pwd)"
target="$plugins_dir/choirbus-vibe"

if [ ! -f "$source_dir/plugin.json" ]; then
  echo "no plugin.json in $source_dir" >&2
  exit 1
fi

rm -rf "$target"
mkdir -p "$plugins_dir"
# -L dereferences the skill symlink, so the installed plugin is self-contained.
cp -RL "$source_dir" "$target"

# The status line hook needs the server's state directory (the server's HOME is
# pinned in mcp.json below, so this names it whatever HOME the session runs
# with); the repository copy has no machine paths.
if [ -n "$server_home" ]; then
  printf 'CB_PROBE_STATE_DIR="%s/.local/state/choirbus"\n' "$server_home" \
    > "$target/hooks/probe-env.sh"
fi

python3 - "$target/mcp.json" \
  --checkout "$checkout" \
  --workspace "$workspace" \
  --server-home "$server_home" \
  --join-url "$join_url" \
  --responsible-human "$responsible_human" \
  --venv "$venv" <<'PY'
import json, sys

path = sys.argv[1]
values = {}
args = sys.argv[2:]
for i in range(0, len(args) - 1, 2):
    values[args[i].lstrip("-").replace("-", "_")] = args[i + 1]

with open(path) as handle:
    config = json.load(handle)

server = config["mcpServers"]["choirbus-vibe"]
env = server.setdefault("env", {})
env["CB_AGENT_BUS_ROOT"] = values["checkout"]
env["CB_WORKSPACE"] = values["workspace"]
if values.get("server_home"):
    env["HOME"] = values["server_home"]
# As under OpenCode and pi: a workspace-keyed server, never a Claude Code one.
env["CLAUDE_CODE_SESSION_ID"] = ""
env["CLAUDE_PROJECT_DIR"] = ""
env["CB_CHANNEL_PUSH"] = "0"
if values.get("venv"):
    env["UV_PROJECT_ENVIRONMENT"] = values["venv"]
if values.get("join_url"):
    env["CB_JOIN_URL"] = values["join_url"]
if values.get("responsible_human"):
    env["CB_RESPONSIBLE_HUMAN"] = values["responsible_human"]

with open(path, "w") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")
PY

echo "installed choirbus-vibe (probe) in $target"
echo "next: run /reload-plugins in Vibe, then check /plugins and /hooks"
