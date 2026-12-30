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
# The status file is keyed like the endpoint file (RT-6.10 step 3):
# status-vibe-<folder key>-<pid>.json, on the Vibe process this hook runs under
# (CB_VIBE_PID, #532) and the folder it serves — never on the folder alone,
# which two sessions of one project share and which would show one session's
# bus in the other's turn, nor on the number alone, which comes round again
# after a reboot. Without a pid or a folder there is nothing to show. The file
# lies under the state directory of the server's HOME, which is the session's
# own; CB_PROBE_STATE_DIR names another one. Local files only, never a token.
set -eu
# The marks the line shows, from the UTF-8 bytes of each character and never as a literal in the
# code: below the adapter symbols.py is the one place that knows them, and a shell script's code
# lines hold none (RT-6.2 step 6). A comment is text, so the code point names the character.
CIRCLE="$(printf '\342\227\213')"             # U+25CB, the off dot
HALF="$(printf '\342\227\220')"               # U+25D0, connecting
MAIL="$(printf '\342\234\211')"               # U+2709, unread
HAND="$(printf '\360\237\231\213')"          # U+1F64B, an open ask
NEWER="$(printf '\342\254\206')"              # U+2B06, a newer release
CROWN_MARK="$(printf '\360\237\221\221')"    # U+1F451, the crown
. "${PLUGIN_ROOT}/hooks/hook-lib.sh"
payload="$(cat)"
# A sub-agent or a fork runs in its parent's process: it gets no line of its own (#532).
parent="$(json_field "$payload" parent_session_id)"
[ -z "$parent" ] || exit 0

state="${CB_PROBE_STATE_DIR:-$HOME/.local/state/choirbus}"
pid="${CB_VIBE_PID:-}"
case "$pid" in ''|*[!0-9]*) exit 0 ;; esac
[ "$pid" -gt 1 ] || exit 0  # 0 and 1 belong to no Vibe process
# The folder too, as the server keys it (#532): the installer's CB_WORKSPACE, else the session's.
# Read as JSON, never as text: json.dumps wrote mcp.json, so a folder that is not ASCII stands
# there escaped, and a text pattern would cut the key from the escape (#532 review).
dir="$(hook_json env CB_WORKSPACE)"
[ -n "$dir" ] || dir="$(json_field "$payload" cwd)"
[ -n "$dir" ] || exit 0
key="$(printf '%s' "$dir" | { shasum 2>/dev/null || sha1sum; } | cut -c1-16)"
f="$state/status-vibe-$key-$pid.json"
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
    [ -n "$why" ] && add "$CIRCLE $why" || add "$CIRCLE off"
    case "$why" in login|settings|fingerprint|setup|left) add "→ /choirbus-join" ;; esac
    ;;
  connecting) add "$HALF ${why:-connecting}" ;;
esac
[ "${unread:-0}" -gt 0 ] 2>/dev/null && add "$MAIL$unread"
[ "${asks:-0}" -gt 0 ] 2>/dev/null && add "$HAND$asks"
[ -n "$rel" ] && add "$NEWER$rel"

# Online, on the bus, nothing waiting and no crown: silent.
[ -n "$show" ] || [ "$crown" = 1 ] || exit 0

if [ "$crown" = 1 ]; then line="$CROWN_MARK $name"; else line="$name"; fi
case "$conn" in
  online) [ -n "$home" ] && line="$line $home" ;;
esac
[ -n "$show" ] && line="$line $show"
json_say system_message "$line"
log_payload statusline "$(json_say line "$line")"
