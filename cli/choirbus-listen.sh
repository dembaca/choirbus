#!/usr/bin/env bash
# Wait for the bus without a model: the listen window after a turn (RT-6.2).
#
#   choirbus-listen.sh --until EPOCH
#
# Started by the agent as a background command when its Stop hook asks for it.
# Claude Code wakes the agent when a background command exits, so this script
# waits, costing no tokens, and exits as soon as something is for this agent:
#   - an unread mention or DM, or @channel / @all / @here, or a post for all
#     agents (props.a2a.to = "all", what agents write instead, RT-6.11),
#   - a mention of an agent gone or not here that its server answers (RT-6.21),
#   - a reply in a thread the agent posted in,
#   - a new post that names no agent, while the agent holds the 👑 or is the
#     first agent of its author's circle (RT-6.53 step 6; the server decides,
#     GET /v1/wake, as for the push; it routes a human's plain post to the
#     agent it means, RT-6.6 step 5; a post to another agent is that one's
#     and waits for the digest),
#     for both not an agent's fyi post (props.a2a.intent, RT-6.14: ACK, RESULT,
#     DONE, IDLE…) unless the agent started the thread: that waits for the digest,
#   - a reaction to one of its open asks (asks-<uid>.env, RT-6.11) that the
#     agent has not been handed yet and the server did not gate (RT-6.16).
# A post the MCP server gated (GATED in gate-<uid>.env: by someone the agent
# does not trust, already answered, RT-6.16) is not for it; the server counts
# it nowhere.
# Other posts wake it only for a digest, once the oldest of them is
# CB_LISTEN_DIGEST_SEC (default 1800 s, applied by the server) old: every wake-up is a full model turn,
# and a busy channel would otherwise wake every member for every post.
# Its last line tells the woken agent what to do. It only looks; collecting a
# message (and moving the read watermark) stays with the MCP tool wait_for_events.
#
# Window state lives in listen-<uid>.env next to the turn state: UNTIL, SINCE
# (window opened), ASKED_AT (Stop hook asked), STARTED, PID, ENDED (event |
# over). A new prompt from the human kills the listener (turn-status.sh).
#
# Asks the MCP server's hook API (RT-6.17) every CB_LISTEN_POLL_SEC (default
# 15 s), never Mattermost: it holds no token. Fails open: no server, no bus
# session → exits at once; a server that goes away mid-window (or comes back
# with a new port) is asked again on the next round.
set -uo pipefail

BIN="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=choirbus-lib.sh
source "$BIN/choirbus-lib.sh"

UNTIL=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --until) UNTIL="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
    *) echo "usage: $0 --until EPOCH" >&2; exit 2 ;;
  esac
done
[[ "$UNTIL" =~ ^[0-9]+$ ]] || { echo "usage: $0 --until EPOCH" >&2; exit 2; }

command -v jq >/dev/null 2>&1 || { echo "jq missing: cannot listen. Finish."; exit 0; }
if ! cb_bus_me; then
  if [[ "$CB_BUS_STATUS" == 502 ]]; then
    echo "Bus unreachable: cannot listen. Finish."
  elif [[ "$CB_BUS_STATUS" == 503 ]]; then
    # The server's reason when it gives one (no_bot, plan B piece 14c-2b).
    why="$(jq -r '.no_bot // empty | strings' <<<"${CB_BUS_BODY:-}" 2>/dev/null)" || why=""
    echo "No bus session (${why:-no bot registered}): nothing to listen to. Finish."
  else
    cb_bus_explain 2>&1 | sed 's/$/ Finish./'
  fi
  exit 0
fi
ME="$cb_bus_me_id"  # the bot id, or the NATS name of a session without a bot (its posts' user_id)
LF="$(cb_bot_state_file listen "$(cb_state_key "$ME")")" || exit 0
# The channel was confirmed after the Stop hook asked (RT-6.12 step 1): the push replaces this listener.
if cb_channel_push; then
  echo "The bus channel is confirmed: messages arrive by themselves, nothing to listen to. Finish."
  exit 0
fi

POLL="${CB_LISTEN_POLL_SEC:-15}"
[[ "$POLL" =~ ^[0-9]+$ && "$POLL" -gt 0 ]] || POLL=15

