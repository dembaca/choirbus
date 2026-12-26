#!/usr/bin/env bash
# UserPromptSubmit hook: this agent just started working on something.
#
# Flips the agent's status on the bus to 🛠 working. The matching flip back to 💤 idle
# happens in the Stop hook, but only when the turn is actually allowed to end —
# a blocked stop means we are still busy.
#
# Carries no content: presence and a project label, never the prompt.
# Asks the MCP server (RT-6.17), never Mattermost. The local steps come first
# and need no server: with the key from the server's endpoint file (while its
# process runs), a new turn always clears the last turn's state and stops a
# running listener. Only the status waits on the server; without one, or
# without a bus session, nothing more happens, and nothing is printed.
# Spec: RT-6.2 (step 6), RT-6.3, RT-6.13 (step 5) in docs/arc42/06-runtime-view.md.
set -uo pipefail
began="$(date +%s)"   # first of all: a permission prompt asked from now on is not the last turn's (RT-6.13 step 5)

# shellcheck source=../cli/choirbus-lib.sh
CB_ENV_QUIET=1 CB_ENV_DEFER=1 source "$(cd "$(dirname "$0")/../cli" && pwd)/choirbus-lib.sh"
cb_read_hook_input            # drains the payload: its session id, and whether the bus woke the turn
[[ -z "$CB_ENV_ERR" ]] || exit 0   # names that differ or an old one alone (#169): logged, the hook stays out
# The hook has 5 s (hooks.json); every call to the server fits in 4.
cb_env_set CB_BUS_DEADLINE MM_BUS_DEADLINE "$(( $(date +%s) + 4 ))"
cb_wait_rebind || true        # the first prompt after /resume: the server's move to this id (RT-6.60)
# /choirbus:join (#772), and /choirbus:me, :status and :roster (RT-6.58): a prompt that is exactly the command is answered here, to the person
# alone, and blocked: no turn starts, so the status stays as it is.
typed="$(jq -r '.prompt // "" | gsub("^[[:space:]]+|[[:space:]]+$"; "")' <<<"$CB_HOOK_INPUT" 2>/dev/null)" || typed=""
case "$typed" in
  /choirbus:join | "/choirbus:join again" | "/choirbus:join rotate" | /choirbus:login | "/choirbus:login again")
    out="$(CB_HOOK_INPUT="$CB_HOOK_INPUT" bash "$(dirname "$0")/join-command.sh" "$typed")"
    # ADR-040: the hand-over to the tool `join` blocks nothing, the turn starts as any other: its
    # answer is printed at the end, after the turn's usual steps; a block ends here.
    if [[ -n "$out" ]] && ! jq -e '.decision == "block"' <<<"$out" >/dev/null 2>&1; then
      handover="$out"
    elif [[ -n "$out" ]]; then
      printf '%s\n' "$out"
      exit 0
    fi
    ;;
  /choirbus:me | /choirbus:status | /choirbus:roster)  # RT-6.58: as the join, to the person alone
    out="$(bash "$(dirname "$0")/info-command.sh" "$typed")"
    if [[ -n "$out" ]]; then
      printf '%s\n' "$out"
      exit 0
    fi
    ;;
esac
# The hook's one answer to the person, at the end: the join's hand-over (ADR-040), else, while the
# session has no token, one line at every prompt as a systemMessage, which never reaches the model
# (RT-6.34 step 3): type /choirbus:join where the harness's dialog is offered, else the waiting
# device login's link and code. Read only; also before a bus session exists, which a session
# without a token has not.
person_line() {
  local line
  if [[ -n "${handover:-}" ]]; then
    printf '%s\n' "$handover"
    return 0
  fi
  cb_bus GET /v1/login/prompt 2>/dev/null || return 0
  line="$(jq -r '.line // empty | strings' <<<"$CB_BUS_BODY" 2>/dev/null)" || line=""
  [[ -z "$line" ]] || jq -nc --arg m "$line" '{systemMessage: $m, suppressOutput: true}'
}

# When this prompt came, for the server to close the permission prompts the turn before left open
# (RT-6.13 step 5, #1680). Nothing for a prompt Claude Code made itself, which may come in the middle
# of a turn: a subagent's report, another session's message, a channel's push. They come as a tag.
left_before() {
  case "$typed" in
    "" | '<'* | *'<task-notification>'* | *'<cross-session-message'* | *'<teammate-message'* | *'<channel source='*) ;;
    *) printf '%s' "$began" ;;
  esac
}

cb_state_key >/dev/null 2>&1 || cb_bus_me || { person_line; exit 0; }   # the session's key keys the turn and listen state

# The turn begins: tell the server first, before anything else may use up the
# 5 s. Its sign-of-life rule (RT-6.6 step 1) counts a turn only from here; a
# turn it does not know runs as no turn, and a push in it turns the agent
# silent after 45 s, its crown with it (#64). A killed listener writes nothing.
cb_bus POST /v1/presence "$(jq -nc --arg l "$(basename "${CORRAL_WORKDIR:-$PWD}")" --arg at "$(left_before)" \
  '{state: "working", label: $l} + if $at == "" then {} else {prompt_at: ($at | tonumber)} end')" || true

# Who started this turn: the bus (a channel push, or the listener that ended on
# a message) or the human. The Stop hook that ends the turn notes the end, so
# the summary can say how long it ran (RT-6.9).
by=human

# A new turn: forget what the Stop hook checked in the last one.
state="$(cb_turn_state_file 2>/dev/null)" && rm -f "$state"
# A turn the channel push started (RT-6.12) answers the bus; like an answer
# from inside a listen window it needs no sign-off of its own. The plugin's tag
# is `choirbus` alone since 0.113.0 (#356; the old names were read until 0.112.0).
prompt="$(jq -r '.prompt // ""' <<<"$CB_HOOK_INPUT" 2>/dev/null)" || prompt=""
if [[ -n "${state:-}" ]] && cb_channel_push && [[ "$prompt" == '<channel source="plugin:choirbus:'* ]]; then
  cb_state_mkdir "$(dirname "$state")" && printf 'BY_BUS=1\n' >"$state" 2>/dev/null
  by=bus
fi

# Listen window (RT-6.2, RT-6.3). A listener still running means the human is
# back before anything arrived: stop it and close the window. A listener that
# ended on a message is what started this turn: keep the window, so the Stop
# hook resumes it afterwards instead of asking for a second sign-off. So does
# a window that just ran out: its end started this turn, not the human, and
# removing it would make the Stop hook open the next one — a turn every
# window, for good.
if lf="$(cb_bot_state_file listen 2>/dev/null)" && [[ -f "$lf" ]]; then
  pid="$(sed -n 's/^PID=//p' "$lf" | head -1)"
  ended="$(sed -n 's/^ENDED=//p' "$lf" | head -1)"
  if [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 0 ]] && kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null || true
    rm -f "$lf"
  elif [[ "$ended" == over && -n "$(find "$lf" -mmin -2 2>/dev/null)" ]]; then
    by=bus
  elif [[ "$ended" != event ]]; then
    rm -f "$lf"
  else
    by=bus
  fi
fi

cb_stat turn by="$by"
# Where Claude Code books each request's tokens: the MCP server measures the
# bus's share from it at session end (RT-6.9).
transcript="$(jq -r '.transcript_path // ""' <<<"${CB_HOOK_INPUT:-}" 2>/dev/null)" || transcript=""
[[ -z "$transcript" ]] || cb_stat transcript "path=$transcript"
person_line

exit 0
