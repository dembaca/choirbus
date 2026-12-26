#!/usr/bin/env bash
# /choirbus:join for the person, never the model (#772, ADR-028's amendment of 2026-12-11,
# RT-6.34 step 10). turn-status.sh, the UserPromptSubmit hook, hands it the prompt when it is
# exactly the command; this prints the hook's answer: a block whose reason holds the lines
# of cli/choirbus-login.sh, the join, the login's state and, while a login waits, its link
# and code. Claude Code shows a block's reason to the person and adds neither it nor the
# prompt to the model's context (checked with Claude Code 2.1.332, #772); it does keep both
# in the session's transcript file, which the agent can read (named under the limits that
# stay in ADR-028).
# Its argument is the typed prompt: the join, `again` (a new approval now) or `rotate` (a new
# host key for this machine, RT-6.34 step 10). Only turn-status.sh runs it, never an agent.
#
# For `rotate` it first checks that the hook input (CB_HOOK_INPUT, turn-status.sh's) is Claude
# Code's for a prompt the person typed, not a call from an agent's own Bash (cb_typed_by_person),
# then writes a one-time nonce beside the session's endpoint file (cb_rotate_nonce) and hands it
# to the script, which sends it: the server rotates only with it. Together they stop an agent that
# runs the route, the script or this hook in its turn, by mistake or told to by a post; a process
# of the same user that forges the hook input and a transcript on purpose is not stopped
# (RT-6.34 step 10).
#
# /choirbus:login [again] is the old name, an alias for one release. Never writes the join:
# that is the join line in the person's own shell. Without jq nothing is printed and
# the prompt goes on to the command, whose text tells the model to run nothing.
set -uo pipefail

case "${1:-}" in
  /choirbus:join | /choirbus:login) arg="" ;;
  "/choirbus:join again" | "/choirbus:login again") arg=again ;;
  "/choirbus:join rotate") arg=rotate ;;
  *) exit 0 ;;
esac
command -v jq >/dev/null 2>&1 || exit 0

here="$(cd "$(dirname "$0")" && pwd)"
if [[ "$arg" == rotate ]]; then
  # shellcheck source=../cli/choirbus-lib.sh
  CB_ENV_QUIET=1 CB_ENV_DEFER=1 source "$here/../cli/choirbus-lib.sh"
  if ! cb_typed_by_person "/choirbus:join rotate"; then
    lines="Host key not rotated: only /choirbus:join rotate typed by the person in Claude Code rotates it, never a call from an agent's turn."$'\n'
    lines+="$(bash "$here/../cli/choirbus-login.sh" 2>&1)"
  elif cb_rotate_nonce; then
    lines="$(CB_LOGIN_ROTATE_NONCE="$cb_rotate_nonce_value" bash "$here/../cli/choirbus-login.sh" rotate 2>&1)"
    rm -f "$cb_rotate_nonce_file"  # the server took it; left only when none answered
  else
    lines="Host key not rotated: the one-time proof could not be written beside this session's MCP server."$'\n'
    lines+="$(bash "$here/../cli/choirbus-login.sh" 2>&1)"
  fi
else
  # shellcheck disable=SC2086 # arg is "" or "again", one word
  lines="$(bash "$here/../cli/choirbus-login.sh" $arg 2>&1)"
  dialog=$?
fi
[[ -n "$lines" ]] || lines="The bus gave no answer."
# #1618: the device login's link and code as a block of their own, first, with a blank line before
# and after, so the person picks them out at once; the line that only repeats "this machine" goes.
# Here alone: the script's lines are shared with OpenCode and pi (tests/vectors/login-lines.json).
link_line="$(grep -m1 -E '^Link: https://' <<<"$lines")"
code_line="$(grep -m1 -E '^Code: ' <<<"$lines")"
if [[ -n "$link_line" && -n "$code_line" ]]; then
  rest="$(grep -v -E '^(Link: https://|Code: |Approve at: this machine)' <<<"$lines")"
  lines=$'\n'"$link_line"$'\n'"$code_line"$'\n\n'"$rest"
fi
# ADR-040: the server offers the sign-in dialog (Claude Code on this machine, a login without a
# token). The prompt goes on to the model with one instruction, to call the tool `join`, which
# opens the harness's dialog; the lines, the device login's link and code among them, go to the
# person alone as the hook's systemMessage, which Claude Code never adds to the model's context.
if [[ "${dialog:-0}" == 10 ]]; then
  jq -nc --arg m "Choirbus join:"$'\n'"$lines" '{systemMessage: $m, hookSpecificOutput:
    {hookEventName: "UserPromptSubmit", additionalContext: "The person typed /choirbus:join and the bus offers its sign-in dialog: call the tool `join` once, with no arguments, and tell the person its outcome in one sentence. Never ask for, repeat or post a link or a code."}}'
  exit 0
fi
# Claude Code frames a block as "operation blocked by hook": the first line says it is an answer, not an error,
# and `suppressOriginalPrompt` leaves the typed command out of the frame.
jq -nc --arg r "Choirbus join: the answer below is not an error, only shown to you, never to the agent."$'\n'"$lines" \
  '{decision: "block", reason: $r, hookSpecificOutput: {hookEventName: "UserPromptSubmit", suppressOriginalPrompt: true}}'
