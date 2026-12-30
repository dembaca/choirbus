#!/usr/bin/env bash
# Shared by the Claude Code and Codex status lines.
# One jq read, every field checked for its form (no control character reaches the
# terminal); fields joined by the unit separator, so an empty one stays a field.
status_read() {
  command -v jq >/dev/null 2>&1 || return 1
  local f=$1
  [[ -f "$f" ]] || return 1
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
    case "$s_why" in login|settings|fingerprint|setup|left) parts+=("$CB_ARROW $join_hint") ;; esac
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

cb_render_status() {
  local name=$2 crown=$3 join_hint=$4 st now show
  local s_at s_name s_conn s_why s_home s_crown s_agents s_unread s_asks s_last s_rel
  local -a parts
  st="$(status_read "$1")" || st=""
  now="$(date +%s)"
  s_at=0 s_name="" s_conn="" s_why="" s_home="" s_crown=0 s_agents=0 s_unread=0 s_asks=0 s_last=0 s_rel=""
  [[ -n "$st" ]] && IFS=$'\037' read -r s_at s_name s_conn s_why s_home s_crown s_agents s_unread s_asks s_last s_rel <<<"$st"
  show="${s_name:-$name}"
  if [[ -z "$st" || -z "$s_conn" ]] || (( now - s_at > 90 || s_at - now > 90 )); then
    # No file, one that does not parse, one its server stopped renewing (90 s) or one written by a
    # clock 90 s ahead: the name and
    # "?", never a false green. Without a file the crown of the old state file still shows.
    [[ -n "$show" ]] || return 0
    [[ -z "$st" ]] || crown=""
    printf '%s%s ?' "$crown" "$show"
    return 0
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
  return 0
}
