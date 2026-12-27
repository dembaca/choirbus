#!/bin/sh
# Step 2: a private nats-server on 127.0.0.1 only; Ctrl-C ends it.
set -eu
exec nats-server -a 127.0.0.1 -p 14222
