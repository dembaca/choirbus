#!/usr/bin/env bash
# What this session knows of itself and of the bus, for the person at the machine (RT-6.58):
#
#   choirbus-info.sh me        # name and alias, home and guests, owner and trusted humans, capabilities, model, version
#   choirbus-info.sh status    # connection, console and fingerprint, login, pattern, pin and keys, warnings
#   choirbus-info.sh roster    # the reachable agents of the home: name, status, model, task, 👑
#
# Claude Code's /choirbus:me, /choirbus:status and /choirbus:roster run it from the
# UserPromptSubmit hook (hooks/info-command.sh), the lines shown to the person only; the person
# may run it in their own shell too. It asks this session's MCP server over the hook API
# (`GET /v1/info`, RT-6.17) and prints only named fields, control characters dropped and every
# text cut, never the server's raw answer: a post's text or a login's link and code never reach
# the terminal through it (`/choirbus:join` shows the login).
#
# Exit 0 with the lines; 1 when the server answered with an error; 2 for a wrong argument or no
# jq; 3 when no MCP server of this session answers: choirbus-login.sh then says why (its
# `Cause:` line).
set -uo pipefail

LIB="$(cd "$(dirname "$0")" && pwd)/choirbus-lib.sh"
# shellcheck source=choirbus-lib.sh
source "$LIB"

what="${1:-}"
case "$what" in
  me | status | roster) ;;
  *)
    echo "usage: $0 me|status|roster" >&2
    exit 2
    ;;
esac
command -v jq >/dev/null 2>&1 || { echo "choirbus-info.sh: needs jq" >&2; exit 2; }

# The lines of cli/choirbus-login.sh for the person (#825): its causes, the last start, the step
# to take. It runs as a child process, so in a Vibe shell its number goes to it as CB_VIBE_PID and
# VIBE_SESSION stays off: there the script would take its own parent — this script — for the
# session's process (cb_vibe_pid) and read a start file no server wrote, losing the last start
# (#532).
login_lines() {
  local script
  script="$(dirname "$0")/choirbus-login.sh"
  env "$@" bash "$script" 2>&1 | grep -E '^(Cause|Last start|To start|Join|Console|Home|Owner)' || true
}

cb_bus GET "/v1/info?what=${what}"
ok=$?
status="${CB_BUS_STATUS:-}"
if (( ok != 0 )) && [[ -z "$status" || "$status" == 000 || "$status" == 401 || -n "${cb_bus_session_refused:-}" ]]; then
  echo "No MCP server of this session answers, so the bus's ${what} is not known here."
  if vibe_pid="$(cb_vibe_pid)"; then
    login_lines VIBE_SESSION= CB_VIBE_PID="$vibe_pid"
  else
    login_lines
  fi
  exit 3
fi
if (( ok != 0 )); then
  cb_bus_explain
  exit 1
fi

# The jq program: every text through `t` (strings only, control characters dropped, 200 characters).
common='def t: strings | gsub("[[:cntrl:]]"; "") | .[0:200];
  def n: if type == "number" then floor | tostring else t end;
  def names: [.[]? | (.username // .id) | t] | join(", ");
  def pinline: if .pinned then "pinned" + ([.pins[]? | .name | t] | join(", ") | if . == "" then "" else " (\(.))" end)
    else "no pin" end;
  def keyline: if type != "object" then "" else
    " · keys: " + ([.keys[]? | t] | join(", ") | if . == "" then "none" else . end)
    + ([(.source | t | "from \(.)"), (.record_age_sec | numbers | "\(n) s old")] | join(", ") | if . == "" then "" else " (\(.))" end)
    + ([.approvals[]?] | length | if . == 1 then " · 1 approving key" elif . > 1 then " · \(.) approving keys" else "" end)
    + (if .problem then " · \(.problem | t)" elif .warning then " · \(.warning | t)" else "" end) end;'

me='
  .info as $i
  | ($i.nats_name // "") as $self
  | ([.roster[]? | select(.agent == $self)] | first // {}) as $row
  | "Name: \($self | t // "not known yet")" + (if $i.alias then " (\($i.alias | t))" else "" end),
    (if $i.on_bus == false then "On the bus: no (\($i.reason | t))" else empty end),
    "Home: \($i.home | t // "none")" + (if ($i.guests // []) | length > 0 then "; guests: \([$i.guests[] | t] | join(", "))" else "" end)
      + (if $i.lobby then "; lobby: \($i.lobby | t)" else "" end),
    (if $i.crown then "Crown: yes (the coordinator of \($i.crown | t))" else "Crown: no" end),
    (if $row.owner then "Owner: \($row.owner | t)" else empty end),
    "Trusted humans: \(($i.trusted_humans.humans // []) | names | if . == "" then "none (approvals over the bus are off)" else . end)",
    (if $row.skills then "Capabilities: \([$row.skills[] | t] | join(", "))" else "Capabilities: none stated" end),
    "Model: \($row.model | t // "not stated")",
    (if $row.task then "Task: \($row.task | t)" else empty end),
    "Version: \($i.version | t)"
'

st='
  .info as $i
  | "Connection: " + (if $i.on_bus then "on the bus" else "off the bus: \($i.reason | t)" end),
    (if $i.for_person then "Last start: \($i.for_person | t)" else empty end),
    "Console: " + ($i.settings.console // "none" | t) + " (settings from \($i.settings.source // "none" | t))",
    "Fingerprint: " + (if $i.settings.differs == null then "not compared" elif ($i.settings.differs | length) > 0 then "differs: \([$i.settings.differs[] | t] | join(", "))" else "matches (\($i.settings.fingerprint_source // "none" | t))" end),
    "Login: \($i.login.state | t)" + (if $i.login.reason and $i.login.state != "token" then " (\($i.login.reason | t))" else "" end),
    "Pattern: \($i.pattern.pattern // "coordinator" | t)" + (if $i.pattern.effect == "no crown" then " (no coordinator: questions go to the person)" else " (questions go to the coordinator first)" end),
    "Pin and keys: " + ($i.trust | pinline) + ($i.trust.keys | keyline),
    (if $i.release.latest // $i.release.newer then "Release: \([$i.release.latest, $i.release.newer] | map(strings) | first | t) is available" else empty end),
    (.status_line | if . == "on" then "Status line: on"
      elif . == "not_seen" then "Status line: not seen yet (it reports within a minute; if it stays, set it up: https://github.com/dembaca/choirbus/blob/main/adapters/claude.md#status-line)"
      elif . == "no_name" then "Status line: not known yet (it reports once the session has its name on the bus)"
      else empty end),
    (if $i.warning then "Warning: \($i.warning | t)" else "Warnings: none" end)
'

ro='
  (if .roster_error then "Roster not read: \(.roster_error | t)" else empty end),
  (if ((.roster // []) | length) == 0 and (.roster_error | not) then "No agent is reachable in this home." else empty end),
  (.roster // [] | .[] | "\((.crown // (if .coordinator then "\ud83d\udc51" else null end)) // "  " | t)  \(.agent | t)  [\(.status | t)]  \(.model // "-" | t)  \(.task // "-" | t)" + (if .skills then "  {\([.skills[] | t] | join(", "))}" else "" end))
'

case "$what" in
  me) prog="$me" ;;
  status) prog="$st" ;;
  roster) prog="$ro" ;;
esac
jq -r "$common $prog" <<<"$CB_BUS_BODY" 2>/dev/null || { echo "choirbus-info.sh: the MCP server's answer is not one this script reads (HTTP ${status})" >&2; exit 1; }
exit 0
