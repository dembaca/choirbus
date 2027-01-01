#!/bin/bash
# Installs the choirbus-vibe plugin (issue #532) into one project, from a release's checkout.
#
# It builds the server's environment, copies vibe/ beside the target (dereferencing the
# skill symlink), writes the settings into the copy's mcp.json, checks the copy and only
# then puts it in place: whatever fails before that leaves an earlier install as it was.
#
# Vibe starts a plugin's MCP server with a default environment plus the env of mcp.json,
# so the session's CB_* settings must stand there. They come from this script's
# environment alone, each written as it is and only when set; what was written is printed,
# except the owner's pin: it is written like the others and no line of the output holds it.
# No token and no key is among them. How to use it: vibe/README.md.
#
# With CB_JOIN_URL set and no CB_RESPONSIBLE_HUMAN, a terminal asks the person to confirm the
# URL's owner (#1904): only a typed yes writes the name, exactly as the URL has it. Without a
# terminal the script stops, as before. The yes only lifts the login's wait; the mcp.json it
# writes stays agent-writable (RISK-50).
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: vibe-plugin-install.sh --checkout DIR --workspace DIR [--source DIR] [--venv DIR]
  --checkout   the choirbus checkout the server runs from
  --workspace  the project the bus session serves; the plugin goes into its .vibe/plugins
  --source     the plugin directory to copy (default: <checkout>/vibe)
  --venv       the server's Python environment (default: a venv-vibe-<hash> under
               ~/.cache/choirbus, as server.sh computes)

The settings are read from the environment: CB_AGENT_HOMES (required: the home first, then
the guest channels), CB_JOIN_URL, CB_RESPONSIBLE_HUMAN (beside CB_JOIN_URL: asked at a
terminal, required without one), CB_SETTINGS_URL, CB_SETTINGS_FINGERPRINT, CB_TRUSTED_HUMANS,
CB_AGENT_LOBBY, CB_NATS_CA_FILE, CB_OWNER_PIN (the owner's fixed pin: written as the others
are, never printed).
EOF
}

die() {
  echo "vibe-plugin-install: $1" >&2
  exit 1
}

resolved() {
  (cd "$1" 2>/dev/null && pwd -P) || die "no such directory: $1"
}

checkout="" workspace="" source_dir="" venv=""
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --checkout|--workspace|--source|--venv)
      [ -n "${2:-}" ] || { echo "$1 needs a value" >&2; exit 2; } ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  case "$1" in
    --checkout) checkout="$2" ;;
    --workspace) workspace="$2" ;;
    --source) source_dir="$2" ;;
    --venv) venv="$2" ;;
  esac
  shift 2
done
if [ -z "$checkout" ] || [ -z "$workspace" ]; then
  usage >&2
  exit 2
fi

[[ "${CB_AGENT_HOMES:-}" == *[![:space:]]* ]] ||
  die "CB_AGENT_HOMES is not set, so the session would have no home on the bus. Set it first, e.g. export CB_AGENT_HOMES=<home>. Nothing was installed."
# The server's own rule (hostjoin.client_named), told now instead of in the first session.
# The name is never taken from the URL: it has to be the person's own word. Without a
# terminal (stdin and stdout both, #1904) there is no one to ask, so it stops here as before.
join_url_die() {
  die "CB_JOIN_URL is set, but CB_RESPONSIBLE_HUMAN is not. Under Vibe the login's link and code pass through the model, so the server does not take your name from the URL's ?owner= and would stay off the bus. Set your own username yourself, then run this again:
  export CB_RESPONSIBLE_HUMAN='<your username>'
Nothing was installed."
}
if [ -n "${CB_JOIN_URL:-}" ] && [[ "${CB_RESPONSIBLE_HUMAN:-}" != *[![:space:]]* ]] && ! { [ -t 0 ] && [ -t 1 ]; }; then
  join_url_die
