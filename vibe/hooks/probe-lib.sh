#!/bin/sh
# Common code of the choirbus-vibe probe hooks, sourced by each of them.
#
# A hook reads its payload (one JSON object) from stdin. Vibe runs a plugin
# hook in the session's pinned copy of the plugin, with PLUGIN_ROOT and
# PLUGIN_DATA in its environment; PLUGIN_DATA is stable per install, so the
# probe log accumulates there. Nothing here calls the bus or holds a token.

# The log is the person's own: 0600, its folder 0700.
umask 077

# The installer names the Python of the server's environment here
# (scripts/vibe-probe-install.sh); without it, python3 of the PATH.
if [ -f "${PLUGIN_ROOT}/hooks/probe-env.sh" ]; then
  . "${PLUGIN_ROOT}/hooks/probe-env.sh"
fi

probe_json() {
  py="${CB_PROBE_PYTHON:-python3}"
  command -v "$py" >/dev/null 2>&1 || py=python3
  "$py" -IS "${PLUGIN_ROOT}/hooks/probe_json.py" "$@"
}

log_payload() {
  # $1: event name, $2: the payload JSON. Only the fields probe_json.py lists
  # are kept; a log that cannot be written never fails the hook.
  printf '%s' "$2" | probe_json log "$1" 2>/dev/null || :
}

json_field() {
  # $1: the payload JSON, $2: the name of one of its own string fields
  printf '%s' "$1" | probe_json field "$2"
}

json_say() {
  # name value …: the hook's answer, one JSON object
  probe_json say "$@"
}
