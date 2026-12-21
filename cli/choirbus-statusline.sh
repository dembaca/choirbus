#!/usr/bin/env bash
# The bus of this session, for Claude Code's status line (RT-6.10 step 3).
#
#   choirbus-statusline.sh < status-json    # "👑 xkop ● ~home 👥4 ✉2 🙋1 ↓3m ⬆0.131.0",
#                                           # "xkop ○ login → /choirbus:join", "xkop ?",
#                                           # "xkop ◐ 🔑 login waiting" (an approval waits, #1260)
#   choirbus-statusline.sh --usage-only < status-json    # prints nothing
#
# The bus part comes from one file only, status-sid-<key>.json, which the session's MCP server
# writes when a fact changes and at least every 30 s (statusfile.py): crown, name, ● on the bus,
# ◐ connecting, ○ off with why (and → /choirbus:join where joining fixes it), the home, the other
# agents, what waits in the inbox, own open asks, the age of the home's last post and a newer
# release; zeros are left out; "○ stopped" once the server ended. A file older than 90 s (or as
# far ahead), missing or unreadable shows the name and
# "?" instead of the dot: never a false green. The name below is the fallback without a file.
#
# Claude Code runs one statusLine command and pipes the session JSON into it,
# so a plugin cannot add a segment of its own: call this from your status line
# script, or set it as the command. It finds the bot like the hooks do —
# CB_MM_BOT_USERNAME in a host-managed session, else the session file keyed on
# session_id — and reads only the name and id from it, never the token. A
# session without a Mattermost bot shows its NATS name from the endpoint file
# (RT-6.18 step 13). 👑 while this agent holds the coordinator crown. Prints
# nothing off the bus.
# Local files only, no API call: the status line runs every second. Except in a
# keyless corral session (RT-6.18): the crown lease is on the host, so it asks
# the session's MCP server (/v1/me, 1 s at most, loopback) and, without an
# answer, shows no crown. Never a token.
#
# Its second duty (ADR-008): the same JSON carries the context and limit
# numbers, which no hook gets. It reports them to the session's MCP server
# (POST /v1/usage), only the numbers that are there, and the turn's model (#688), when one moved by a point or the model changed
# or every 60 s, detached with 1 s at most, output discarded: the status line
# never waits for it and never fails by it. --usage-only is for a status line
# script of your own that passes the JSON on and prints the name itself.
set -uo pipefail

usage_only=0
[[ "${1:-}" == "--usage-only" ]] && usage_only=1
input=""
[[ -t 0 ]] || input="$(cat 2>/dev/null || true)"
# The names (#169), quietly: a warning goes to env-names.log in the state
# directory; names that differ or an old one alone show no status line.
# shellcheck source=choirbus-lib.sh
CB_ENV_QUIET=1 CB_ENV_DEFER=1 source "$(cd "$(dirname "$0")" && pwd)/choirbus-lib.sh"
[[ -z "$CB_ENV_ERR" ]] || exit 0
# Its own files go to the folder this release writes; the session's file is looked up in
# every state folder (cb_state_pick, #356).
STATE="$(cb_state_dir)" || STATE=""  # refused (cb_state_ok): nothing is written
name="${CB_MM_BOT_USERNAME:-}"
sid="$(jq -r '.session_id // empty' <<<"$input" 2>/dev/null || true)"
sid="${sid:-${CLAUDE_CODE_SESSION_ID:-}}"
if [[ -z "$name" && -n "$sid" ]]; then
  key="$(printf '%s' "$sid" | { sha1sum 2>/dev/null || shasum; } | cut -c1-16)"
  if f="$(cb_state_pick "mcp-sid-${key}.env")"; then
    name="$(cb_kv "$f" CB_MM_BOT_USERNAME MM_BOT_USERNAME)"
  fi
fi
# A session without a Mattermost bot (every channel over NATS, RT-6.18 step 13)
# has no bot name: the bus shows and addresses it by its NATS name, which its
# running MCP server writes into the session's endpoint file (CB_STATE_KEY).
# Local, no API call; a server that is gone names nothing.
nats_key=""
if [[ -z "$name" && -n "$sid" ]]; then
  key="$(CLAUDE_CODE_SESSION_ID="$sid" cb_state_key 2>/dev/null)" || key=""
  if [[ "$key" =~ ^[a-z2-7]{25}$ ]]; then
    name="$key"
    nats_key="$key"
    # The readable name of the own record (#413): shown beside the hash, which
    # stays addressable; without one the hash is the whole name, as before.
    alias="$(CLAUDE_CODE_SESSION_ID="$sid" cb_agent_alias 2>/dev/null)" || alias=""
    [[ "$alias" =~ ^[a-z][a-z0-9._-]{1,31}$ ]] && name="$alias ($key)"
  fi
