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
# The settings a session sets around the server — CB_AGENT_HOMES above all,
# CB_AGENT_LOBBY, CB_TRUSTED_HUMANS, CB_SETTINGS_URL, CB_NATS_CA_FILE,
# CB_RESPONSIBLE_HUMAN, CB_JOIN_URL — are read from this script's
# environment (each with a flag to override). CB_SETTINGS_FINGERPRINT is
# never written: the console's fingerprint travels with CB_SETTINGS_URL.
#
# Then run /reload-plugins in Vibe.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: vibe-probe-install.sh --checkout /ABS/PATH/choirbus --workspace /ABS/PATH/project
                             [--plugins-dir DIR] [--join-url URL]
                             [--responsible-human NAME] [--agent-homes LIST]
                             [--agent-lobby NAME] [--trusted-humans LIST]
                             [--settings-url URL] [--nats-ca-file PATH] [--venv DIR]
  --plugins-dir       Vibe plugins directory (default: ${VIBE_HOME:-~/.vibe}/plugins;
                      refused under corral without this flag or VIBE_HOME, where
                      $HOME is the sandbox's home, not Vibe's)
  --checkout          the choirbus checkout the server runs from (CB_AGENT_BUS_ROOT)
  --source            the vibe/ plugin directory to copy (default: <checkout>/vibe)
  --server-home       HOME for the MCP server process, pinned into its env: the
                      server's login store is $HOME/.local/state/choirbus, so pinning
                      it keeps one login across sandboxed and bare sessions
  --workspace         the project directory the bus session serves (CB_WORKSPACE)
  --join-url          CB_JOIN_URL of the console (default: $CB_JOIN_URL from the
                      environment, if set)
  --responsible-human CB_RESPONSIBLE_HUMAN (Vibe needs it beside CB_JOIN_URL,
                      adapters/vibe.md; default: $CB_RESPONSIBLE_HUMAN from the
                      environment, if set)
  --agent-homes       CB_AGENT_HOMES: the home first, then the guest channels
                      (default: $CB_AGENT_HOMES from the environment, if set)
  --agent-lobby       CB_AGENT_LOBBY (default: $CB_AGENT_LOBBY from the
                      environment, if set)
  --trusted-humans    CB_TRUSTED_HUMANS, whose yes counts (default:
                      $CB_TRUSTED_HUMANS from the environment, if set)
  --settings-url      CB_SETTINGS_URL of the console (default: $CB_SETTINGS_URL
                      from the environment, if set; CB_SETTINGS_FINGERPRINT is
                      never written)
  --nats-ca-file      CB_NATS_CA_FILE (default: $CB_NATS_CA_FILE from the
                      environment, if set)
  --venv              UV_PROJECT_ENVIRONMENT for the server (default: a venv-vibe-<hash>
                      under ~/.cache/choirbus, as server.sh computes)
EOF
}

plugins_dir="${VIBE_HOME:-$HOME/.vibe}/plugins"
plugins_dir_given=0
checkout=""
source_dir=""
server_home=""
workspace=""
join_url="${CB_JOIN_URL:-}"
responsible_human="${CB_RESPONSIBLE_HUMAN:-}"
agent_homes="${CB_AGENT_HOMES:-}"
agent_lobby="${CB_AGENT_LOBBY:-}"
trusted_humans="${CB_TRUSTED_HUMANS:-}"
settings_url="${CB_SETTINGS_URL:-}"
nats_ca_file="${CB_NATS_CA_FILE:-}"
venv=""

while [ $# -gt 0 ]; do
  case "$1" in
    --plugins-dir) plugins_dir="$2"; plugins_dir_given=1; shift 2 ;;
    --checkout) checkout="$2"; shift 2 ;;
    --source) source_dir="$2"; shift 2 ;;
    --server-home) server_home="$2"; shift 2 ;;
    --workspace) workspace="$2"; shift 2 ;;
    --join-url) join_url="$2"; shift 2 ;;
    --responsible-human) responsible_human="$2"; shift 2 ;;
    --agent-homes) agent_homes="$2"; shift 2 ;;
    --agent-lobby) agent_lobby="$2"; shift 2 ;;
    --trusted-humans) trusted_humans="$2"; shift 2 ;;
    --settings-url) settings_url="$2"; shift 2 ;;
    --nats-ca-file) nats_ca_file="$2"; shift 2 ;;
    --venv) venv="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -z "$checkout" ] || [ -z "$workspace" ]; then
  usage >&2
  exit 2
fi

# Under corral $HOME is the sandbox's private home, not the host's: the
# default would install into the sandbox, where Vibe (on the host) never
# looks. VIBE_HOME or an explicit --plugins-dir names the real one.
if [ "$plugins_dir_given" -eq 0 ] && [ -z "${VIBE_HOME:-}" ] && [ -n "${CORRAL_SANDBOX:-}" ]; then
  echo "refused: under corral the default plugins dir is the sandbox's \$HOME/.vibe," >&2
  echo "not Vibe's: pass --plugins-dir /ABS/PATH/.vibe/plugins (or set VIBE_HOME)" >&2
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
  --agent-homes "$agent_homes" \
  --agent-lobby "$agent_lobby" \
  --trusted-humans "$trusted_humans" \
  --settings-url "$settings_url" \
  --nats-ca-file "$nats_ca_file" \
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
# The session's settings Vibe does not pass to a plugin's server; each is
# written only when set. CB_SETTINGS_FINGERPRINT never is: the console's
# fingerprint travels with CB_SETTINGS_URL.
if values.get("agent_homes"):
    env["CB_AGENT_HOMES"] = values["agent_homes"]
if values.get("agent_lobby"):
    env["CB_AGENT_LOBBY"] = values["agent_lobby"]
if values.get("trusted_humans"):
    env["CB_TRUSTED_HUMANS"] = values["trusted_humans"]
if values.get("settings_url"):
    env["CB_SETTINGS_URL"] = values["settings_url"]
if values.get("nats_ca_file"):
    env["CB_NATS_CA_FILE"] = values["nats_ca_file"]

with open(path, "w") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")
PY

echo "installed choirbus-vibe (probe) in $target"
echo "next: run /reload-plugins in Vibe, then check /plugins and /hooks"
