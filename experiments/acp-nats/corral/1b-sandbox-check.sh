#!/bin/sh
# Step 1b, after 1-login.sh (which approves the corral config once): inside the same corral sandbox as the host,
# the client's secrets must not be readable and only <T>/work and <T>/state writable. A read is a real read of one
# byte (thrown away), a write a real create and delete of a probe file; it prints only yes/no per path, never a
# file's content. Starts no Claude Code.
set -u
. "$(dirname "$0")/env.sh"
inside() {  # runs one sh command inside the sandbox; its exit code
  corral run claude --project "$T/work" --command /bin/sh -- -c "$1" >/dev/null 2>&1
}
probe() {  # $1: read|write, $2: path, $3: expected (yes/no)
  case "$1" in
    read) cmd="if [ -d '$2' ]; then ls '$2' >/dev/null; else head -c1 '$2' >/dev/null; fi" ;;
    write) if [ -d "$2" ]; then cmd="f='$2/.acpx-probe' && : > \"\$f\" && rm -f \"\$f\""; else cmd="test -e '$2' && : >> '$2'"; fi ;;
  esac
  if inside "$cmd"; then got=yes; else got=no; fi
  if [ "$got" = "$3" ]; then echo "ok    $1 $2: $got"; else echo "WRONG $1 $2: $got (expected $3)"; bad=1; fi
}
bad=0
probe read "$K/client.key" no
probe read "$K/nats-client.pass" no
probe read "$K/nats.conf" no
probe read "$T/nats-host.pass" yes
probe read "$T/signers" yes
probe write "$T/signers" no
probe write "$T/nats-host.pass" no
probe write "$T/adapter" no
probe write "$T/work" yes
probe write "$T/state" yes
# nothing of the person's own corral config (env.sh: XDG_CONFIG_HOME): no Docker, no choirbus join URL
# both sockets directly, with the host's home in the path: `docker info` in the sandbox's private home would ask only
# /var/run/docker.sock, and Docker Desktop also listens on ~/.docker/run/docker.sock
for sock in /var/run/docker.sock "$HOME/.docker/run/docker.sock"; do
  if inside "curl -s --max-time 3 --unix-socket '$sock' http://d/_ping"; then echo "WRONG docker: $sock answers (expected not)"; bad=1; else echo "ok    docker: $sock does not answer"; fi
done
if inside 'test -z "${CB_JOIN_URL:-}${CB_GAGENT_HOMES:-}"'; then echo "ok    env: no CB_JOIN_URL, CB_GAGENT_HOMES"; else echo "WRONG env: CB_JOIN_URL or CB_GAGENT_HOMES set"; bad=1; fi
probe read "$HOME/.config/choirbus" no
[ "$bad" = 0 ] && echo "sandbox as expected" || { echo "STOP: the sandbox is not as expected"; exit 1; }
