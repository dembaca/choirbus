#!/bin/sh
# post_agent probe: the bus's status line for Vibe, rendered from the
# session's MCP server status file (statusfile.py) — the same data Claude
# Code's status line shows (cli/choirbus-statusline.sh): name, crown, the
# connection dot with its why, the home, unread inbox, open asks, a newer
# release.
#
# Vibe's footer is fixed (no custom statusLine command), so the line appears
# as this hook's system_message at the turn's end, and only when something
# is worth a look: off the bus or connecting (with why), unread inbox, an
# open ask, the crown, or a newer release. Online and quiet stays silent —
# a line every turn would be noise, not a status line.
#
# The status file is keyed like the endpoint file (RT-6.10 step 3): sha1 of
# the workspace directory the server serves (CB_WORKSPACE), under the state
# directory of the server's HOME. The installed copy carries both in
# hooks/probe-env.sh (vibe-probe-install.sh writes it); without it the
# session's own HOME is the fallback. Local files only, never a token.
set -eu
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"

state="${CB_PROBE_STATE_DIR:-$HOME/.local/state/choirbus}"
dir="$(json_field "$payload" cwd)"
[ -n "$dir" ] || exit 0
if command -v shasum >/dev/null 2>&1; then
  key="$(printf '%s' "$dir" | shasum | cut -c1-16)"
else
  key="$(printf '%s' "$dir" | sha1sum | cut -c1-16)"
fi
f="$state/status-$key.json"
[ -f "$f" ] || exit 0
st="$(cat "$f" 2>/dev/null || true)"
[ -n "$st" ] || exit 0

# A file older than 90 s (or from a clock 90 s ahead) says nothing: never a
# false green.
now="$(date +%s)"
at="$(printf '%s' "$st" | sed -n 's/.*"written_at"[[:space:]]*:[[:space:]]*\([0-9]*\).*/\1/p')"
case "$at" in ''|*[!0-9]*) exit 0 ;; esac
[ "$((now - at))" -le 90 ] && [ "$((at - now))" -le 90 ] || exit 0

conn="$(json_field "$st" conn)"
name="$(json_field "$st" name)"
home="$(json_field "$st" home)"
why="$(json_field "$st" why)"
rel="$(printf '%s' "$st" | sed -n 's/.*"release"[[:space:]]*:[[:space:]]*"\([0-9.]*\)".*/\1/p')"
unread="$(printf '%s' "$st" | sed -n 's/.*"unread"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p')"
asks="$(printf '%s' "$st" | sed -n 's/.*"asks"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p')"
crown="$(printf '%s' "$st" | sed -n 's/.*"crown"[[:space:]]*:[[:space:]]*true.*/1/p')"
crown="${crown:-0}"

show=""
add() { if [ -n "$show" ]; then show="$show $1"; else show="$1"; fi; }
case "$conn" in
  off)
    [ -n "$why" ] && add "○ $why" || add "○ off"
    case "$why" in login|settings|fingerprint|setup|left) add "→ /choirbus-join" ;; esac
    ;;
  connecting) add "◐ ${why:-connecting}" ;;
esac
[ "${unread:-0}" -gt 0 ] 2>/dev/null && add "✉$unread"
[ "${asks:-0}" -gt 0 ] 2>/dev/null && add "🙋$asks"
[ -n "$rel" ] && add "⬆$rel"

# Online, on the bus, nothing waiting and no crown: silent.
[ -n "$show" ] || [ "$crown" = 1 ] || exit 0

if [ "$crown" = 1 ]; then line="👑 $name"; else line="$name"; fi
case "$conn" in
  online) [ -n "$home" ] && line="$line $home" ;;
esac
[ -n "$show" ] && line="$line $show"
log_payload statusline "$(printf '{"line":"%s"}' "$line")"
printf '{"system_message":"%s"}\n' "$line"
