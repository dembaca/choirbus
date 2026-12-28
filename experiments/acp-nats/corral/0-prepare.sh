#!/bin/sh
# Step 0: install the adapter, make the client's key, the NATS passwords and the server's
# configuration, write the corral config, sync corral's hooks into the empty Claude configuration,
# and show corral's view. Starts no Claude Code. What exists already is kept.
set -eu
. "$(dirname "$0")/env.sh"
# what the steps need on this machine, before anything is made
for cmd in uv npm node claude corral nats-server; do
  command -v "$cmd" >/dev/null || { echo "0-prepare.sh: $cmd is not installed (nats-server: brew install nats-server)" >&2; exit 2; }
done
mkdir -p "$T/work" "$T/claude-config" "$T/adapter" "$T/state" "$T/xdg" "$K"
# corral's global config for these runs (env.sh): none at all, so the person's own does not apply
[ ! -e "$T/xdg/corral/config.yml" ] || { echo "0-prepare.sh: $T/xdg/corral/config.yml must not exist: remove it" >&2; exit 2; }
chmod 700 "$K"
chmod 700 "$T/state"  # the host opens its used nonces (HostFile) only in a directory of its own, 0700
uv sync --directory "$R/mcp"
(cd "$T/adapter" && npm install --omit=optional --ignore-scripts --save-exact @agentclientprotocol/claude-agent-acp@0.120.1)
[ -f "$K/client.key" ] || uv run --directory "$R/mcp" python -m acpx.client keygen --key "$K/client.key" --pin "$T/signers"
# The NATS users (src/acpx/natsconf.py): the client's password and the server's configuration stay
# in $K, which no grant reaches; the host's is read-only in the sandbox.
for pass in "$K/nats-client.pass" "$T/nats-host.pass"; do
  [ -f "$pass" ] || (umask 077 && openssl rand -hex 24 > "$pass")
  chmod 600 "$pass"
done
[ -f "$K/nats.conf" ] || uv run --directory "$R/mcp" python -m acpx.natsconf --port "$NATS_PORT" \
  --machine "$MACHINE" --client-password-file "$K/nats-client.pass" --host-password-file "$T/nats-host.pass" \
  --out "$K/nats.conf"
sed "s|<T>|$T|g; s|<REPO>|$R|g" "$R/experiments/acp-nats/corral/corral.yml.example" > "$T/work/.corral.yml"
corral sync
# the permission mode Claude Code starts in: default (it asks), never auto, beside corral's hooks; the host
# checks the mode of each session anyway (methods.REQUIRED_MODE), since the agent can write this file
python3 - "$CLAUDE_CONFIG_DIR/settings.json" <<'PY'
import json, sys
path = sys.argv[1]
with open(path) as f:
    settings = json.load(f)
settings.setdefault("permissions", {}).update({"defaultMode": "default", "disableAutoMode": "disable"})
with open(path, "w") as f:
    json.dump(settings, f, indent=2)
    f.write("\n")
PY
cd "$T/work" && corral validate
corral run claude --project "$T/work" --command "$R/experiments/acp-nats/corral/run-host.sh" --dry-run
