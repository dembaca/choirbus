#!/bin/sh
# Step 3: the host inside corral, as the NATS user host; it starts the adapter, which starts Claude
# Code. Only the template claude (no --fake-root). Ctrl-C ends it.
set -eu
. "$(dirname "$0")/env.sh"
# corral reads .corral.yml from the directory it starts in, not from --project: start it in <T>/work
cd "$T/work"
# --claude-env: names (not values) of what corral sets inside the sandbox and Claude Code needs: its temp
# directory (else it tries /tmp/claude-<uid>, which the sandbox cannot use) and corral's hook socket
# --yes: skips only corral's confirmation of launch warnings (the tui one concerns an interactive Claude Code, which
# this is not); a config to approve would still stop the launch
exec corral run claude --yes --project "$T/work" --command "$R/experiments/acp-nats/corral/run-host.sh" -- \
  --nats "$NATS" --nats-user host --nats-password-file "$T/nats-host.pass" \
  --machine "$MACHINE" --state-dir "$T/state" --signer-file "$T/signers" \
  --claude-cmd "$(command -v node)" --claude-arg "$ADAPTER" --claude-root "$T/work" \
  --claude-exe "$(readlink -f "$(command -v claude)")" --claude-config-dir "$T/claude-config" \
  --claude-env CLAUDE_CODE_TMPDIR --claude-env CORRAL_SANDBOX --claude-env CORRAL_SIDECAR_SOCKET \
  --claude-env CORRAL_AUDIT_PATH
