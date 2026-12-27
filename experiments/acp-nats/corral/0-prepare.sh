#!/bin/sh
# Step 0: install the adapter, make the client's key, write the corral config, sync corral's hooks
# into the empty Claude configuration, and show corral's view. Starts no Claude Code.
set -eu
. "$(dirname "$0")/env.sh"
mkdir -p "$T/work" "$T/claude-config" "$T/adapter" "$T/state" "$K"
chmod 700 "$K"
uv sync --directory "$R/mcp"
(cd "$T/adapter" && npm install --omit=optional --ignore-scripts --save-exact @agentclientprotocol/claude-agent-acp@0.120.1)
[ -f "$K/client.key" ] || uv run --directory "$R/mcp" python -m acpx.client keygen --key "$K/client.key" --pin "$T/signers"
sed "s|<T>|$T|g; s|<REPO>|$R|g" "$R/experiments/acp-nats/corral/corral.yml.example" > "$T/work/.corral.yml"
corral sync
cd "$T/work" && corral validate
corral run claude --project "$T/work" --command "$R/experiments/acp-nats/corral/run-host.sh" --dry-run
