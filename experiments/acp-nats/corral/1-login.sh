#!/bin/sh
# Step 1: Claude Code in the empty configuration, inside corral: type /login, then /exit.
set -eu
. "$(dirname "$0")/env.sh"
# corral reads .corral.yml from the directory it starts in, not from --project: start it in <T>/work
cd "$T/work"
exec corral run claude --project "$T/work"
