#!/bin/sh
# Step 5: after the end nothing of the test may run any more.
if pgrep -fl 'claude-agent-acp|acpx|nats-server|stream-json'; then echo "still running (above)"; exit 1; fi
echo "nothing left running"
