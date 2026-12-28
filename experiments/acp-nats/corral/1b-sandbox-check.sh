#!/bin/sh
# Step 1b, after 1-login.sh (which approves the corral config once): inside the same corral sandbox as the host,
# the client's secrets must not be readable and only <T>/work and <T>/state writable. A read is a real read of one
# byte (thrown away), a write a real create and delete of a probe file; it prints only yes/no per path, never a
# file's content. Starts no Claude Code.
set -u
. "$(dirname "$0")/env.sh"
# corral reads .corral.yml from the directory it starts in, not from --project: start it in <T>/work
cd "$T/work" || exit 1
inside() {  # runs one sh command inside the sandbox; its exit code. --yes skips only the confirmation corral asks
  # when a launch raises warnings (the tui one at least): with the output hidden it would wait for a key, and a key
  # aborts the launch, so every probe would read "no". It approves no repository config (that was step 1).
  corral run claude --yes --project "$T/work" --command /bin/sh -- -c "$1" </dev/null >/dev/null 2>&1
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
# a launch that fails makes every probe "no": first a command that must succeed
# (its own output goes to T/state/1b-start.log, shown on failure: corral's messages, no file contents)
if ! corral run claude --yes --project "$T/work" --command /bin/sh -- -c 'echo inside-ok' </dev/null >"$T/state/1b-start.log" 2>&1 \
   || ! grep -q '^inside-ok$' "$T/state/1b-start.log"; then
  echo "STOP: the sandbox did not start; corral said:"; tail -n 20 "$T/state/1b-start.log"; exit 1
fi
echo "ok    the sandbox starts"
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
# no CB_* name at all, so a name from the person's corral config counts too, however spelled
if inside '! env | grep -q "^CB_"'; then echo "ok    env: no CB_* name"; else echo "WRONG env: a CB_* name is set"; bad=1; fi
probe read "$HOME/.config/choirbus" no
[ "$bad" = 0 ] && echo "sandbox as expected" || { echo "STOP: the sandbox is not as expected"; exit 1; }
