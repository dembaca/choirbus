#!/usr/bin/env bash
# This session's NATS login, for the person at the machine (RT-6.34 step 10): what
# bus_info.login says, as lines, through this session's MCP server (RT-6.17).
#
#   choirbus-login.sh          # the join, then the state: a token held (and as whom), waiting
#                              # (and how), cooling, error, none
#   choirbus-login.sh again    # a new approval now, unless one waits, a token is held or the
#                              # cooldown runs (never shortened); at most 4 an hour
#
# A new host key is no command of this script: only the person's typed /choirbus:join rotate in
# Claude Code makes one, through its prompt hook and a one-time nonce the server checks (RT-6.34
# step 10). Without that nonce a call with `rotate` asks nothing.
#
# Claude Code's /choirbus:join runs it from its UserPromptSubmit hook, its lines shown to the
# person only (hooks/join-command.sh, #772); the person may run it in their own shell too. It
# prints only the named fields - the join (where it came from, the console, the home, the
# owner, or the line to run without one), the state, who logged in, the reason, the waiting
# approval's link and code, how long they are good for and when a new approval can start -
# never the server's raw answer, so nothing else it might carry reaches the terminal. The link and the code are the person's: never post them on the
# bus (the server refuses a post that carries them, RT-6.34 step 11).
#
# Exit 0 with the lines; 10 with them when the server offers the sign-in dialog (`dialog`, ADR-040:
# Claude Code on this machine, a login without a token), for join-command.sh, which then hands
# the command to the tool `join`; 1 when the server answered with an error; 2 for a wrong argument or
# no jq; 3 when no MCP server of this session answers (no token here, nothing to ask): it then
# says whether CB_JOIN_URL is set (cb_join_file_lines), says why the server is not there and how to
# start it without a new session (RT-6.34 step 10).
set -uo pipefail

LIB="$(cd "$(dirname "$0")" && pwd)/choirbus-lib.sh"
# shellcheck source=choirbus-lib.sh
source "$LIB"

case "${1:-}" in
  "") method=GET path=/v1/login/state ;;
  again) method=POST path=/v1/login/again ;;
  rotate)  # join-command.sh's, with the nonce it wrote (RT-6.34 step 10)
    if [[ ! "${CB_LOGIN_ROTATE_NONCE:-}" =~ ^[0-9a-f]{64}$ ]]; then
      echo "choirbus-login.sh: a new host key is the person's /choirbus:join rotate, typed in Claude Code; this script makes none" >&2
      exit 2
    fi
    method=POST path=/v1/login/rotate ;;
  *)
    echo "usage: $0 [again]" >&2
    exit 2
    ;;
esac
if ! command -v jq >/dev/null 2>&1; then
  echo "choirbus-login.sh: needs jq" >&2
  exit 2
fi

