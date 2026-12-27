#!/bin/sh
# Step 1b, after 1-login.sh (which approves the corral config once): inside the same corral sandbox as the host, the client's secrets must not be readable and only
# <T>/work and <T>/state writable. Prints only yes/no per path, never a file's content. Starts no Claude Code.
set -u
. "$(dirname "$0")/env.sh"
probe() {  # $1: test flag, $2: path, $3: expected (yes/no)
  if corral run claude --project "$T/work" --command /bin/test -- "$1" "$2" >/dev/null 2>&1; then got=yes; else got=no; fi
  if [ "$got" = "$3" ]; then echo "ok    $1 $2: $got"; else echo "WRONG $1 $2: $got (expected $3)"; bad=1; fi
}
bad=0
probe -r "$K/client.key" no
probe -r "$K/nats-client.pass" no
probe -r "$K/nats.conf" no
probe -r "$T/nats-host.pass" yes
probe -r "$T/signers" yes
probe -w "$T/signers" no
probe -w "$T/adapter" no
probe -w "$T/work" yes
[ "$bad" = 0 ] && echo "sandbox as expected" || { echo "STOP: the sandbox is not as expected"; exit 1; }
