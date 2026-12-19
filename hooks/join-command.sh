#!/usr/bin/env bash
# /choirbus:join for the person, never the model (#772, ADR-028's amendment of 2026-12-11,
# RT-6.34 step 10). turn-status.sh, the UserPromptSubmit hook, hands it the prompt when it is
# exactly the command; this prints the hook's answer: a block whose reason holds the lines
# of cli/choirbus-login.sh, the join, the login's state and, while a login waits, its link
# and code. Claude Code shows a block's reason to the person and adds neither it nor the
# prompt to the model's context (checked with Claude Code 2.1.332, #772); it does keep both
# in the session's transcript file, which the agent can read (named under the limits that
# stay in ADR-028).
#
#   join-command.sh "/choirbus:join"          # the join and the login's state
#   join-command.sh "/choirbus:join again"    # a new approval now, as the login command's again
#   join-command.sh "/choirbus:join rotate"   # a new host key for this machine (RT-6.34 step 10)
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
# shellcheck disable=SC2086 # arg is "", "again" or "rotate", one word
lines="$(bash "$here/../cli/choirbus-login.sh" $arg 2>&1)"
[[ -n "$lines" ]] || lines="The bus gave no answer."
# Claude Code frames a block as "operation blocked by hook": the first line says it is an answer, not an error,
# and `suppressOriginalPrompt` leaves the typed command out of the frame.
jq -nc --arg r "Choirbus join: the answer below is not an error, only shown to you, never to the agent."$'\n'"$lines" \
  '{decision: "block", reason: $r, hookSpecificOutput: {hookEventName: "UserPromptSubmit", suppressOriginalPrompt: true}}'