# What failed at the last start, from the file the server leaves in the state directory (#825):
# data only, never run: control characters dropped, at most 300 characters per text, a file
# older than 3 days left out.
last_start() {
  local f now age at
  f="$(cb_start_file)" || return 0
  [[ -f "$f" && ! -L "$f" ]] || return 0
  now="$(date +%s)"
  # Another console's entries are not this shell's to show (#1335).
  jq -r --argjson now "$now" --arg mine "$(cb_own_console)" '
    def clean: strings | gsub("[[:cntrl:]]"; "") | .[0:300];
    (if type == "array" then .[] else empty end)
    | select($mine == "" or (.of // "" | tostring | (startswith("http") | not) or . == $mine))
    | select((.at | type) == "number" and ($now - .at) < 259200 and ($now - .at) >= 0)
    | "\(($now - .at) | floor)\t\(.stage | clean)\t\(.why | clean)\t\(.step | clean)"' \
    "$f" 2>/dev/null | while IFS=$'\t' read -r age stage why step; do
    [[ -n "$stage" ]] || continue
    if (( age < 90 )); then at="${age} s ago"
    elif (( age < 5400 )); then at="$(( age / 60 )) min ago"
    elif (( age < 129600 )); then at="$(( age / 3600 )) h ago"
    else at="$(( age / 86400 )) days ago"; fi
    echo "Last start (${at}): ${stage}: ${why}. Next: ${step}."
  done
}

# Whether a harness above this script was started with --strict-mcp-config (then no plugin's MCP
# server starts): the parent processes' command lines, at most 8 up; nothing where ps cannot look.
strict_mcp_config() {
  local pid=$$ n=0 args
  while (( n++ < 8 )); do
    pid="$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')" || return 1
    [[ "$pid" =~ ^[0-9]+$ ]] && (( pid > 1 )) || return 1
    args="$(ps -o args= -p "$pid" 2>/dev/null)" || return 1
    [[ "$args" == *--strict-mcp-config* ]] && return 0
  done
  return 1
}

# Why this shell is refused the workspace's endpoint file for another installation's console
# (cb_console_refusal, #1335), or fails.
console_refused() {
  local file
  [[ -z "${CB_BUS_FROM:-}" && -z "${cb_bus_session_refused:-}" ]] || return 1
  file="$(cb_bus_file --any-tie 2>/dev/null)" || return 1
  cb_console_refusal "$file"
}

# The one cause found when no server answers, as one line with its one fix and the link to all
# causes (docs/join.md, "When the session has no MCP server"; RT-6.57, ADR-038 point 8).
no_server_cause() {
  local why fix="/mcp, choose choirbus, reconnect"
  local all="https://github.com/dembaca/choirbus/blob/main/docs/join.md#when-the-session-has-no-mcp-server"
  if strict_mcp_config; then
    why="Claude Code was started with --strict-mcp-config, so no plugin's MCP server starts: start a new session without it"
  elif ! command -v uvx >/dev/null 2>&1 && ! command -v uv >/dev/null 2>&1; then
    why="uv and uvx are not on the PATH, so the choirbus server cannot start: install uv, then ${fix}"
  elif [[ -n "${cb_bus_session_refused:-}" ]] || { [[ -z "${CB_BUS_FROM:-}" ]] && cb_bus_file --any-tie >/dev/null 2>&1; }; then
    why="a choirbus server of this workspace runs under another session id: after /clear or a resume, ${fix}"
  else  # none found, or one that does not answer; a missing CB_JOIN_URL is the server's own start line
    why="no choirbus server answers in this session: ${fix}"
  fi
  echo "Cause: ${why} (all causes: ${all})."
}

if [[ "$path" == /v1/login/rotate ]]; then
  cb_bus_private_body=1 cb_bus POST "$path" "{\"nonce\":\"$CB_LOGIN_ROTATE_NONCE\"}"
elif [[ "$method" == POST ]]; then
  cb_bus POST "$path" '{}'
else
  cb_bus GET "$path"
fi
ok=$?
status="${CB_BUS_STATUS:-}"
if (( ok != 0 )) && [[ -z "$status" || "$status" == 000 || "$status" == 401 || -n "${cb_bus_session_refused:-}" ]]; then
  echo "No MCP server of this session answers, so its login state is not known here."
  # A server was found but refused or failed (a stale key, an HTTP status): its reason, as is.
  # None found, or another session's: no_server_cause below says that in its one line.
  if [[ -n "${CB_BUS_FROM:-}" && -z "${cb_bus_session_refused:-}" ]]; then
    cb_bus_explain 2>&1
  fi
  # Whether CB_JOIN_URL is set (no server to ask), then why the server is not
  # there: the last start's report where the server ran and failed (#825), else the one cause
  # found, in one line with its one fix (RT-6.57, #881).
  cb_join_file_lines
  started="$(last_start)"
  if refused="$(console_refused)"; then
    # #1455: another installation's console, the one cause, in the words of post and poll; no
    # /mcp advice, a reconnect changes neither console.
    [[ -z "$started" ]] || printf '%s\n' "$started"
    echo "Cause: refused: ${refused} (RT-6.17)"
  elif [[ -n "$started" ]]; then
    printf '%s\n' "$started"
    echo "To start the server without a new session: fix that, then /mcp, choose the choirbus server, reconnect."
  else
    no_server_cause
  fi
  exit 3
fi
# A refused rotation (403: no proof that the person typed it) is printed as the state is, its
# `rotated` line saying why.
if (( ok != 0 )) && [[ "$status" != 503 && ! ( "$status" == 403 && "$path" == /v1/login/rotate ) ]]; then
  cb_bus_explain
  exit 1
fi

# One field as one printable line: control characters dropped, at most 300 characters, or the
# second argument's bound (the rotate line is the server's own text and longer, #1302).
field() {
  jq -r --arg k "$1" --argjson n "${2:-300}" '.[$k] // empty | if type == "number" then floor | tostring else . end
    | strings | gsub("[[:cntrl:]]"; "") | .[0:$n]' <<<"$CB_BUS_BODY" 2>/dev/null
}

# One field of the join (hostjoin.info), as field does.
join_field() {
  jq -r --arg k "$1" '.join[$k] // empty | strings | gsub("[[:cntrl:]]"; "") | .[0:300]' \
    <<<"$CB_BUS_BODY" 2>/dev/null
}

state="$(field state)"
# A waiting approval, before anything else (#1260): where to approve, the link and the code
# together or neither (the person opens the link and types the code there), how long.
waiting_lines() {
  local by link code expires
  by="$(field by)"
  case "$by" in
    link) echo "Approve at: this machine (the device login)" ;;
    approval) echo "Approve at: the responsible human's direct message" ;;
    other) echo "Approve at: another agent's session on this machine (its window shows the link and the code)" ;;
  esac
  link="$(field link)"
  # Only an https link and a device-flow code, as the server checked them; anything else is left out.
  [[ "$link" =~ ^https://[^[:space:]]+$ ]] || link=""
  code="$(field code)"
  [[ "$code" =~ ^[A-Za-z0-9]{4,10}(-[A-Za-z0-9]{4,10})?$ ]] || code=""
  if [[ -n "$link" && -n "$code" ]]; then
    local notice
    notice="$(field notice)"  # another console's passkeys are known here (#1400): before the link
    [[ -n "$notice" ]] && echo "$notice"
    echo "Link: ${link}"
    echo "Code: ${code}"
    echo "To approve: open the link, log in and type the code."
  fi
  expires="$(field expires_in)"
  [[ "$expires" =~ ^[0-9]+$ ]] && echo "Good for: ${expires} s"
  return 0
}
[[ "$state" == waiting ]] && waiting_lines
# What a rotate did (Login.rotate's line), first: it is what the person asked for.
rotated="$(field rotated 1500)"  # whole: its restart hint ends it (#1302)
[[ -n "$rotated" ]] && echo "$rotated"
# Whether the session is on the bus, first (RT-6.34 step 10): the login's reason says what the token is,
# not whether the session is connected. Only a server that says it (`bus`); the other plugins' lines are as before.
bus_on="$(jq -r '.bus | if type == "object" then (.on_bus | tostring) else empty end' <<<"$CB_BUS_BODY" 2>/dev/null)"
case "$bus_on" in
  true)
    bus_home="$(jq -r '.bus.home // empty | strings | gsub("[[:cntrl:]]"; "") | .[0:100]' <<<"$CB_BUS_BODY" 2>/dev/null)"
    bus_name="$(jq -r '.bus.name // empty | strings | gsub("[[:cntrl:]]"; "") | .[0:100]' <<<"$CB_BUS_BODY" 2>/dev/null)"
    bus_why="$(jq -r '.bus.reason // empty | strings | gsub("[[:cntrl:]]"; "") | .[0:600]' <<<"$CB_BUS_BODY" 2>/dev/null)"
    # the marks as bytes: no emoji literal in the shell code (RT-6.2 step 6)
    if [[ "$state" =~ ^(waiting|cooling|error)$ ]]; then  # not `starting`: a refresh under way
      # connected still, but its login ended (#1617): no check mark beside "Login state: waiting"
      printf '! Still connected as %s, but its login is not in order (Login state below): it leaves the bus at its next reconnect\n' "${bus_name:-this session}"
    elif [[ -n "$bus_why" ]]; then # its home is not granted (RT-6.10 step 8)
      printf '\xe2\x9c\x93 On the bus as %s, without its home: %s\n' "${bus_name:-this session}" "$bus_why"
    else
      printf '\xe2\x9c\x93 On the bus: ~%s as %s\n' "${bus_home:-?}" "${bus_name:-this session}"
    fi
    ;;
  false)
    if [[ "$(jq -r '.bus.joining == true' <<<"$CB_BUS_BODY" 2>/dev/null)" == true ]]; then
      # this join brought a session back that had left (RT-6.59 step 4): its bus starts in the background
      printf '\xe2\x86\xbb Joining again: the bus starts; /choirbus:status shows when it is on\n'
    else
      bus_why="$(jq -r '.bus.reason // empty | strings | gsub("[[:cntrl:]]"; "") | .[0:600]' <<<"$CB_BUS_BODY" 2>/dev/null)"
      printf '\xe2\x9c\x97 Not on the bus: %s\n' "${bus_why:-the reason is not known}"
    fi
    ;;