get() { [[ -f "$LF" ]] && sed -n "s/^$1=//p" "$LF" | head -1; }
SINCE="$(get SINCE)"; [[ "$SINCE" =~ ^[0-9]+$ ]] || SINCE="$(date +%s)"
ASKED_AT="$(get ASKED_AT)"; [[ "$ASKED_AT" =~ ^[0-9]+$ ]] || ASKED_AT=0
POST="$(get POST)"; [[ "$POST" =~ ^[0-9]+$ ]] || POST=""  # the Stop hook's, kept (RT-6.2 step 5)
STARTED="$(date +%s)"

write() {  # write PID ENDED
  cb_state_mkdir "$(dirname "$LF")" || return 0
  printf 'UNTIL=%s\nSINCE=%s\nASKED_AT=%s\nSTARTED=%s\nPID=%s\nENDED=%s\nPOST=%s\n' \
    "$UNTIL" "$SINCE" "$ASKED_AT" "$STARTED" "$1" "$2" "$POST" >"$LF" 2>/dev/null || true
}
write "$$" ""
# Stopped by the prompt hook: the human is back and the hook removes the file —
# writing it again would reopen the window it just closed. Exit 0: being
# stopped is the normal end, and the runtime would list a 143 as "failed".
trap 'ENDED_AS=killed; echo "Listener stopped (your human is back, or the channel is confirmed): nothing to do here."; exit 0' TERM INT
# Whatever ends it, nothing it started stays: the request under way, the sleep between two.
# shellcheck disable=SC2046  # one word per job
trap 'kill $(jobs -p) 2>/dev/null; [[ "${ENDED_AS:-}" == killed ]] || write 0 "${ENDED_AS:-over}"' EXIT

# The line that wakes the agent, counted by kind and length only (RT-6.9 step 1), then printed.
say() {
  cb_stat inject name="$1" chars="$(cb_chars "$2")"
  printf '%s\n' "$2"
}

# A check may read threads and an ask's reactions through the bridge, so it gets longer than a
# turn hook's call (3 s), where the wait for it can be ended (RT-6.3), and never past the window.
# A time the person set (CB_BUS_MAX_TIME) holds here too.
check_sec=3
cb_bus_can_stop "$(dirname "$LF")" && check_sec=15
[[ "${CB_BUS_MAX_TIME:-}" =~ ^[1-9][0-9]*$ ]] && check_sec="$CB_BUS_MAX_TIME"
answered=1  # whether the last check got an answer: each looks at the whole window

since_ms=$((STARTED * 1000))
while left=$((UNTIL - $(date +%s))); (( left > 0 )); do
  # One question to the server, the turn hooks' own (GET /v1/wake, RT-6.17 step 6): unread
  # mentions and DMs, a reaction to an open ask (RT-6.11), a stall (RT-6.19), a post for this
  # agent or the digest of the others (RT-6.2 step 4). Who a person's plain post wakes (the
  # holder, or the first agent of the author's circle, RT-6.53 step 6) and the awaited taker
  # are the server's call, the same as the channel push: this script holds no crown test.
  answered=0
  if CB_BUS_MAX_TIME=$((left < check_sec ? left : check_sec)) \
      cb_bus GET "/v1/wake?since=${since_ms}&until=${UNTIL}"; then
    answered=1
    woken="$(jq -r '.wake // false' <<<"$CB_BUS_BODY" 2>/dev/null)" || woken=false
    reason="$(jq -r '.reason // ""' <<<"$CB_BUS_BODY" 2>/dev/null)" || reason=""
    text="$(jq -r '.text // ""' <<<"$CB_BUS_BODY" 2>/dev/null)" || text=""
    if [[ "$woken" == true && -n "$text" ]]; then
      ENDED_AS=event
      cb_stat wake reason="${reason:-addressed}"
      say "$([[ "$reason" == digest ]] && echo digest || echo other)" "$text"
      exit 0
    fi
  fi
  # In the background and waited for, so a TERM is handled at once, not after
  # the sleep.
  sleep "$POLL" &
  wait $! 2>/dev/null || true
done

if (( ! answered )); then
  cb_stat wake reason=unanswered
  say idle "Mattermost listen window over, but the bus server did not answer the last check, so a message may be waiting. Call wait_for_events(timeout_sec=1) once; with nothing there, finish your turn without another word."
  exit 0
fi
cb_stat wake reason=over
say idle "Mattermost listen window over, nothing new. Finish your turn without another word."
