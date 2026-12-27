#!/bin/sh
# Step 3: the host inside corral; it starts the adapter, which starts Claude Code. Ctrl-C ends it.
set -eu
. "$(dirname "$0")/env.sh"
exec corral run claude --project "$T/work" --command "$R/experiments/acp-nats/corral/run-host.sh" -- \
  --nats "$NATS" --machine "$MACHINE" --state-dir "$T/state" --signer-file "$T/signers" --fake-root "$T/work" \
  --claude-cmd "$(command -v node)" --claude-arg "$ADAPTER" --claude-root "$T/work" \
  --claude-exe "$(readlink -f "$(command -v claude)")" --claude-config-dir "$T/claude-config"