esac
case "$state" in
  token | waiting | cooling | error | starting | none) ;;
  *)
    echo "choirbus-login.sh: the MCP server gave no login state (HTTP ${status})" >&2
    exit 1
    ;;
esac

# Where the join comes from (hostjoin.info); since 0.130.0 only CB_JOIN_URL, set in the project's
# environment, never a command at the host (ADR-038, RT-6.57).
set_join="Set CB_JOIN_URL, the URL from the console's \"Add agent\", in this project's environment."
case "$(join_field source)" in
  env) echo "Join: from CB_JOIN_URL" ;;
  none) echo "Join: none. ${set_join}" ;;
esac
console="$(join_field console)"
[[ -n "$console" ]] && echo "Console: ${console}"
home="$(join_field home)"
[[ -n "$home" ]] && echo "Home: ${home}"
owner="$(join_field owner)"
[[ -n "$owner" ]] && echo "Owner: ${owner}"
why="$(join_field reason)"
if [[ -n "$why" ]]; then
  echo "Join refused: ${why}"
fi

# What failed at this start, with the next step (server: `start`); text as data, as field does.
jq -r '.start // [] | if type == "array" then .[] else empty end
  | select(type == "object")
  | "Start: \(.stage | strings | gsub("[[:cntrl:]]"; "") | .[0:300]): \(.why | strings | gsub("[[:cntrl:]]"; "") | .[0:300]). Next: \(.step | strings | gsub("[[:cntrl:]]"; "") | .[0:300])."' \
  <<<"$CB_BUS_BODY" 2>/dev/null
echo "Login state: ${state}"
# a name, never a number turned into one
user="$(jq -r '.logged_in_as // empty | strings | gsub("[[:cntrl:]]"; "") | .[0:300]' <<<"$CB_BUS_BODY" 2>/dev/null)"
[[ -n "$user" ]] && echo "Logged in as: ${user}"
reason="$(field reason)"
# a token needs no reason where the first line says whether the session is on the bus (a server that
# sends `bus`): the login is in order, and its reason is the model's text (RT-6.34 step 10); the lines
# the other plugins share (tests/vectors/login-lines.json) have no bus line and keep it
[[ -n "$reason" && ! ( "$state" == token && -n "$bus_on" ) ]] && echo "Reason: ${reason}"
again="$(field again_in)"
[[ "$again" =~ ^[0-9]+$ ]] && echo "New approval possible in: ${again} s"
case "$state" in
  error | none) [[ "$status" == 503 ]] && exit 1 ;;
esac
[[ "$status" == 403 ]] && exit 1
if [[ -z "${1:-}" && "$(jq -r '.dialog == true' <<<"$CB_BUS_BODY" 2>/dev/null)" == true ]]; then
  echo "Sign-in: a dialog opens now; it or the link and code above, either one is enough."
  exit 10
fi
exit 0
