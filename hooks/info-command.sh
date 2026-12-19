#!/usr/bin/env bash
# /choirbus:me, /choirbus:status and /choirbus:roster for the person, never the model (RT-6.58,
# as join-command.sh, RT-6.34 step 10). turn-status.sh, the UserPromptSubmit hook, hands it the
# prompt when it is exactly one of the commands; this prints the hook's answer: a block whose
# reason holds the lines of cli/choirbus-info.sh. Claude Code shows a block's reason to the
# person and adds neither it nor the prompt to the model's context; it keeps both in the
# session's transcript file, as for /choirbus:join (ADR-028's limits).
#
#   info-command.sh "/choirbus:me"
#
# Without jq nothing is printed and the prompt goes on to the command's text, which tells the
# model to run nothing.
set -uo pipefail

case "${1:-}" in
  /choirbus:me) what=me ;;
  /choirbus:status) what=status ;;
  /choirbus:roster) what=roster ;;
  *) exit 0 ;;
esac
command -v jq >/dev/null 2>&1 || exit 0

here="$(cd "$(dirname "$0")" && pwd)"
lines="$(bash "$here/../cli/choirbus-info.sh" "$what" 2>&1)"
[[ -n "$lines" ]] || lines="The bus gave no answer."
# The block's frame reads like an error: the first line says it is an answer, and
# `suppressOriginalPrompt` leaves the typed command out of it (as join-command.sh).
jq -nc --arg r "Choirbus ${what}: the answer below is not an error, only shown to you, never to the agent."$'\n'"$lines" \
  '{decision: "block", reason: $r, hookSpecificOutput: {hookEventName: "UserPromptSubmit", suppressOriginalPrompt: true}}'
