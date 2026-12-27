#!/bin/sh
# Step 1: Claude Code in the empty configuration, inside corral: type /login, then /exit.
set -eu
. "$(dirname "$0")/env.sh"
exec corral run claude --project "$T/work"
