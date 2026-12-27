#!/bin/sh
# Step 5: after the end nothing of the test may run any more ($K: the nats-server, started with $K/nats.conf).
. "$(dirname "$0")/env.sh"
if pgrep -fl "acpx|14222|$T|$K|stream-json"; then echo "still running (above)"; exit 1; fi
echo "nothing left running"