fi
# Without a name the tap has nothing to report under; the status line may still have the
# server's status file (below), which can name a session that is not on the bus yet.
[[ -n "$name" || "$usage_only" -eq 0 ]] || exit 0

# The tap (ADR-008 step 1, RT-6.10 step 3): report the numbers of the status
# JSON, when due. The last sent values and time are in one small file per bot.
usage_tap() {
  command -v jq >/dev/null 2>&1 || return 0
  [[ -n "$name" ]] || return 0  # no name, no throttle file: nothing is sent
  [[ -n "$STATE" ]] || return 0  # no state folder of this user's own (cb_state_dir refused it)
  local sf="${STATE}/usage-sent-${name//[^A-Za-z0-9._-]/_}.json" old="" body st
  [[ -f "$sf" ]] && old="$(head -c 512 "$sf" 2>/dev/null)"
  { read -r body; read -r st; } < <(jq -c --arg old "$old" --argjson now "$(date +%s)" '
    def n: if type == "number" then . else null end;
    def clean: with_entries(select(.value != null));
    ({ctx: (.context_window.used_percentage? | n), ctx_size: (.context_window.context_window_size? | n),
      cost_usd: (.cost.total_cost_usd? | n | if . != null and . < 0 then null else . end),
      five_hour: ({used: (.rate_limits.five_hour.used_percentage? | n),
                   resets_at: (.rate_limits.five_hour.resets_at? | n)} | clean),
      seven_day: ({used: (.rate_limits.seven_day.used_percentage? | n),
                   resets_at: (.rate_limits.seven_day.resets_at? | n)} | clean),
      # #688: the model of this turn, so the card follows a switch (the server posts one line)
      model: ((.model.display_name? // .model.id?) | if type == "string" and length <= 80 then . else null end)}
     | with_entries(select(.value != null and .value != {}))) as $b
    | {ctx: $b.ctx, five: $b.five_hour.used, seven: $b.seven_day.used, cost: $b.cost_usd, model: $b.model} as $cur
    | ($old | fromjson? // {}) as $o
    | def moved(k; step): (($cur[k] == null) != ($o[k] == null))
        or ($cur[k] != null and $o[k] != null and (($cur[k] - $o[k]) | fabs) >= step);
      if ($b | length) == 0 then empty
      elif moved("ctx"; 1) or moved("five"; 1) or moved("seven"; 1) or moved("cost"; 0.0999)
           or ($cur.model != $o.model)
           or (($o.at // 0) + 60 <= $now)
      then ($b, ($cur + {at: $now})) else empty end' <<<"$input" 2>/dev/null)
  [[ -n "${body:-}" && -n "${st:-}" ]] || return 0
  # No state file, no throttle: then nothing is sent, not one call a second.
  [[ -n "$STATE" ]] && cb_state_mkdir "$STATE" && printf '%s\n' "$st" >"$sf.$$" 2>/dev/null && mv -f "$sf.$$" "$sf" 2>/dev/null || return 0
  (
    [[ -n "$sid" ]] && export CLAUDE_CODE_SESSION_ID="${CLAUDE_CODE_SESSION_ID:-$sid}"
    # shellcheck source=choirbus-lib.sh
    source "$(cd "$(dirname "$0")" && pwd)/choirbus-lib.sh"
    CB_BUS_MAX_TIME=1 cb_bus POST /v1/usage "$body"
  ) >/dev/null 2>&1 </dev/null &
  disown 2>/dev/null || true
}

if [[ "$usage_only" -eq 1 ]]; then
  usage_tap
  exit 0
fi
# shellcheck source=choirbus-symbols.sh
source "$(cd "$(dirname "$0")" && pwd)/choirbus-symbols.sh"
crown=""
if [[ -n "$nats_key" && -z "${CB_BUS_MCP_ENDPOINT:-}" ]]; then
  # The NATS name keys the crown's state file; only the one read above from the endpoint file.
  coord="$(cb_bot_state_file coord "$nats_key" 2>/dev/null)" || coord=/dev/null
  until_="$(sed -n 's/^CROWN_UNTIL=//p' "$coord" 2>/dev/null | head -1)"
  [[ "$until_" =~ ^[0-9]+$ ]] && (( until_ > $(date +%s) )) && crown="$CB_CROWN "
fi

# The server's status file (RT-6.10 step 3, statusfile.py): beside the endpoint file and keyed
# like it, found as the hooks find that one (cb_bus_file: the environment's session id, then the
# input's, then the workspace's file with its tie, ADR-038 point 8), so after /clear or a resume,
# whose new id the input names, the server's file is still found; endpoint-<key>.env gives
# status-<key>.json. Without an endpoint file (the server ended and removed it) the input's id
# names status-sid-<key>.json, where a stopped server's last word lies.
status_path() {
  local f
  if f="$(CB_HOOK_SESSION_ID="$sid" cb_bus_file 2>/dev/null)" && [[ "${f##*/}" == endpoint-*.env ]]; then
    f="${f%/*}/status-${f##*/endpoint-}"
    f="${f%.env}.json"
    [[ -f "$f" ]] && { printf '%s' "$f"; return 0; }
  fi
  [[ -n "$sid" ]] || return 1
  cb_state_pick "status-sid-$(cb_key16 "$sid").json"
}

# One jq read, every field checked for its form (no control character reaches the
# terminal); fields joined by the unit separator, so an empty one stays a field.
status_read() {
  command -v jq >/dev/null 2>&1 || return 1
  local f
  f="$(status_path)" || return 1
  head -c 4096 "$f" 2>/dev/null | jq -r '
    def count: if type == "number" and . >= 0 then floor else 0 end;
    def form(re): if type == "string" and test(re) then . else "" end;
    if type != "object" or .v != 1 then empty else
      [(.written_at | count), (.name | form("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")),
       (.conn | form("^(online|connecting|off)$")), (.why | form("^[a-z][a-z-]{0,23}$")),
       (.home | form("^~[A-Za-z0-9._-]{1,64}$")), (if .crown == true then 1 else 0 end),
       (.agents | count), (.unread | count), (.asks | count), (.last_home_at | count),
       (.release | form("^[0-9]+\\.[0-9]+\\.[0-9]+$"))] | map(tostring) | join("\u001f")
    end' 2>/dev/null
}

# An age as 45s, 3m, 2h or 1d.
age() {
  local s=$(( $1 > 0 ? $1 : 0 ))
  if (( s < 60 )); then printf '%ss' "$s"
  elif (( s < 3600 )); then printf '%sm' $(( s / 60 ))
  elif (( s < 86400 )); then printf '%sh' $(( s / 3600 ))
  else printf '%sd' $(( s / 86400 )); fi
}

# What follows the dot: off, why and what fixes it; else the home and its counts, zeros left out.
status_rest() {
  if [[ "$s_conn" == off ]]; then
    [[ -n "$s_why" ]] && parts+=("$s_why")
    case "$s_why" in login|settings|fingerprint|setup|left) parts+=("$CB_ARROW /choirbus:join") ;; esac
    return 0
  fi
  # A login approval that waits for the person (this session's or another's on the store, #1260)
  if [[ "$s_conn" == connecting && "$s_why" == login ]]; then
    parts+=("$CB_KEY login waiting")
  elif [[ "$s_conn" == connecting && -n "$s_why" ]]; then
    parts+=("$s_why")
  fi
  [[ -n "$s_home" ]] && parts+=("$s_home")
  (( s_agents > 0 )) && parts+=("$CB_AGENTS$s_agents")
  (( s_unread > 0 )) && parts+=("$CB_MAIL$s_unread")
  (( s_asks > 0 )) && parts+=("$CB_ASK_HAND$s_asks")
  (( s_last > 0 )) && parts+=("$CB_LAST_POST$(age $(( now - s_last )))")
  return 0
}

st="$(status_read)" || st=""
now="$(date +%s)"
s_at=0 s_name="" s_conn="" s_why="" s_home="" s_crown=0 s_agents=0 s_unread=0 s_asks=0 s_last=0 s_rel=""
[[ -n "$st" ]] && IFS=$'\037' read -r s_at s_name s_conn s_why s_home s_crown s_agents s_unread s_asks s_last s_rel <<<"$st"
show="${s_name:-$name}"
if [[ -z "$st" || -z "$s_conn" ]] || (( now - s_at > 90 || s_at - now > 90 )); then
  # No file, one that does not parse, one its server stopped renewing (90 s) or one written by a
  # clock 90 s ahead: the name and
  # "?", never a false green. Without a file the crown of the old state file still shows.
  [[ -n "$show" ]] || exit 0
  [[ -z "$st" ]] || crown=""
  printf '%s%s ?' "$crown" "$show"
  usage_tap
  exit 0
fi
parts=()
[[ "$s_crown" == 1 ]] && parts+=("$CB_CROWN")
[[ -n "$show" ]] && parts+=("$show")
case "$s_conn" in
  online) parts+=("$CB_DOT_ON") ;;
  connecting) parts+=("$CB_DOT_CONNECTING") ;;
  *) parts+=("$CB_DOT_OFF") ;;
esac
status_rest
[[ -n "$s_rel" ]] && parts+=("$CB_UPDATE$s_rel")
( IFS=' '; printf '%s' "${parts[*]}" )
usage_tap
exit 0
