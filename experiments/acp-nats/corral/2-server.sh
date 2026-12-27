#!/bin/sh
# Step 2: the private nats-server, 127.0.0.1 only, with the users client and host (0-prepare.sh
# wrote its configuration); Ctrl-C ends it.
set -eu
. "$(dirname "$0")/env.sh"
exec nats-server -c "$K/nats.conf"
