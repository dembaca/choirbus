#!/bin/sh
# Step 4: the client, outside corral, with the key only it reads. Ctrl-C once cancels a turn, twice stops.
set -eu
. "$(dirname "$0")/env.sh"
exec uv run --directory "$R/mcp" python -m acpx.client run --nats "$NATS" --machine "$MACHINE" \
  --key "$K/client.key" --template claude --cwd "$T/work"