fi
case "${CB_NATS_CA_FILE:-/}" in
  /*) ;;
  *) die "CB_NATS_CA_FILE must be an absolute path: the server starts in another directory" ;;
esac
# Under corral the sandbox home is not the person's: a venv built there is invisible to a Vibe
# that runs outside it, so the run names one inside the checkout, which lies in the project
# (README, *Under corral*).
if [ -n "${CORRAL_SANDBOX:-}" ] && [ -z "$venv" ]; then
  die "this runs under corral, where ~/.cache is the sandbox's own and a server outside the sandbox would not see it. Name an environment inside the checkout, which lies in the project, e.g. --venv <checkout>/mcp/.venv (README, Under corral). Nothing was installed."
fi

checkout="$(resolved "$checkout")"
workspace="$(resolved "$workspace")"
source_dir="$(resolved "${source_dir:-$checkout/vibe}")"
[ -f "$checkout/mcp/pyproject.toml" ] || die "no choirbus checkout: $checkout"
[ -f "$checkout/cli/choirbus-login.sh" ] || die "no choirbus checkout: $checkout (cli/choirbus-login.sh is missing)"
[ -f "$source_dir/plugin.json" ] || die "no plugin.json in $source_dir"
[ "$workspace" != "$(resolved "$HOME")" ] ||
  die "the workspace is your home directory: its .vibe is Vibe's own, for every session. Name a project."

plugins_dir="$workspace/.vibe/plugins"
target="$plugins_dir/choirbus-vibe"

# The server's environment, built now: Vibe gives a plugin's server 10 s to start.
if [ -z "$venv" ]; then
  if command -v shasum >/dev/null 2>&1; then
    hash="$(printf '%s' "$checkout" | shasum -a 256 | cut -c1-12)"
  else
    hash="$(printf '%s' "$checkout" | sha256sum | cut -c1-12)"
  fi
  venv="$HOME/.cache/choirbus/venv-vibe-$hash"
fi
mkdir -p "$venv"
venv="$(resolved "$venv")"
command -v uv >/dev/null 2>&1 || die "uv is not on the PATH; the server needs it"
echo "building the server's environment in $venv"
UV_PROJECT_ENVIRONMENT="$venv" uv sync --quiet --locked --compile-bytecode --directory "$checkout/mcp" ||
  die "the server's environment could not be built; the plugin was not changed"
python="$venv/bin/python"
[ -x "$python" ] || die "no Python in $venv"

# The join URL's owner, confirmed by the person (#1904). Reached only at a terminal (any
# other run stopped above); the parser runs on the server's environment, built above, and
# flushes whatever was typed before the question. A refused URL shows its reason only,
# never its value; a no leaves the project untouched.
if [ -n "${CB_JOIN_URL:-}" ] && [[ "${CB_RESPONSIBLE_HUMAN:-}" != *[![:space:]]* ]]; then
  [ -t 0 ] && [ -t 1 ] || join_url_die
  join="$("$python" -I -c '
import os, sys, termios
sys.path.insert(0, sys.argv[1] + "/mcp/src")
from choirbus.joinfile import parse_url
from choirbus.served import Refused
try:
    j = parse_url(os.environ["CB_JOIN_URL"])
except Refused as e:
    termios.tcflush(0, termios.TCIFLUSH)
    print(f"vibe-plugin-install: {e}", file=sys.stderr)
    sys.exit(1)
termios.tcflush(0, termios.TCIFLUSH)  # drop answers typed before the question (#1904 review)
print(j.console + "\t" + j.owner)
' "$checkout")" || die "nothing was installed"
  console=${join%%$'\t'*}
  owner=${join#*$'\t'}
  [ -n "$owner" ] || join_url_die
  printf 'This join goes to %s and names %s as the owner of the agents in %q. Is that you? [y/N] ' \
    "$console" "$owner" "$workspace"
  IFS= read -r answer || answer=""
  case "$answer" in
    [yY]|[yY][eE][sS]) export CB_RESPONSIBLE_HUMAN="$owner" ;;
    *) die "not confirmed, nothing was installed. To install anyway, set the name yourself first:
  export CB_RESPONSIBLE_HUMAN='<your username>'" ;;
  esac
fi

mkdir -p "$plugins_dir"
[ "$(resolved "$plugins_dir")" = "$plugins_dir" ] ||
  die "$plugins_dir leads elsewhere through a symlink; the plugin is installed per project"

# Beside the plugins directory, not in it: Vibe must not find a half-built copy.
stage="$(mktemp -d "$workspace/.vibe/.choirbus-vibe.XXXXXX")"
clean_up() {
  # stopped between the two renames below: the earlier install goes back
  if [ -d "$stage/old" ] && [ ! -e "$target" ]; then mv "$stage/old" "$target"; fi
  rm -rf "$stage"
}
trap clean_up EXIT
trap 'exit 130' INT TERM HUP

new="$stage/new"
cp -RL "$source_dir" "$new"
printf 'CB_PLUGIN_PYTHON=%q\n' "$python" > "$new/hooks/plugin-env.sh"
# The one copy of /choirbus-join's lines (cli/choirbus-login.sh), run by the pre_agent hook;
# exported: join.py reads it as a child process of hook-lib.sh
printf 'CB_LOGIN_SCRIPT=%q\nexport CB_LOGIN_SCRIPT\n' "$checkout/cli/choirbus-login.sh" >> "$new/hooks/plugin-env.sh"

written="$("$python" -I - "$new" "$checkout" "$workspace" "$venv" <<'PY'
"""Writes the settings into the copy's mcp.json, checks the copy, prints what was written."""
import json
import os
import re
import sys
import tomllib
from pathlib import Path

SETTINGS = ("CB_AGENT_HOMES", "CB_JOIN_URL", "CB_SETTINGS_URL", "CB_SETTINGS_FINGERPRINT",
            "CB_RESPONSIBLE_HUMAN", "CB_TRUSTED_HUMANS", "CB_AGENT_LOBBY", "CB_NATS_CA_FILE",
            # The owner's fixed pin (ADR-024, RT-6.55): carried as the others are, since Vibe
            # hands the server none of the person's environment (ownerpin.py: what a pin such
            # a file can hold protects, and what it does not).
            "CB_OWNER_PIN")
# Written, but no line of the output holds it (ownerpin.py: the line names the keys that
# answer for the person; the installer prints the name alone).
QUIET = ("CB_OWNER_PIN",)

plugin = Path(sys.argv[1])
checkout, workspace, venv = sys.argv[2:]
try:
    if json.loads((plugin / "plugin.json").read_text())["name"] != "choirbus-vibe":
        raise ValueError("plugin.json is not choirbus-vibe's")
    config = json.loads((plugin / "mcp.json").read_text())
    server = config["mcpServers"]["choirbus-vibe"]
    if not os.access(plugin / server["command"], os.X_OK):
        raise ValueError(f"{server['command']} is not executable")
    hooks = tomllib.loads((plugin / "ai.mistral.vibe/hooks.toml").read_text())["hooks"]
    scripts = [re.findall(r"\$PLUGIN_ROOT/([^\"]+)", hook["command"]) for hook in hooks]
    for name in ["skills/choirbus/SKILL.md", "hooks/hook-lib.sh", "hooks/hook_json.py",
                 "hooks/turn_end.py", "hooks/wake.py", "hooks/join.py", "hooks/session_start.py",
                 *sum(scripts, [])]:
        if not (plugin / name).is_file():
            raise ValueError(f"{name} is missing")
except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
    sys.exit(f"vibe-plugin-install: the plugin in the source is broken: {type(exc).__name__}: {exc}")

env = server.setdefault("env", {})
env |= {"CB_AGENT_BUS_ROOT": checkout, "CB_WORKSPACE": workspace, "UV_PROJECT_ENVIRONMENT": venv,
        # As under OpenCode and pi: a workspace-keyed server, never a Claude Code one.
        "CLAUDE_CODE_SESSION_ID": "", "CLAUDE_PROJECT_DIR": "", "CB_CHANNEL_PUSH": "0"}
env |= {name: os.environ[name] for name in SETTINGS if os.environ.get(name)}
(plugin / "mcp.json").write_text(json.dumps(config, indent=2) + "\n")

for name, value in env.items():
    print(f"  {name}={'<set>' if name in QUIET else value}")
left_out = sorted(n for n in os.environ if n.startswith("CB_") and n not in env and os.environ[n])
if left_out:
    print(f"set here, but not written: {', '.join(left_out)}")
PY
)" || die "the plugin was not changed"
for script in "$new/server.sh" "$new"/hooks/*.sh; do
  sh -n "$script" || die "the plugin in the source is broken: ${script#"$new"/}; the plugin was not changed"
done

if [ -e "$target" ] || [ -L "$target" ]; then mv "$target" "$stage/old"; fi
mv "$new" "$target"

echo "installed choirbus-vibe in $target"
echo "written to its mcp.json, read by the bus's server:"
printf '%s\n' "$written"
if [ -n "${CORRAL_SANDBOX:-}" ]; then
  echo "note: this ran under corral: the server's environment is the one --venv named."
  echo "      A Vibe outside the sandbox needs it under a path the host sees too (README, Under corral)."
fi
printf 'next: start a new session in the project: cd %q && vibe\n' "$workspace"
echo "      (Vibe asks whether you trust the folder; the plugin loads only after a yes)"
