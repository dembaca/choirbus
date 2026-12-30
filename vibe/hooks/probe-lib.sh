#!/bin/sh
# Common code of the choirbus-vibe hooks, sourced by each of them.
#
# A hook reads its payload (one JSON object) from stdin. Vibe runs a plugin
# hook in the session's pinned copy of the plugin, with PLUGIN_ROOT and
# PLUGIN_DATA in its environment; PLUGIN_DATA is stable per install, so the
# probe log accumulates there. No hook holds a token; only turn_end.py asks the
# session's bus server, over its hook API.

# The log is the person's own: 0600, its folder 0700.
umask 077

# The installer names the Python of the server's environment here
# (scripts/vibe-probe-install.sh); without it, python3 of the PATH. It names the checkout's
# cli/choirbus-login.sh too (CB_LOGIN_SCRIPT, the one copy of /choirbus-join's lines).
if [ -f "${PLUGIN_ROOT}/hooks/probe-env.sh" ]; then
  . "${PLUGIN_ROOT}/hooks/probe-env.sh"
fi

# One Vibe app server is one session (#532): it starts the plugin's MCP server and runs each
# hook as its own child, and it outlives /clear and /resume. A hook is such a child, so $PPID
# is that process; the pid is exported because the Python hooks cannot read a parent's
# environment, and it is what keeps two sessions in one folder off each other's files.
# Never a number that is already there: the server never sees Vibe's own environment, a hook
# does, so a preset one would let a hook read another session's file.
CB_VIBE_PID="$PPID"
export CB_VIBE_PID

probe_python() {
  # $1: a script of this folder, then its arguments
  py="${CB_PROBE_PYTHON:-python3}"
  command -v "$py" >/dev/null 2>&1 || py=python3
  script="${PLUGIN_ROOT}/hooks/$1"
  shift
  "$py" -IS "$script" "$@"
}

probe_json() {
  probe_python probe_json.py "$@"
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
