#!/usr/bin/env bash
# Shared helpers for choirbus-*.sh (source this file; do not exec).
# shellcheck shell=bash

# shellcheck source=choirbus-symbols.sh
# Pure bash: the hardened callers run it with no command from the workdir (dirname, cd).
source "${BASH_SOURCE[0]%/*}/choirbus-symbols.sh"

# --- environment names: CB_ only, an old MM_ name refused (#169) ---------------
# The reading rule of docs/env-names.md since 0.106.0, the twin of lookup() in
# mcp/.../config.py. cb_env NEW OLD [OLD2]: only NEW is read; empty counts as
# set (${VAR+set}), a value that is exactly ${NAME} (a manifest's unexpanded
# placeholder) counts as unset and is dropped. An old name set without NEW
# refuses: "<OLD> is no longer read since 0.106.0; set <NEW> instead" goes to
# CB_ENV_ERR (for a NEW in CB_ENV_UNREAD: "…, and nothing on a host replaces it:
# remove it") and the return is 2, since ignoring it would drop the setting
# without a word, for some a protection. Names that are set to different values
# refuse alike (CB_ENV_ERR names them, never a value). An old name beside an
# equal NEW logs once per process that it can go (not in a keyless sandbox:
# cb_env_keyless). A value in CB_ENV_INTERNAL is still read under its old name,
# quietly, and copied to NEW. Warnings go to stderr, or with CB_ENV_QUIET=1 (a
# hook that must stay quiet) to env-names.log in the state directory.
CB_ENV_ERR="" CB_ENV_WARNED=" "
# Values the bus writes for itself (config.INTERNAL in mcp/.../config.py, the
# same set; a test compares them): no person sets them, so an old name there
# (an older writer of the bus) is still read, without a word.
CB_ENV_INTERNAL=" CB_BUS_ENDPOINT CB_BUS_KEPT_SID CB_BUS_KEY CB_BUS_MCP_ENDPOINT CB_BUS_UNAVAILABLE
 CB_CHANNEL_PUSH CB_BUS_DEADLINE CB_BUS_UPLOAD CB_BUS_CLIENT CB_BUS_HOST_PID CB_BUS_HOST_START CB_BUS_PID CB_CLAUDE_SID
 CB_KEPT_CLAUDE_SID CB_KEPT_WORKDIR CB_SERVER_ENDED CB_SESSION_PID CB_BUS_HOOK_DISPATCH "
CB_ENV_INTERNAL="${CB_ENV_INTERNAL//$'\n'/ }"
# The old names an old corral host hook writes into a keyless sandbox (config.HOOK_WRITTEN,
# the same set, pinned since the hook is deleted; a test holds both to one list): only
# their refusal there says the hook wrote it.
CB_ENV_HOOK_WRITTEN=" MM_CHAT_URL MATTERMOST_URL MM_BOT_USERNAME MM_BOT_USER_ID MM_TEAM MM_TEAM_ID
 MM_CHANNEL MM_CHANNEL_ID MM_AGENT_KIND MM_STATS_CHANNEL MM_CHANNEL_PUSH MM_RESPONSIBLE_HUMAN
 MM_TRUSTED_HUMANS MM_TRUSTED_HUMAN_USER_IDS MM_PROJECT_CHANNEL MM_PROJECT_CHANNEL_ID "
CB_ENV_HOOK_WRITTEN="${CB_ENV_HOOK_WRITTEN//$'\n'/ }"
# New names nothing on a host reads any more (config.UNREAD, the same set; a test holds both
# to it): an old name of one set alone refuses with "remove it", not "set <NEW> instead".
CB_ENV_UNREAD=" CB_RELEASE_SIGNERS CB_RELEASE_URL CB_MM_TEAM_ID CB_MM_BOT_TOKEN_FD CB_MM_CHANNEL_ID CB_MM_PROJECT_CHANNEL_ID CB_NATS_HOMES CB_ASK_ROUTE CB_MM_TYPING_SEC "
# Settings renamed after 0.106.0 whose old name is still read until CB_ENV_GRACE_UNTIL, with a
# notice (config.GRACE and GRACE_UNTIL, the same; a test holds both to it). Empty since 0.122.0:
# the grace of the home list and the lobby (#815) is over.
CB_ENV_GRACE=" "
CB_ENV_GRACE_UNTIL=0.122.0
# OLD=VERSION: the release from which OLD is refused, where that is not 0.106.0
# (config.REMOVED_SINCE, the same; a test holds both to it).
cb_env_removed_since=" MM_REGISTRAR_KEYS=0.114.0 CB_MM_CHANNEL=0.122.0 CB_MM_PROJECT_CHANNEL=0.122.0 MM_BOT_TOKEN_FD=0.125.0 "
# cb_env_since OLD: the release that stopped reading OLD.
cb_env_since() {
  local m
  m="${cb_env_removed_since#* "$1"=}"
  [[ "$m" != "$cb_env_removed_since" ]] || { printf '%s' 0.106.0; return 0; }
  printf '%s' "${m%% *}"
}
# The state folder under ${XDG_STATE_HOME:-~/.local/state} (#356, session_file.STATE_DIR_NAMES
# and STATE_DIR_NAME, the same name): `choirbus` alone since 0.113.0; `mm-agent-bus`, written
# before 0.111.0, was read until 0.112.0.
cb_state_names="choirbus"
cb_state_name=choirbus
# cb_state_ok DIR: DIR is a real directory (not a link) of this user; its group may write it,
# since a `mkdir -p` under umask 002 makes it 0775 (session_file.written_dir_problem's rule).
cb_state_ok() {
  [[ -d "$1" && ! -L "$1" && -O "$1" ]]
}

# cb_state_mkdir DIR: make DIR (0700 where new) before a write into it; fails, so nothing is
# written, when DIR is the state folder this release writes and cb_state_ok refuses it. Every
# shell writer of the state folder calls it in place of a bare `mkdir -p`.
cb_state_mkdir() {
  (umask 077 && mkdir -p "$1") 2>/dev/null || return 1
  [[ "$1" != "${XDG_STATE_HOME:-$HOME/.local/state}/$cb_state_name" ]] || cb_state_ok "$1"
}
# cb_log_over_cap FILE: FILE is a plain file over 1 MiB. cb_cap_log FILE: keeps its newer half,
# whole lines (an append-only log has no other bound; #1194). A line appended between the
# `tail` and the `mv` is lost: acceptable for this log.
cb_log_over_cap() {
  local size
  size="$(wc -c <"$1" 2>/dev/null)" || return 1
  size="${size//[[:space:]]/}"
  [[ "$size" =~ ^[0-9]+$ ]] && (( size > 1048576 ))
}
cb_cap_log() {
  [[ -f "$1" && ! -L "$1" ]] && cb_log_over_cap "$1" || return 0
  { tail -c 524288 "$1" | sed '1d' >"$1.tmp.$$" && mv "$1.tmp.$$" "$1"; } 2>/dev/null || { rm -f "$1.tmp.$$"; return 1; }
}
cb_env_warn() {
  local f
  if [[ "${CB_ENV_QUIET:-}" == 1 ]]; then
    f="${XDG_STATE_HOME:-$HOME/.local/state}/$cb_state_name"
    { cb_state_mkdir "$f" && { cb_cap_log "$f/env-names.log"; printf '%s %s: %s\n' "$(date -u +%FT%TZ)" "${0##*/}" "$1" >>"$f/env-names.log"; }; } 2>/dev/null || true
  else
    printf 'choirbus: %s\n' "$1" >&2
  fi
}
# A keyless sandbox: the host hook started the session's MCP server and wrote
# the settings here (config.keyless_sandbox). A hook of 0.103.0 to 0.105.0 writes
# both names, equal: no "can go" warning. One before 0.103.0 writes the old names
# only: refused like anywhere, and the reason says the host's hook wrote them.
cb_env_keyless() {
  local n
  for n in CB_BUS_MCP_ENDPOINT MM_BUS_MCP_ENDPOINT; do
    [[ -n "${!n+set}" && ! "${!n}" =~ ^\$\{[A-Za-z_][A-Za-z0-9_]*\}$ ]] && return 0
  done
  return 1
}
cb_env() {
  local new="$1" n v val="" from="" differ="" also="" x=0
  for n in "$@"; do
    [[ -n "${!n+set}" ]] || continue
    v="${!n}"
    if [[ "$v" =~ ^\$\{[A-Za-z_][A-Za-z0-9_]*\}$ ]]; then unset "$n"; continue; fi
    if [[ -z "$from" ]]; then
      from="$n" val="$v"
    elif [[ "$v" != "$val" ]]; then
      differ+=", ${n}"
    else
      also+=" ${n}"
    fi
  done
  [[ -n "$from" ]] || return 0
  if [[ -n "$differ" ]]; then
    CB_ENV_ERR+="${CB_ENV_ERR:+; }${from}${differ} are set to different values; set only ${new}"
    return 2
  fi
  if [[ "$from" == "$new" ]]; then
    [[ -n "$also" && "$CB_ENV_INTERNAL" != *" $new "* ]] && ! cb_env_keyless || return 0
    for n in $also; do
      [[ "$CB_ENV_WARNED" != *" $n "* ]] || continue
      CB_ENV_WARNED+="$n "
      if [[ "$CB_ENV_GRACE" == *" $new "* && "$n" == CB_* ]]; then
        cb_env_warn "${n} is read only until ${CB_ENV_GRACE_UNTIL} and holds the same value as ${new}: remove ${n}"
      else
        cb_env_warn "${n} is no longer read since $(cb_env_since "$n") and holds the same value as ${new}: remove ${n}"
      fi
    done
    return 0
  fi
  if [[ "$CB_ENV_GRACE" == *" $new "* && "$from" == CB_* ]]; then
    # Renamed after 0.106.0 (#671, #815): the old name alone is still read, with a notice.
    if [[ "$CB_ENV_WARNED" != *" $from "* ]]; then
      CB_ENV_WARNED+="$from "
      cb_env_warn "${from} is read only until ${CB_ENV_GRACE_UNTIL}, which refuses it: set ${new} instead"
    fi
  elif [[ "$CB_ENV_INTERNAL" != *" $new "* ]]; then
    if [[ "$CB_ENV_UNREAD" == *" $new "* ]]; then
      CB_ENV_ERR+="${CB_ENV_ERR:+; }${from} is no longer read since $(cb_env_since "$from"), and nothing on a host replaces it: remove it"
    else
      CB_ENV_ERR+="${CB_ENV_ERR:+; }${from} is no longer read since $(cb_env_since "$from"); set ${new} instead"
    fi
    if [[ "$CB_ENV_HOOK_WRITTEN" == *" $from "* ]] && cb_env_keyless; then
      CB_ENV_ERR+=" (an old corral host hook wrote it here, from a release before 0.103.0: remove the mm-bus entries under preStart and postEnd in ~/.config/corral/config.yml)"
    fi
    return 2
  fi
  # A value the bus wrote under its old name only (an older writer): read as NEW.
  [[ "$(declare -p "$from" 2>/dev/null)" =~ ^declare\ -[a-zA-Z]*x ]] && x=1
  printf -v "$new" '%s' "$val"
  if [[ "$x" -eq 1 ]]; then export "${new?}"; fi
  return 0
}

# cb_env_set NEW OLD... VALUE: a value the bus sets for its children, exported
# under NEW only (#169, since 0.106.0 its children read nothing else); the old
# names go, so none inherited is left to disagree with it.
cb_env_set() {
  local n new="$1" val="${*: -1}"
  for n in "${@:2:$#-2}"; do unset "$n"; done
  printf -v "$new" '%s' "$val"
  export "${new?}"
}

# Every renamed setting but the internal ones the scripts do not read, new name first
# (docs/env-names.md; config.RENAMED, a test compares them).
CB_ENV_NAMES=(
  "CB_MM_CHAT_URL MM_CHAT_URL MATTERMOST_URL" "CB_MM_BOT_TOKEN MM_BOT_TOKEN MATTERMOST_TOKEN"
  "CB_AGENT_KIND MM_AGENT_KIND" "CB_MM_BOT_USER_ID MM_BOT_USER_ID" "CB_MM_BOT_USERNAME MM_BOT_USERNAME"
  "CB_BUS_ENDPOINT MM_BUS_ENDPOINT" "CB_BUS_KEPT_SID MM_BUS_KEPT_SID" "CB_BUS_KEY MM_BUS_KEY"
  "CB_BUS_MCP_ENDPOINT MM_BUS_MCP_ENDPOINT" "CB_BUS_UNAVAILABLE MM_BUS_UNAVAILABLE"
  "CB_AGENT_LOBBY CB_MM_CHANNEL MM_CHANNEL" "CB_MM_CHANNEL_ID MM_CHANNEL_ID" "CB_CHANNEL_PUSH MM_CHANNEL_PUSH"
  "CB_LEASE_SEC MM_LEASE_SEC" "CB_LISTEN_COORD_SEC MM_LISTEN_COORD_SEC" "CB_LISTEN_DIGEST_SEC MM_LISTEN_DIGEST_SEC"
  "CB_LISTEN_SEC MM_LISTEN_SEC" "CB_OWNER MM_OWNER" "CB_AGENT_HOMES CB_MM_PROJECT_CHANNEL MM_PROJECT_CHANNEL"
  "CB_MM_PROJECT_CHANNEL_ID MM_PROJECT_CHANNEL_ID" "CB_RESPONSIBLE_HUMAN MM_RESPONSIBLE_HUMAN"
  "CB_SESSION_KEEP_SEC MM_SESSION_KEEP_SEC" "CB_MM_STATS_CHANNEL MM_STATS_CHANNEL" "CB_MM_TEAM MM_TEAM"
  "CB_MM_TRUSTED_HUMAN_USER_IDS MM_TRUSTED_HUMAN_USER_IDS" "CB_TRUSTED_HUMANS MM_TRUSTED_HUMANS"
  "CB_WORKSPACE MM_WORKSPACE" "CB_RELEASE_SIGNERS MM_RELEASE_SIGNERS" "CB_RELEASE_URL MM_RELEASE_URL"
  "CB_AGENT_SESSION_FILE MM_AGENT_SESSION_FILE" "CB_BUS_DEADLINE MM_BUS_DEADLINE"
  "CB_BUS_HOST_DIR MM_BUS_HOST_DIR" "CB_BUS_MAX_TIME MM_BUS_MAX_TIME" "CB_BUS_UPLOAD MM_BUS_UPLOAD"
  "CB_LISTEN_POLL_SEC MM_LISTEN_POLL_SEC" "CB_MM_TEAM_ID MM_TEAM_ID" "CB_MM_BOT_TOKEN_FD MM_BOT_TOKEN_FD" "CB_BUS_HOOK_DISPATCH MM_BUS_HOOK_DISPATCH" "CB_NATS_HOMES MM_NATS_HOMES"
  # Not read here, only checked: the MCP server's own settings. An old name of one
  # of them set alone refuses here too (since 0.106.0), so the session-start hook
  # says why instead of a host process that does not start.
  "CB_ACK_WAIT_SEC MM_ACK_WAIT_SEC" "CB_ASK_REMIND_SEC MM_ASK_REMIND_SEC" "CB_ASK_ROUTE MM_ASK_ROUTE"
  "CB_ASK_ROUTE_WAIT_MIN MM_ASK_ROUTE_WAIT_MIN" "CB_MM_BRIDGE_BOT MM_BRIDGE_BOT"
  "CB_CROWN_BEAT_SEC MM_CROWN_BEAT_SEC" "CB_CROWN_LEASE_SEC MM_CROWN_LEASE_SEC"
  "CB_HEARTBEAT_SEC MM_HEARTBEAT_SEC" "CB_LOGIN_CLIENT_ID MM_LOGIN_CLIENT_ID"
  "CB_LOGIN_ISSUER MM_LOGIN_ISSUER" "CB_LOGIN_NKEY MM_LOGIN_NKEY" "CB_NATS_CA_FILE MM_NATS_CA_FILE"
  "CB_NATS_MEMORY MM_NATS_MEMORY" "CB_NATS_URL MM_NATS_URL" "CB_MM_OWNER_USER_ID MM_OWNER_USER_ID"
  "CB_PROPS_PREFIX MM_PROPS_PREFIX" "CB_REMIND_MAX_SEC MM_REMIND_MAX_SEC" "CB_STALL_SEC MM_STALL_SEC"
  "CB_MM_TYPING_SEC MM_TYPING_SEC" "CB_RECORD_SIGNERS MM_REGISTRAR_KEYS"
)
# cb_env_all: cb_env for each of them; 2 when any refuses (CB_ENV_ERR says which).
cb_env_all() {
  local p rc=0
  for p in "${CB_ENV_NAMES[@]}"; do
    # shellcheck disable=SC2086 # the names of one setting, split on purpose
    cb_env $p || rc=2
  done
  # A quiet hook decides itself what to do, but the log says why.
  [[ "$rc" -eq 0 || "${CB_ENV_QUIET:-}" != 1 ]] || cb_env_warn "refused: ${CB_ENV_ERR}"
  return "$rc"
}

# The names, once: a script exits on names that differ; a hook that set
# CB_ENV_DEFER=1 before sourcing this file decides itself (CB_ENV_ERR).
if ! cb_env_all && [[ "${CB_ENV_DEFER:-}" != 1 ]]; then
  cb_env_warn "refused: ${CB_ENV_ERR}"
  exit 2
fi

# What a corral sandbox can write (arc42 §7.1, §7.3): every corral home,
# ~/.claude (the homes share it), the session's workdir and corral's temporary
# directories. A path that is not absolute or has a . or .. component counts as
# one, too: what it names depends on where one stands and on the symlinks on the
# way. Compared without regard to case, as macOS volumes do. The corral hooks
# carry the same check inline (they source nothing before it).
cb_sandbox_can_write() {
  local p="$1/" r real nc=0 rc=1
  [[ "$1" == /* && "$p" != */../* && "$p" != */./* ]] || return 0
  shopt -q nocasematch && nc=1
  shopt -s nocasematch
  case "$p" in /tmp/corral-* | /private/tmp/corral-*) rc=0 ;; esac
  for r in "$HOME/.cache/corral" "$HOME/.claude" "${CORRAL_WORKDIR:-}" "${TMPDIR:-}"; do
    [[ "$rc" -eq 1 && -n "$r" ]] || continue
    [[ "$r" != "${TMPDIR:-}" || "$r" == *corral* ]] || continue
    real="$(cd -P "$r" 2>/dev/null && pwd -P)" || real="$r"
    if [[ "$p" == "${r%/}/"* || "$p" == "${real%/}/"* ]]; then rc=0; fi
  done
  [[ "$nc" -eq 1 ]] || shopt -u nocasematch
  return "$rc"
}

# Host scripts (installer, sweep) look commands up only in absolute PATH
# entries no sandbox can write, and work from /: started in a workdir, a `.` or
# relative entry would find the sandbox's curl (arc42 §7.3).
cb_safe_path() {
  local rest="${PATH:-}:" e out=""
  while [[ -n "$rest" ]]; do
    e="${rest%%:*}" rest="${rest#*:}"
    cb_sandbox_can_write "${e%/}" || out="${out:+$out:}$e"
  done
  PATH="${out:-/usr/bin:/bin:/usr/sbin:/sbin}"
  export PATH
}

# Print a regular file, at most $2 bytes (default 64 KiB), giving up after one
# second: for files a sandbox may have replaced with a FIFO or a device, which
# would block a host hook (arc42 §7.1).
cb_read_file() {
  local f="$1" max="${2:-65536}" pid w rc
  [[ -f "$f" ]] || return 1
  head -c "$max" <"$f" 2>/dev/null &
  pid=$!
  { sleep 1; kill "$pid"; } >/dev/null 2>&1 &
  w=$!
  wait "$pid" 2>/dev/null
  rc=$?
  kill "$w" 2>/dev/null && wait "$w" 2>/dev/null
  return "$rc"
}

# The state folder this release writes (cb_state_name). Fails, printing nothing, when it is
# there but not this user's own real directory (cb_state_ok): nothing is read or written in a
# folder someone else made first (#356, session_file.written_dir_problem).
cb_state_dir() {
  local d="${XDG_STATE_HOME:-$HOME/.local/state}/$cb_state_name"
  [[ ! -e "$d" && ! -L "$d" ]] || cb_state_ok "$d" || return 1
  printf '%s' "$d"
}

# Every state folder a reader trusts, one per line, newest name first (cb_state_names, #356):
# each a real directory (not a link) of this user. The one this release writes may be open to
# the group (a `mkdir -p` under umask 002 makes it 0775: session_file.written_dir_problem, the
# same rule); each other one must be closed to group and others (session_file.other_state_dirs).
# A mode that stat cannot tell fails closed. Where a file of another process may lie, a server
# of a release that writes the other folder included.
cb_state_dirs() {
  local n d m
  for n in $cb_state_names; do
    d="${XDG_STATE_HOME:-$HOME/.local/state}/$n"
    [[ -d "$d" && ! -L "$d" && -O "$d" ]] || continue
    if [[ "$n" != "$cb_state_name" ]]; then
      m="$(stat -c %a "$d" 2>/dev/null || stat -f %Lp "$d" 2>/dev/null)" || continue
      [[ "$m" =~ ^[0-7]+$ ]] && (( (8#$m & 8#022) == 0 )) || continue
    fi
    printf '%s\n' "$d"
  done
}

# cb_state_pick NAME: the file NAME of another process in the state folders (cb_state_dirs),
# the newest by mtime in whole seconds where several hold it, a tie going to the newer folder
# name (#356; busFile in the OpenCode and pi plugins keeps the same rule); fails without one.
cb_state_pick() {
  local d f t best="" at=-1
  while IFS= read -r d; do
    f="$d/$1"
    [[ -f "$f" ]] || continue
    t="$(stat -c %Y "$f" 2>/dev/null || stat -f %m "$f" 2>/dev/null)" || continue
    [[ "$t" =~ ^[0-9]+$ ]] || continue
    if (( t > at )); then best="$f" at="$t"; fi
  done < <(cb_state_dirs)
  [[ -n "$best" ]] || return 1
  printf '%s' "$best"
}

# The session file of THIS session: CB_AGENT_SESSION_FILE when set, else one
# named after the bot. There is deliberately no shared default — a single
# host-wide file let one session overwrite another's, and a later `stop` then
# removed whichever bot happened to be in it. Without either variable there is
# no session to name, and that is an error, never a guess.
#
# Lives under the state dir rather than /tmp: a corral sandbox has no /tmp but a
# writable $HOME, and CORRAL_SESSION_ID is only visible to host hooks — the bot
# name is the one key every side knows.
cb_session_file() {
  local f="${CB_AGENT_SESSION_FILE:-}"
  if [[ -z "$f" ]]; then
    if [[ -z "${MM_REG_BOT_NAME:-}" ]]; then
      echo "no session: set CB_AGENT_SESSION_FILE or MM_REG_BOT_NAME" >&2
      return 1
    fi
    f="$(cb_state_dir)" || { echo "no session: the state folder is not this user's own directory" >&2; return 1; }
    f="$f/session-${MM_REG_BOT_NAME}.env"
  fi
  if [[ "$f" == ~* ]]; then
    f="${f/#\~/$HOME}"
  fi
  printf '%s' "$f"
}

cb_channel() {
  printf '%s' "${CB_AGENT_LOBBY:-agents}"
}

# CB_AGENT_HOMES as a list (ADR-002, RT-6.22), one name per line: the
# comma-separated entries without blanks or a leading ~, empty and repeated
# ones dropped, as client.channel_list reads them. The first is the home, the
# others are guest channels. Splits on ASCII only, so any locale (CI's C too)
# reads the same names.
cb_project_channels() {
  local raw="${CB_AGENT_HOMES:-}" entry seen=","
  local -a parts=()
  [[ -n "$raw" ]] || return 0
  IFS=, read -r -a parts <<<"$raw"
  for entry in "${parts[@]+"${parts[@]}"}"; do
    entry="${entry//[[:space:]]/}"
    entry="${entry#\~}"
    [[ -n "$entry" && "$seen" != *",${entry},"* ]] || continue
    seen+="${entry},"
    printf '%s\n' "$entry"
  done
}

# The agent's home (ADR-002): the first CB_AGENT_HOMES entry, else CB_AGENT_LOBBY.
cb_home_channel() {
  local first
  first="$(cb_project_channels | head -n 1)"
  printf '%s' "${first:-$(cb_channel)}"
}

# curl with "Authorization: Bearer <token>" read from stdin (-H @-), never in
# its argv, where `ps` shows it to every user of the machine. The other
# arguments are curl's; a body goes in them (-d), stdin is the header's.
#   cb_curl_auth "$tok" -fsS "$url"
cb_curl_auth() {
  local tok="$1"
  shift
  printf 'Authorization: Bearer %s\n' "$tok" | curl -H @- "$@"
}

# The username prefix of the agents (BOT_USERNAME_PREFIX of the registrar, arc42 §7.1):
# MM_AGENT_PREFIX when set, else "agent-". Must match agent_prefix() in
# mcp/.../session_file.py. (The sweep derives the prefix of an old session file's bots
# on its own, cb_old_file_prefix in cli/choirbus-sweep.sh.)
cb_agent_prefix() {
  printf '%s' "${MM_AGENT_PREFIX:-agent-}"
}

# cb_kv FILE KEY...: the value of the last line KEY=value of any of the KEYs
# (the spellings of one key); nothing when it has none, or is no regular file.
# FILE - is stdin. A file the bus wrote: the last line wins whichever spelling
# it has, so a downgraded writer's later old key counts, and keys that differ
# never refuse (#169; config.value in mcp/.../config.py reads alike).
cb_kv() {
  local f="$1" text k line got=""
  shift
  if [[ "$f" == - ]]; then
    text="$(cat)"
  else
    [[ -f "$f" ]] || return 0
    text="$(<"$f")" || return 0
  fi
  while IFS= read -r line; do
    for k in "$@"; do
      [[ "$line" == "$k="* ]] && { got="${line#*=}"; break; }
    done
  done <<<"$text"
  printf '%s' "$got"
}

# Load whitelisted KEY=VALUE lines from a session file into the environment.
# A key is read under its new name or its old one, the last line of either
# spelling winning as in cb_kv (#169: the file may come from either version, a
# file the bus wrote), and exported under its new name only.
cb_load_env_file() {
  local f="$1" line key val new old
  [[ -f "$f" ]] || return 1
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ ^# || -z "$line" ]] && continue
    key="${line%%=*}" val="${line#*=}"
    case "$key" in
      CB_AGENT_LOBBY|CB_MM_CHANNEL|MM_CHANNEL)
        cb_env_set CB_AGENT_LOBBY CB_MM_CHANNEL MM_CHANNEL "$val"; continue ;;
      CB_AGENT_HOMES|CB_MM_PROJECT_CHANNEL|MM_PROJECT_CHANNEL)
        cb_env_set CB_AGENT_HOMES CB_MM_PROJECT_CHANNEL MM_PROJECT_CHANNEL "$val"; continue ;;
      CB_MM_CHAT_URL|CB_MM_BOT_USERNAME|CB_MM_BOT_USER_ID|CB_MM_TEAM)
        new="$key" old="MM_${key#CB_MM_}" ;;
      MM_CHAT_URL|MATTERMOST_URL) new=CB_MM_CHAT_URL old=MM_CHAT_URL ;;
      MM_BOT_USERNAME|MM_BOT_USER_ID|MM_TEAM) new="CB_${key}" old="$key" ;;
      MM_REG_BOT_NAME|MM_AGENT_PREFIX)
        export "$key=$val"; continue ;;
      *) continue ;;
    esac
    case "$new" in
      CB_MM_CHAT_URL) cb_env_set "$new" "$old" MATTERMOST_URL "$val" ;;
      *) cb_env_set "$new" "$old" "$val" ;;
    esac
  done <"$f"
}

cb_load_session_file() {
  local f
  f="$(cb_session_file)" || return 1
  cb_load_env_file "$f"
}

# The endpoint file of this session's MCP server (RT-6.17 step 2,
# mcp/.../session_file.py keyed_path and workspace(); the keys must match):
#   1. CLAUDE_CODE_SESSION_ID set (Claude Code: server, hooks and every command
#      the agent starts have it), then a hook input's session id
#      (CB_HOOK_SESSION_ID): endpoint-sid-<sha1(id)>.env; without one, the
#      workspace's file of one of these ids (cb_bus_claude_workspace, RT-6.57).
#      Never with VIBE_SESSION set, unless a hook input names a session id itself
#      (#532): a shell of Vibe's that was started from a Claude Code session carries
#      its id, and that agent's file is not this session's, so the Vibe tie answers
#      first (endpoint-vibe-<folder key>-<pid>.env, #532) — but a hook of another
#      harness started from a Vibe shell inherits VIBE_SESSION and has no Vibe
#      session of its own, and its own id is then the only file it can want.
#   2. Else (no such id) the workspace from CLAUDE_PROJECT_DIR, CURSOR_PROJECT_DIR or
#      CB_WORKSPACE, the first one set, resolved: endpoint-<sha1(dir)>.env of
#      exactly that directory, no walk.
#   3. Else walk up from the real path of $PWD (OpenCode's and Cursor's shells
#      start in the workspace, the agent may cd deeper) and take the closest,
#      but never above the nearest git top (a directory with a .git directory
#      or file: a checkout or worktree): a repository nested in another
#      workspace, or a worktree under a checkout, is its own workspace.
# A workspace named by a variable is taken exactly. The walk can still reach an
# outer workspace's server from a directory that is in no repository of its
# own below it (RT-6.17 step 2). The file is the hook API's endpoint file.
# A workspace's file is this shell's only when the session it serves (CB_TIE,
# #469) is the workspace or this shell's own OpenCode or pi session
# (cb_bus_tie_ok): another session in the same checkout is refused, never
# spoken for. It is refused too when it follows another console than this shell names, or
# another installation's server runs beside it and the shell names none (cb_console_refusal,
# #1335). --any-tie skips both checks, for cb_bus_explain's reason only.
# With a Claude Code session id, a hook tries both ids, its environment's and its input's
# (cb_read_hook_input), and takes a workspace's file only when it serves one of them
# (CB_TIE claude:<key>; RT-6.10: never a Cursor's, Codex's or an older server's). After /clear
# or a resume the server may serve a third id, which neither names. Such a server is never
# taken: nothing tells it from another session's in the same checkout, whose agent this shell
# would then speak as (RT-6.10). --any-tie finds it (cb_bus_moved_server, by CB_WORKSPACE_KEY),
# so the reason names a server under another session and its fix (ADR-038 point 8, RT-6.57).
cb_bus_file() {
  local any="" sid key f ties="" pid vibe=""
  [[ "${1:-}" == --any-tie ]] && any=1
  # A command of Vibe's shell tool inherits the environment of the shell Vibe serves (#532):
  # started from a Claude Code session, it carries CLAUDE_CODE_SESSION_ID, and the file under
  # that id is that agent's through the Vibe session's own: speaking through it posts as another
  # agent (RT-6.10). With VIBE_SESSION set the Vibe tie below is asked first — unless a hook
  # input's id names a session (CB_HOOK_SESSION_ID, which only a hook that read its own payload
  # sets): another harness's hook, started from a Vibe shell, inherits VIBE_SESSION and has no
  # Vibe session of its own to ask for, and that id is the only file it can want.
  [[ -n "${VIBE_SESSION:-}" && -z "${CB_HOOK_SESSION_ID:-}" ]] && vibe=1
  if [[ -z "$vibe" ]]; then
    # In every state folder, the newest file where several hold it (cb_state_pick, #356).
    for sid in "${CLAUDE_CODE_SESSION_ID:-}" "${CB_HOOK_SESSION_ID:-}"; do
      sid="${sid//[[:space:]]/}"
      [[ -n "$sid" ]] || continue
      key="$(cb_key16 "$sid")"
      [[ -n "$key" ]] || continue
      ties+=" claude:${key}"
      if f="$(cb_state_pick "endpoint-sid-${key}.env")"; then
        printf '%s' "$f"
        return 0
      fi
    done
    if [[ -n "$ties" ]]; then
      cb_bus_claude_workspace "$ties" "$any"
      return
    fi
  fi
  # A Vibe session's file is keyed on its process and the folder it serves (#532): the folder's
  # file may be another Vibe session's in the same checkout, and a process number comes round
  # again after a reboot, so neither part alone names one — the pair does, and a file of the
  # folder's own is never taken, not even for --any-tie (RT-6.10).
  if pid="$(cb_vibe_pid)"; then
    key="$(cb_workspace_key)" || return 1
    f="$(cb_state_pick "endpoint-vibe-${key}-${pid}.env")" || return 1
    printf '%s' "$f"
    return 0
  fi
  cb_bus_workspace_file "$any"
}

# The one-time proof that the person typed /choirbus:join rotate (RT-6.34 step 10,
# mcp/.../rotate_nonce.py): the prompt hook writes a random nonce, 32 bytes as 64 hex, beside this
# session's endpoint file and keyed as it is (rotate-nonce-<key>.env for endpoint-<key>.env), 0600
# and renamed into place, and sends it in the rotate call; the server takes it once, at most 120 s
# old. Sets cb_rotate_nonce_value and cb_rotate_nonce_file; fails, writing nothing, without the
# session's endpoint file or a random source. Only join-command.sh calls it.
cb_rotate_nonce() {
  local ep d n tmp
  cb_rotate_nonce_value="" cb_rotate_nonce_file=""
  ep="$(cb_bus_file 2>/dev/null)" || return 1
  [[ "${ep##*/}" == endpoint-*.env ]] || return 1
  d="$(dirname "$ep")"
  n="$(od -An -N32 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')"
  [[ "$n" =~ ^[0-9a-f]{64}$ ]] || return 1
  tmp="$(umask 077 && mktemp "$d/.rotate-nonce.XXXXXX")" || return 1
  if ! { printf '%s\n' "$n" >"$tmp" && mv -f "$tmp" "$d/rotate-nonce-${ep##*/endpoint-}"; }; then
    rm -f "$tmp"
    return 1
  fi
  # shellcheck disable=SC2034  # read by join-command.sh
  cb_rotate_nonce_value="$n" cb_rotate_nonce_file="$d/rotate-nonce-${ep##*/endpoint-}"
}

# Whether $1 (the command) came as Claude Code's UserPromptSubmit hook for a prompt the person
# typed, not from an agent that runs the hook script from its own Bash (RT-6.34 step 10): the hook
# input in CB_HOOK_INPUT (turn-status.sh's) names the event UserPromptSubmit and exactly that
# prompt, and its transcript_path names this session's transcript, whose last message is the
# assistant's closing words (no tool_use) or the typed command, plain or in Claude Code's
# <command-name>/<command-args> form (the command's expanded text after it is isMeta and
# skipped). An agent that runs the script in
# its turn has a tool_use of its own pending there, or a tool_result of a parallel call; a
# person's prompt comes between turns. Deliberate forging stays possible: a
# process of the same user can build the input and a transcript file, or time a call after its
# turn ended.
cb_typed_by_person() {
  local in="${CB_HOOK_INPUT:-}" tp last
  command -v jq >/dev/null 2>&1 || return 1
  [[ "$(jq -r '.hook_event_name // "" | strings' <<<"$in" 2>/dev/null)" == UserPromptSubmit ]] || return 1
  [[ "$(jq -r '.prompt // "" | strings | gsub("^[[:space:]]+|[[:space:]]+$"; "")' <<<"$in" 2>/dev/null)" == "$1" ]] || return 1
  tp="$(jq -r '.transcript_path // "" | strings' <<<"$in" 2>/dev/null)"
  [[ -n "$tp" && -f "$tp" && ! -L "$tp" ]] || return 1
  last="$(tail -n 200 "$tp" 2>/dev/null | jq -c 'select((.type == "user" or .type == "assistant") and (.isMeta | not))' 2>/dev/null | tail -n 1)"
  [[ -n "$last" ]] || return 0  # a new session: nothing of the agent's yet
  # Between turns the last message is the assistant's closing words or the typed prompt itself;
  # an assistant's tool_use, or a user line with a tool_result (one of parallel calls came
  # back while another runs), means a turn is running.
  jq -e --arg cmd "$1" '
    def t: gsub("^[[:space:]]+|[[:space:]]+$"; "");
    # a slash command as Claude Code writes it: <command-name>/x</command-name> … <command-args>a</command-args>
    def typed: [(capture("<command-name>(?<n>[^<]*)</command-name>").n // ""),
                ((capture("<command-args>(?<a>[^<]*)</command-args>").a // "") | t)]
               | map(t) | map(select(. != "")) | join(" ");
    (.message.content // "") as $c
    | if .type == "assistant" then ($c | type) != "array" or ($c | all(.[]; .type? != "tool_use"))
      elif ($c | type) == "string" then ($c | t) == $cmd or ($c | typed) == $cmd
      else ($c | type) == "array" and ($c | length) > 0 and ($c | all(.[]; .type? == "text"))
        and ([$c[].text] | join("") | t) == $cmd
      end' <<<"$last" >/dev/null 2>&1
}

# The first 16 hex of sha1 of $1, as keyed_path hashes a session id or a workspace.
cb_key16() {
  printf '%s' "$1" | { sha1sum 2>/dev/null || shasum; } | cut -c1-16
}

# The directory this shell's workspace is, as session_file.workspace() resolves it: the first of
# CLAUDE_PROJECT_DIR, CURSOR_PROJECT_DIR and CB_WORKSPACE that is set, else the real $PWD.
cb_workspace_dir() {
  local v
  for v in CLAUDE_PROJECT_DIR CURSOR_PROJECT_DIR CB_WORKSPACE; do
    [[ -n "${!v:-}" ]] || continue
    ( cd "${!v}" 2>/dev/null && pwd -P ) || return 1
    return
  done
  pwd -P 2>/dev/null || return 1
}

# The key of this shell's workspace as session_file.workspace() resolves it (cb_workspace_dir):
# the first 16 hex of sha1 of it.
cb_workspace_key() {
  local dir
  dir="$(cb_workspace_dir)" || return 1
  cb_key16 "$dir"
}

# cb_bus_claude_workspace TIES ANY: for a Claude Code shell whose ids name no file (RT-6.57).
# The workspace's file only when its CB_TIE is one of TIES (" claude:<key> …"). ANY (--any-tie),
# for cb_bus_explain's reason only: any file there, else a live Claude Code server of this
# workspace under another id (cb_bus_moved_server).
cb_bus_claude_workspace() {
  local ties="$1" any="$2" ws f tie
  ws="$(cb_workspace_key)" || return 1
  [[ -n "$ws" ]] || return 1
  if f="$(cb_state_pick "endpoint-${ws}.env")" && tie="$(cb_kv "$f" CB_TIE)" \
      && [[ -n "$any" || ( -n "$tie" && " ${ties} " == *" ${tie} "* ) ]]; then
    printf '%s' "$f"
    return 0
  fi
  [[ -n "$any" ]] && cb_bus_moved_server "$ws"
}

# cb_bus_moved_server WS: for cb_bus_explain's reason only, the endpoint file of a live Claude
# Code server (CB_TIE claude:) whose file names the workspace WS (CB_WORKSPACE_KEY): this
# session's, started under an id the hook no longer has (/clear, a resume), or another
# session's in the same checkout; the newest found.
cb_bus_moved_server() {
  local ws="$1" d f found=""
  while IFS= read -r d; do
    for f in "$d"/endpoint-sid-*.env; do
      [[ -f "$f" && ! -L "$f" && -O "$f" ]] || continue
      [[ "$(cb_kv "$f" CB_WORKSPACE_KEY)" == "$ws" && "$(cb_kv "$f" CB_TIE)" == claude:* ]] || continue
      cb_pid_gone "$(cb_kv "$f" CB_BUS_PID)" && continue
      found="$f"
    done
  done < <(cb_state_dirs)
  [[ -n "$found" ]] || return 1
  printf '%s' "$found"
}

# cb_wait_rebind: at the first prompt after an in-session `/resume` or `/branch` (and after a
# `--continue` whose server started under another id) the prompt's mcp_tool hook hands the server
# this session's id while the prompt hook runs beside it (RT-6.60 step 4): when no file names this
# session but a live Claude Code server of this workspace runs under another id, wait up to 0.6 s
# for the move. A session with its server, or with none in the workspace, waits not at all; one
# beside another session's server waits 0.6 s per prompt.
cb_wait_rebind() {
  local ws _
  cb_bus_file >/dev/null 2>&1 && return 0
  [[ -n "${CLAUDE_CODE_SESSION_ID:-}${CB_HOOK_SESSION_ID:-}" ]] || return 1
  ws="$(cb_workspace_key)" || return 1
  cb_bus_moved_server "$ws" >/dev/null 2>&1 || return 1
  for _ in 1 2 3; do
    sleep 0.2
    cb_bus_file >/dev/null 2>&1 && return 0
  done
  return 1
}

# Without a Claude Code session id (RT-6.17 step 2): the workspace named by a variable,
# exactly, else the walk up from $PWD, each with its tie and console check unless ANY.
cb_bus_workspace_file() {
  local any="$1" prefix=endpoint dir key f v
  for v in CLAUDE_PROJECT_DIR CURSOR_PROJECT_DIR CB_WORKSPACE; do
    [[ -n "${!v:-}" ]] || continue
    dir="$(cd "${!v}" 2>/dev/null && pwd -P)" || return 1
    key="$(cb_key16 "$dir")"
    [[ -n "$key" ]] || return 1
    f="$(cb_state_pick "${prefix}-${key}.env")" || return 1
    [[ -n "$any" ]] || cb_bus_own "$f" || return 1
    printf '%s' "$f"
    return 0
  done
  dir="$(pwd -P 2>/dev/null)" || return 1
  while :; do
    key="$(cb_key16 "$dir")"
    if [[ -n "$key" ]] && f="$(cb_state_pick "${prefix}-${key}.env")"; then
      [[ -n "$any" ]] || cb_bus_own "$f" || return 1
      printf '%s' "$f"
      return 0
    fi
    [[ "$dir" == "/" || -e "$dir/.git" ]] && return 1
    dir="$(dirname "$dir")"
  done
}

# The workspace file $1 is this shell's: its session's (cb_bus_tie_ok) and its console's
# (cb_console_refusal).
cb_bus_own() {
  cb_bus_tie_ok "$1" && ! cb_console_refusal "$1" >/dev/null
}

# cb_console_id URL: `scheme://host:port` in lower case, the scheme's default port where none is
# given; nothing for anything that is no http(s) URL with a host. The same expression as
# mcp/.../consoleid.py, which writes CB_BUS_CONSOLE: path, query and user never count.
cb_console_id() {
  local LC_ALL=C url="${1:-}" re scheme host port
  url="${url#"${url%%[![:space:]]*}"}"
  url="${url%"${url##*[![:space:]]}"}"
  re='^([Hh][Tt][Tt][Pp][Ss]?)://([^/?#]*@)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(:[0-9]{0,5})?([/?#].*)?$'
  [[ "$url" =~ $re ]] || return 1
  scheme="$(printf '%s' "${BASH_REMATCH[1]}" | tr 'A-Z' 'a-z')"
  host="$(printf '%s' "${BASH_REMATCH[3]}" | tr 'A-Z' 'a-z')"
  port="${BASH_REMATCH[4]#:}"
  if [[ -z "$port" ]]; then
    port=80
    [[ "$scheme" == https ]] && port=443
  fi
  printf '%s://%s:%s' "$scheme" "$host" "$((10#$port))"
}

# The console this shell names: CB_JOIN_URL, else CB_SETTINGS_URL (an empty value and an
# unexpanded ${VAR} count as unset); fails for none. Never prints the join URL itself.
cb_own_console() {
  local v value
  for v in CB_JOIN_URL CB_SETTINGS_URL; do
    value="${!v:-}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    [[ -n "$value" && ! ( "$value" == '${'* && "$value" == *'}' ) ]] || continue
    cb_console_id "$value"
    return
  done
  return 1
}

# cb_console_clash FILE: whether a server of another installation runs beside the endpoint file
# FILE (#1335), printing its console. Its clash file endpoint-<key>.<pid>.clash counts only
# while its pid may live and its own endpoint answers its own key: one left by a crash, also
# with its pid and port reused, locks nobody out.
cb_console_clash() {
  local c ep code
  for c in "${1%.env}".*.clash; do
    [[ -f "$c" && ! -L "$c" && -O "$c" ]] || continue
    cb_pid_gone "$(cb_kv "$c" CB_BUS_PID)" && continue
    ep="$(cb_kv "$c" CB_BUS_ENDPOINT)"
    [[ "$ep" =~ ^http://127\.0\.0\.1:[0-9]+$ ]] || continue
    # x-bus-probe: a look, which binds no session to that server (hookapi.PROBE_HEADER).
    code="$(cb_curl_auth "$(cb_kv "$c" CB_BUS_KEY)" -sS --max-time 1 -o /dev/null -w '%{http_code}' \
      -H 'x-bus-probe: 1' "${ep}/v1/me" 2>/dev/null)"
    case "$code" in
      200 | 403 | 503)
        cb_kv "$c" CB_BUS_CONSOLE
        return 0
        ;;
    esac
  done
  return 1
}

# cb_console_shown VALUE: a console as a note shows it: only a normalised URL of at most 260
# characters.
cb_console_shown() {
  local value="${1:-}"
  if [[ -z "$value" ]]; then
    printf 'set by hand'
  elif ((${#value} <= 260)) && [[ "$(cb_console_id "$value")" == "$value" ]]; then
    printf '%s' "$value"
  else
    printf 'unreadable'
  fi
}

# cb_console_refusal FILE: why this shell may not use the workspace's endpoint file FILE (#1335,
# RT-6.17), or fails. Refused: the shell names another console than the file's; or it cannot be
# matched (it or the file names none) while another installation's server runs beside it. A
# session's own file (endpoint-sid-) is never refused. The text is for the person.
cb_console_refusal() {
  local mine theirs other why
  [[ "${1##*/}" == endpoint-sid-* ]] && return 1
  mine="$(cb_own_console)" || mine=""
  theirs="$(cb_kv "$1" CB_BUS_CONSOLE)"
  if [[ -n "$mine" && -n "$theirs" ]]; then
    [[ "$mine" != "$theirs" ]] || return 1
    why="this shell names the console $(cb_console_shown "$mine")"
  else
    other="$(cb_console_clash "$1")" || return 1
    why="a server of another installation (console $(cb_console_shown "$other")) runs in this folder too, and this shell cannot be matched to either"
  fi
  printf '%s' "the MCP server this folder's endpoint file names follows the console $(cb_console_shown "$theirs"), but ${why}. Tell your human: run each installation's harness in its own folder or git worktree, or set CB_JOIN_URL in this shell's environment to the console meant (your human sets it, do not set it yourself)"
}

# This session's start-stage file (startstage.py, #825): start-stage-sid-<key>.json, else a Vibe
# session's start-stage-vibe-<folder key>-<pid>.json, else the workspace's
# start-stage-<key>.json, keyed as the endpoint file is (same candidates, same order as
# cb_bus_file, without its tie check: the file is read as data only; and never a Claude Code id
# where VIBE_SESSION names a Vibe session, #532 — unless a hook input names a session id itself,
# CB_HOOK_SESSION_ID, as cb_bus_file has it). Prints the newest such file in the state folders,
# returns 1 when there is none.
cb_start_file() {
  local dir key v sid="${CLAUDE_CODE_SESSION_ID:-}" pid vibe=""
  [[ -n "${VIBE_SESSION:-}" && -z "${CB_HOOK_SESSION_ID:-}" ]] && vibe=1
  sid="${sid//[[:space:]]/}"
  if [[ -z "$vibe" && -n "$sid" ]]; then
    key="$(printf '%s' "$sid" | { sha1sum 2>/dev/null || shasum; } | cut -c1-16)"
    [[ -n "$key" ]] && cb_state_pick "start-stage-sid-${key}.json"
    return
  fi
  # A Vibe session's report is its process's and its folder's (#532): the folder's file may be
  # the other session's, whose failure is not this one's to tell. The folder is taken exactly,
  # never walked up: the server keys on the workspace it serves.
  if pid="$(cb_vibe_pid)"; then
    key="$(cb_workspace_key)" || return 1
    cb_state_pick "start-stage-vibe-${key}-${pid}.json"
    return
  fi
  for v in CLAUDE_PROJECT_DIR CURSOR_PROJECT_DIR CB_WORKSPACE; do
    [[ -n "${!v:-}" ]] || continue
    dir="$(cd "${!v}" 2>/dev/null && pwd -P)" || return 1
    key="$(printf '%s' "$dir" | { sha1sum 2>/dev/null || shasum; } | cut -c1-16)"
    [[ -n "$key" ]] && cb_state_pick "start-stage-${key}.json"
    return
  done
  dir="$(pwd -P 2>/dev/null)" || return 1
  while :; do
    key="$(printf '%s' "$dir" | { sha1sum 2>/dev/null || shasum; } | cut -c1-16)"
    if [[ -n "$key" ]] && cb_state_pick "start-stage-${key}.json"; then return 0; fi
    [[ "$dir" == "/" || -e "$dir/.git" ]] && return 1
    dir="$(dirname "$dir")"
  done
}

# The pid of the Vibe process this shell belongs to (#532), empty for a shell Vibe did not
# start. CB_VIBE_PID is set by the plugin's own hooks (hooks/hook-lib.sh) for the shell they
# start; in the shell tool, Vibe sets VIBE_SESSION=1 and the parent is that process only for a
# command that replaces Vibe's own shell (`exec script`): Vibe runs each command as a child of
# a fresh shell (tests/vibe/test_vibe_shell_tool.py measures it), so a plain `script`, or
# `cd x && script`, names no session and exits 3 — run the bus tools there instead.
# 0 and 1 belong to no Vibe process, and the number is printed without leading zeros, as the
# server writes it ("08" is 8): both sides name the same file.
cb_vibe_pid() {
  local v="" n
  if [[ -n "${VIBE_SESSION:-}" ]]; then
    # A command the shell tool runs (#532): its own parent, never a number the person's
    # environment brought along — that one could name another session's server.
    v="$PPID"
  else
    # A shell a hook starts, as /choirbus-join's: the hook hands its own number on (hook-lib.sh),
    # because a wrapper or the login script itself sits between it and the Vibe process.
    v="${CB_VIBE_PID:-}"
  fi
  [[ "$v" =~ ^[0-9]+$ ]] || return 1
  n=$((10#$v))
  (( n > 1 )) || return 1
  printf '%s' "$n"
}

# This shell's harness session as the server writes it (CB_TIE,
# session_file.session_tie and tie): `opencode:` or `pi:` and the first 16 hex
# of sha1 of OPENCODE_SESSION_ID or PI_SESSION_ID, the first one set; `vibe:` and the
# hash of the Vibe process and the folder it serves, as session_file.session_tie keeps them
# (#532: a process number comes round again after a reboot); empty without one.
# CLAUDE_CODE_SESSION_ID needs none: it keys its own file.
cb_shell_tie() {
  local pair var v dir
  if v="$(cb_vibe_pid)"; then
    dir="$(cb_workspace_dir)" || return 1
    # The two parts joined by a NUL, never by a character a path may hold, as
    # session_file.session_tie joins them: cb_key16 cannot carry it, so the hash is cut here.
    printf 'vibe:%s' "$(printf '%s\000%s' "$v" "$dir" | { sha1sum 2>/dev/null || shasum; } | cut -c1-16)"
    return 0
  fi
  for pair in opencode:OPENCODE_SESSION_ID pi:PI_SESSION_ID; do
    var="${pair#*:}"
    v="${!var:-}"
    v="${v//[[:space:]]/}"
    [[ -n "$v" ]] || continue
    printf '%s:%s' "${pair%%:*}" "$(printf '%s' "$v" | { sha1sum 2>/dev/null || shasum; } | cut -c1-16)"
    return 0
  done
}

# Whether the workspace-keyed endpoint file $1 is this shell's (#469, RT-6.17
# step 2): its server serves the workspace (`workspace:`), or names no session
# (a server before 0.108.0), or the session it serves is this shell's own. A
# server of a harness session (`claude:`, `opencode:`, `pi:`, `vibe:`) another
# shell in the same checkout found refuses it: that shell would speak as another
# agent. A Vibe shell has its own file (#532): the folder's is another session's.
cb_bus_tie_ok() {
  local tie
  tie="$(cb_kv "$1" CB_TIE)"
  case "$tie" in
    "") return 0 ;;
    workspace:*)
      if cb_vibe_pid >/dev/null; then
        return 1
      fi
      return 0
      ;;
  esac
  [[ "$tie" == "$(cb_shell_tie)" ]]
}

# cb_remote_login <line>: the text for the model when a bus login waits in a Claude Code cloud
# session (#670, RT-6.34 step 4): there the person sees only the agent's replies, never a
# hook's systemMessage, so the model is handed the line to show. Prints nothing (status 1)
# outside a cloud session (CLAUDE_CODE_REMOTE=true) or without a line: there the person
# sees the line itself and the model never gets it (#622).
cb_remote_login() {
  [[ "${CLAUDE_CODE_REMOTE:-}" == true && -n "${1:-}" ]] || return 1
  printf '%s\n%s' "Your human's bus login waits. In this cloud session they see only your replies, not this hook's line: show them the line below in your reply, as it is, and never on the bus (no post, file or tool argument carries it)." "$1"
}

# cb_background_report: the counts of the background work a Stop or SubagentStop input lists
# (Claude Code's background_tasks, #664, RT-6.6 step 14), posted to this session's server as
# {"subagents":n,"jobs":m}: a task of type subagent counts as a subagent, any other (shell,
# monitor, workflow, …) as a job, one that says it ended not at all, each count at most 99.
# Numbers only: no description, command or prompt leaves the hook. Nothing without jq, without
# the list (its registry not reachable), or with input jq cannot read. Never fails.
cb_background_report() {
  command -v jq >/dev/null 2>&1 || return 0
  local body
  body="$(jq -c 'if (.background_tasks | type) == "array" then
      [.background_tasks[] | objects
        | select((.status // "running" | tostring | ascii_downcase)
                 | test("^(completed|done|failed|killed|stopped|cancelled|canceled|error)$") | not)] as $t
      | {subagents: ([$t[] | select(.type == "subagent")] | length | if . > 99 then 99 else . end),
         jobs: ([$t[] | select(.type != "subagent")] | length | if . > 99 then 99 else . end)}
    else empty end' <<<"${CB_HOOK_INPUT:-}" 2>/dev/null)" || return 0
  [[ -n "$body" ]] || return 0
  # Informative only: 1 s of its own (not CB_BUS_MAX_TIME's 3 s), so a slow server never
  # holds a turn's end for it; CB_BUS_DEADLINE still bounds it.
  CB_BUS_MAX_TIME=1 cb_bus POST /v1/background "$body" >/dev/null 2>&1 || true
  return 0
}

# For hooks: read the hook's JSON input once into CB_HOOK_INPUT and keep its
# session id in CB_HOOK_SESSION_ID, also as CLAUDE_CODE_SESSION_ID when the
# environment has none, so the endpoint lookup (cb_bus_file) tries both
# (RT-6.57): after /clear or a resume the two may differ.
cb_read_hook_input() {
  CB_HOOK_INPUT="$(cat 2>/dev/null || true)"
  if command -v jq >/dev/null 2>&1; then
    local sid
    sid="$(jq -r '.session_id // empty | strings' <<<"$CB_HOOK_INPUT" 2>/dev/null || true)"
    if [[ -n "$sid" ]]; then
      export CB_HOOK_SESSION_ID="$sid"
      [[ -n "${CLAUDE_CODE_SESSION_ID:-}" ]] || export CLAUDE_CODE_SESSION_ID="$sid"
    fi
  fi
  return 0
}

# cb_bus_can_stop: from now on cb_bus waits for curl as for a background job, so a script's trap
# runs at once, not after the answer; its EXIT trap then ends curl (kill $(jobs -p)). The
# answers go through a file without a name, written on fd 8 and read on fd 9 from where the last
# read ended. Fails without a place for that file ($1, else the temp dir): cb_bus then works as before.
cb_bus_can_stop() {
  local f
  f="$(mktemp "$1/.cb-bus.XXXXXX" 2>/dev/null)" || f="$(mktemp "${TMPDIR:-/tmp}/cb-bus.XXXXXX" 2>/dev/null)" || return 1
  exec 8>"$f" 9<"$f"
  rm -f "$f"
  cb_bus_stops=1
}

# cb_bus's one request: curl's output into its caller's resp.
cb_bus_ask() {
  local key="$1" rc
  shift
  if [[ -z "${cb_bus_stops:-}" ]]; then
    resp="$(cb_curl_auth "$key" "$@" 2>/dev/null)"
    return
  fi
  # One process, curl itself, so that it is the job to end; the key on its stdin (cb_curl_auth).
  curl -H @- "$@" >&8 2>/dev/null < <(printf 'Authorization: Bearer %s\n' "$key") &
  wait $!
  rc=$?
  resp="$(cat <&9)"
  return "$rc"
}

# The MCP server's hook API (RT-6.17, mcp/.../hookapi.py): the turn hooks and
# the scripts an agent runs (listen, post, poll, status) ask it instead of
# Mattermost and hold no token.
#   cb_bus GET /v1/me                       → CB_BUS_STATUS, CB_BUS_BODY
#   cb_bus POST /v1/presence '{"state":"idle"}'
#   CB_BUS_UPLOAD=chart.png cb_bus POST '/v1/files?name=chart.png'   # the file as the body
# Endpoint and key come from the file the server writes (cb_bus_file), read on
# every call: a restarted server has a new port and key. Only without that file,
# or with one that names neither, from CB_BUS_ENDPOINT / CB_BUS_KEY: since the
# plan B cutover only an old corral host hook sets them, and they name a dead
# endpoint (#610, RT-6.17). CB_BUS_FROM says which (the file, env, or empty:
# none found). The key goes to curl on stdin, never in its
# argv. Succeeds only on HTTP 200; no endpoint, no server or a timeout fail,
# and a hook fails open. Each call takes at most CB_BUS_MAX_TIME (whole
# seconds, default 3), and none runs past CB_BUS_DEADLINE (epoch seconds)
# when a hook set one for its whole run.
cb_bus() {
  local method="$1" path="$2" payload="${3:-}" ep="" key="" f k v resp oep="" okey="" sid body=""
  CB_BUS_STATUS="" CB_BUS_BODY="" CB_BUS_FROM="" cb_bus_session_refused=""
  # The session's file first (#610): it names the server that runs now.
  if f="$(cb_bus_file)"; then
    CB_BUS_FROM="$f"
    # A file there but not readable: something is wrong with it, so no fallback to the
    # environment (as busTarget in the plugins); the call finds no server.
    [[ -r "$f" ]] || return 1
    while IFS='=' read -r k v; do
      # The new keys first, the old ones from a server before 0.103.0 (#169).
      case "$k" in
        CB_BUS_ENDPOINT) ep="$v" ;; CB_BUS_KEY) key="$v" ;;
        MM_BUS_ENDPOINT) oep="$v" ;; MM_BUS_KEY) okey="$v" ;;
      esac
    done <"$f"
    ep="${ep:-$oep}" key="${key:-$okey}"
  fi
  if [[ -z "$ep" || -z "$key" ]]; then
    [[ -n "${CB_BUS_ENDPOINT:-}" && -n "${CB_BUS_KEY:-}" ]] || return 1
    ep="$CB_BUS_ENDPOINT" key="$CB_BUS_KEY" CB_BUS_FROM=env
  fi
  local max="${CB_BUS_MAX_TIME:-3}" left
  [[ "$max" =~ ^[1-9][0-9]*$ ]] || max=3
  if [[ "${CB_BUS_DEADLINE:-}" =~ ^[0-9]+$ ]]; then
    left=$((CB_BUS_DEADLINE - $(date +%s)))
    (( left > 0 )) || return 1
    (( left < max )) && max="$left"
  fi
  local args=(-sS --max-time "$max" -w $'\n%{http_code}' -X "$method")
  # The OpenCode session this shell is of, when it has one: a server that serves an
  # OpenCode session refuses a call that names none or another (#469, RT-6.18 step 6).
  sid="${OPENCODE_SESSION_ID:-}"
  sid="${sid//[[:space:]]/}"
  [[ "$sid" =~ ^[A-Za-z0-9_.-]{1,128}$ ]] && args+=(-H "X-Bus-Client-Session: $sid")
  if [[ -n "${CB_BUS_UPLOAD:-}" ]]; then
    # A file's bytes as the body (POST /v1/files, RT-6.33): curl reads it here,
    # in the sandbox, with the agent's own rights; the server opens no path.
    args+=(-H "Content-Type: application/octet-stream" -H "Expect:" --data-binary "@${CB_BUS_UPLOAD}")
  elif [[ -n "$payload" && -n "${cb_bus_private_body:-}" && -n "$f" ]]; then
    # A body with a one-time proof (rotate's nonce, RT-6.34 step 10): from a file closed to
    # others beside the endpoint file, never curl's argv, which any process sees while it runs.
    body="$(umask 077 && mktemp "$(dirname "$f")/.cb-body.XXXXXX")" || return 1
    printf '%s' "$payload" >"$body" || { rm -f "$body"; return 1; }
    args+=(-H "Content-Type: application/json" --data-binary "@$body")
  elif [[ -n "$payload" ]]; then
    args+=(-H "Content-Type: application/json" --data-raw "$payload")
  fi
  cb_bus_ask "$key" "${args[@]}" "${ep%/}${path}"
  local rc=$?
  [[ -z "$body" ]] || rm -f "$body"
  (( rc == 0 )) || return 1
  CB_BUS_STATUS="${resp##*$'\n'}"
  CB_BUS_BODY="${resp%$'\n'*}"
  # Refused as another session's caller (#469): no server of this session answered,
  # which every script reports as such (exit 3), not as a refused request.
  if [[ "$CB_BUS_STATUS" == 403 && "$(jq -r '.client_session // empty | strings' <<<"$CB_BUS_BODY" 2>/dev/null)" == refused ]]; then
    cb_bus_session_refused=1 CB_BUS_STATUS=""
    return 1
  fi
  [[ "$CB_BUS_STATUS" == 200 ]]
}

# The harness an endpoint file's session belongs to (RT-6.10, session_file.session_tie): the part
# before the `:` of its CB_TIE — claude, opencode, pi, vibe, or workspace for a session no id
# names — and "" for a server of a release before 0.108.0, which wrote none. For a reason's text:
# it names the session a shell found, never a harness it did not look at (#532 review).
cb_harness_of() {
  local tie
  tie="$(cb_kv "${1:-}" CB_TIE 2>/dev/null)"
  printf '%s' "${tie%%:*}"
}

# The folder this shell's Vibe session is served from (#532, review), found from where the shell
# is: a Vibe session's endpoint file is keyed on its process and the folder its server serves, so
# the folder the shell is in, or one above it, whose key names a file of this shell's process is
# that one. Prints it (resolved, never a walk into another session's: the name holds this
# process); fails when no file of this session's lies at or above the shell — the server has not
# written one yet, or no process of this shell's serves a session.
cb_vibe_folder() {
  local dir key pid
  pid="$(cb_vibe_pid)" || return 1
  dir="$(pwd -P 2>/dev/null)" || return 1
  while :; do
    key="$(cb_key16 "$dir")"
    if [[ -n "$key" ]] && cb_state_pick "endpoint-vibe-${key}-${pid}.env" >/dev/null; then
      printf '%s' "$dir"
      return 0
    fi
    [[ "$dir" == "/" ]] && return 1
    dir="$(dirname "$dir")"
  done
}

# Why the last cb_bus call failed, for a person or agent reading stderr. The
# scripts an agent runs by hand have no other way onto the bus: no token.
cb_bus_explain() {
  local how="start the MCP server of this session: Claude Code, Cursor and OpenCode start it from their MCP config (adapters/, arc42 §7.2); the shell finds it by the session id, CLAUDE_PROJECT_DIR / CURSOR_PROJECT_DIR / CB_WORKSPACE, else from the workspace directory (RT-6.17)"
  local other refused folder harness
  if [[ -n "${cb_bus_session_refused:-}" ]]; then
    echo "choirbus: this MCP server serves an OpenCode session this shell does not name (OPENCODE_SESSION_ID unset here, or another); use the bus tools of your session (RT-6.17)" >&2
  elif [[ -z "${CB_BUS_FROM:-}" && -n "${VIBE_SESSION:-}" && -z "${CB_HOOK_SESSION_ID:-}" ]] \
      && cb_vibe_pid >/dev/null; then
    # #532: a Vibe session has its own file, keyed on its process and the folder it serves; this
    # shell names none of its own. The reason says what it found and what works from here: this
    # session's file in another folder (exec keeps the folder, so it fails from a subfolder too —
    # `cd <folder> && exec <script>` does not), else the folder's file, which is another session's
    # and whose CB_TIE names its harness. Only where neither is there is exec the answer: it makes
    # the command Vibe's child, and the folder one is in is then the one the server serves.
    if folder="$(cb_vibe_folder)"; then
      echo "choirbus: no MCP server of this session found from $(pwd -P) — its server is keyed on the folder it serves, ${folder}: run the script as 'cd ${folder} && exec <script>'; use the bus tools of your session (RT-6.10)" >&2
    elif other="$(cb_bus_workspace_file --any-tie 2>/dev/null)"; then
      harness="$(cb_harness_of "$other")"
      echo "choirbus: this folder's MCP server belongs to another ${harness:-older} session; use the bus tools of your session (RT-6.10, RT-6.17)" >&2
    else
      echo "choirbus: no MCP server of this session found — a Vibe session's server is found by its process, and the shell tool runs each command as a child of a fresh shell: run the script as 'exec <script>'; use the bus tools of your session (RT-6.10)" >&2
    fi
  elif [[ -z "${CB_BUS_FROM:-}" ]] && other="$(cb_bus_file --any-tie 2>/dev/null)" \
      && refused="$(cb_console_refusal "$other")"; then
    echo "choirbus: refused: ${refused} (RT-6.17)" >&2
  elif [[ -z "${CB_BUS_FROM:-}" ]] && other="$(cb_bus_file --any-tie 2>/dev/null)"; then
    # #469: the workspace's server serves another session (cb_bus_tie_ok).
    echo "choirbus: this workspace's MCP server belongs to another session ($(cb_kv "$other" CB_TIE | cut -d: -f1)); use the bus tools of your session (RT-6.17)" >&2
  elif [[ -z "${CB_BUS_FROM:-}" ]]; then
    # shellcheck disable=SC2034  # read by choirbus-login.sh
    cb_bus_no_server=1  # none found at all: the login command may say it never started (#881)
    echo "choirbus: no MCP server of this session found — ${how}" >&2
  elif [[ -z "${CB_BUS_STATUS:-}" || "${CB_BUS_STATUS}" == 000 ]]; then
    echo "choirbus: the MCP server of this session does not answer (${CB_BUS_FROM}) — ${how}" >&2
  elif [[ "$CB_BUS_STATUS" == 401 ]]; then
    echo "choirbus: the MCP server refused the key (${CB_BUS_FROM}): a stale file or another server — restart the MCP server of this session" >&2
  elif [[ "$CB_BUS_STATUS" == 503 ]]; then
    # The server says why when it knows (no_bot, plan B piece 14c-2b), else where to look.
    local why
    why="$(jq -r '.no_bot // empty | strings' <<<"${CB_BUS_BODY:-}" 2>/dev/null)" || why=""
    if [[ -n "$why" ]]; then
      echo "choirbus: no bus session: ${why}" >&2
    else
      echo "choirbus: no bus session: the tool bus_info says why" >&2
    fi
  else
    echo "choirbus: the MCP server answered HTTP ${CB_BUS_STATUS}: $(jq -r '.error // empty' <<<"${CB_BUS_BODY:-}" 2>/dev/null)" >&2
  fi
}

# The join as the script can say it without a server (RT-6.34 step 10: no server answers): since
# 0.130.0 the join is CB_JOIN_URL alone (ADR-038, RT-6.57), and the join file the host command
# wrote before is no longer read. Whether it is set, never its value; never takes a URL from the prompt.
cb_join_file_lines() {
  if [[ -n "${CB_JOIN_URL:-}" ]]; then
    echo "Join: from CB_JOIN_URL (the server reads it at its start; its value is not shown here)."
  else
    echo "Join: none. Set CB_JOIN_URL, the URL from the console's \"Add agent\", in this project's environment."
  fi
}

# Who this session is, from the hook API: exports CB_MM_BOT_USERNAME (the name the status
# line shows), sets cb_bus_me_id (the session's own id: its NATS name, since no session holds
# a Mattermost bot, ADR-032), CB_BUS_PROJECT (1 in a project channel), CB_CROWN_UNTIL (epoch,
# 0 without the crown). The id is a state key (cb_state_key_re).
# Fails without jq or a bus session: the hook then exits 0 and stays quiet (RT-6.4).
# shellcheck disable=SC2034  # cb_bus_me_id, CB_BUS_PROJECT, CB_CROWN_UNTIL are read by the callers
cb_bus_me() {
  local uid name project crown
  command -v jq >/dev/null 2>&1 || return 1
  cb_bus GET /v1/me || return 1
  { read -r uid; read -r name; read -r project; read -r crown; } < <(jq -r '
    (.user_id // ""), (.username // ""), (if .project then 1 else 0 end), (.crown_until // 0)' <<<"$CB_BUS_BODY" 2>/dev/null)
  [[ "${uid:-}" =~ $cb_state_key_re ]] || return 1
  cb_bus_me_id="$uid"
  cb_env_set CB_MM_BOT_USERNAME MM_BOT_USERNAME "${name:-}"
  # The kept state's key (RT-6.2 step 9): for cb_state_key. A variable of this process only,
  # never one inherited from the environment. The NATS name, unless the server names another.
  cb_state_key_me="$(jq -r '.state_key // ""' <<<"$CB_BUS_BODY" 2>/dev/null)" || cb_state_key_me=""
  [[ -n "$cb_state_key_me" ]] || cb_state_key_me="$uid"
  CB_BUS_PROJECT="${project:-0}"
  CB_CROWN_UNTIL="${crown:-0}"
  [[ "$CB_CROWN_UNTIL" =~ ^[0-9]+$ ]] || CB_CROWN_UNTIL=0
  return 0
}

# The key of this session's kept state (RT-6.2 step 9, plan B piece 14c-1): the NATS
# name once the MCP server keys its state by it (plan B piece 2 on), as its endpoint
# file says (CB_STATE_KEY, only while that server runs: cb_pid_gone), else its /v1/me answer (state_key, kept by cb_bus_me in
# cb_state_key_me; an inherited CB_STATE_KEY variable is never read);
# else $1 (a key a caller names). Fails without a key. The one place the scripts take
# a per-bot state file's key from (tests/hooks/test_state_key_shell.py).
cb_state_key_me=""
# The two forms a state key takes, as session_file.key_ok checks them: a bot id
# (26 [a-z0-9]) or a NATS name (25 lower-case base32). The key names files, so
# nothing looser: no capitals, no dot, slash, underscore or dash.
cb_state_key_re='^([a-z0-9]{26}|[a-z2-7]{25})$'
# Whether the process $1 is surely gone: no pid, or the system says there is no such
# process. One this shell may not signal (a sandbox, EPERM) counts as running.
cb_pid_gone() {
  [[ "${1:-}" =~ ^[0-9]+$ ]] || return 0
  kill -0 "$1" 2>/dev/null && return 1
  [[ "$(LC_ALL=C kill -0 "$1" 2>&1)" == *"No such process"* ]]
}
cb_state_key() {
  local key="" f
  if f="$(cb_bus_file 2>/dev/null)" && ! cb_pid_gone "$(cb_kv "$f" CB_BUS_PID)"; then
    key="$(cb_kv "$f" CB_STATE_KEY)"
  fi
  [[ -n "$key" ]] || key="${cb_state_key_me:-}"
  [[ "$key" =~ $cb_state_key_re ]] || key="${1:-}"
  [[ "$key" =~ $cb_state_key_re ]] || return 1
  printf '%s' "$key"
}

# The agent's readable name as the login service's record states it (#413, RT-6.41
# step 3): read from the session's endpoint file, "" without one. Never a key of
# anything — the status line shows it beside the NATS name.
cb_agent_alias() {
  local f
  if f="$(cb_bus_file 2>/dev/null)" && ! cb_pid_gone "$(cb_kv "$f" CB_BUS_PID)"; then
    cb_kv "$f" MM_AGENT_ALIAS CB_AGENT_ALIAS
  fi
}

# Per-turn state of the Stop hook (which checks already ran, the listen window),
# keyed on the session's state key (cb_state_key) so concurrent sessions never
# share one. The UserPromptSubmit hook removes it: every new turn starts from
# scratch. Fails when no key is known — the Stop hook then falls back to its
# stateless behaviour.
cb_turn_state_file() {
  cb_bot_state_file turn
}

# Local state of the presence lease (RT-6.6, kept by the MCP server's lease.py),
# keyed like the turn state (cb_state_key): presence-<key>.env (last state and
# label reported) and coord-<key>.env (crown lease, pending take, yield after a
# release); listen-, update- and channel- alike. $2 is a key, a bot id or a
# NATS name; without it, the session's (cb_state_key).
cb_bot_state_file() {
  local kind="$1" uid="${2:-}"
  [[ -n "$uid" ]] || uid="$(cb_state_key)" || return 1
  # A bot id, or a NATS name (the key of the kept state since plan B piece 2b, RT-6.2):
  # cb_state_key_re. No capitals (two names that differ in case would share a file on
  # macOS), no dot, no slash.
  [[ "$uid" =~ $cb_state_key_re ]] || return 1
  local d
  d="$(cb_state_dir)" || return 1
  printf '%s' "$d/${kind}-${uid}.env"
}

# How long a custom status lives without renewal (CB_LEASE_SEC, default 900 s).
cb_lease_sec() {
  local s="${CB_LEASE_SEC:-900}"
  [[ "$s" =~ ^[0-9]+$ && "$s" -gt 0 ]] || s=900
  printf '%s' "$s"
}

# Overhead counters (RT-6.9): one JSON line per event in stats-<uid>.jsonl,
#   cb_stat KIND [key=value …]     e.g. cb_stat wake reason=digest
# Counted by hooks, listener and MCP server, which publishes the parts on NATS, never
# to the chat (#542); CB_MM_STATS_CHANNEL=off counts nothing.
# Never fails, never prints: a counter must not disturb a session.
cb_stats_off() { [[ "${CB_MM_STATS_CHANNEL:-agents-stats}" =~ ^(off|none|0|false)$ ]]; }
# A text's length in Unicode code points, as Python's len and the plugins count it
# (RT-6.9: an inject's `chars`), whatever the locale: bash's ${#s} counts bytes
# under C/POSIX. jq, which cb_stat needs anyway; without it nothing is counted.
cb_chars() { jq -nr --arg s "$1" '$s | length' 2>/dev/null || echo 0; }
cb_stat() {
  local kind="$1" f kv
  shift || true
  cb_stats_off && return 0
  f="$(cb_state_key)" || return 0
  kv="$(cb_state_dir)" || return 0
  f="$kv/stats-${f}.jsonl"
  command -v jq >/dev/null 2>&1 || return 0
  kv="$(printf '%s\n' "$@" | jq -cRn --arg k "$kind" --argjson t "$(date +%s)" '
    [inputs | select(contains("=")) | capture("^(?<k>[^=]+)=(?<v>.*)$")
     | {(.k): (.v | tonumber? // .)}] | add // {} | {k: $k, t: $t} + .' 2>/dev/null)" || return 0
  cb_state_mkdir "$(dirname "$f")" || return 0
  printf '%s\n' "$kv" >>"$f" 2>/dev/null || true
  return 0
}

# Newest version of the ai-agent-bus Claude Code plugin installed on
# this machine: the host's own Claude config and every corral private home.
# For a version notice only (arc42 §7.1): a sandbox can write the corral homes,
# and by default ~/.claude too, so nothing read here may decide which code runs
# on the host. Hence a bare version (digits and dots, an optional suffix;
# anything else is dropped), never an install path.
# Every read is of a regular file, bounded in size and time (cb_read_file), and
# all of them together stop after a few seconds: a FIFO or a long list there
# must not stall a session's start.
cb_newest_plugin_version() {
  local f d v deadline=$((SECONDS + 5))
  for f in "$HOME/.claude/plugins/installed_plugins.json" \
           "$HOME"/.cache/corral/home-*/.claude/plugins/installed_plugins.json; do
    (( SECONDS < deadline )) || break
    # The plugin is named by the registry key, "<plugin>@<marketplace>", not by
    # its directory: a checkout in /src/bus or a worktree called ci-robustness
    # counts as much as one called choirbus. Only that name since 0.113.0 (#356):
    # ai-agent-bus and mattermost-ai-agent-bus were matched until 0.112.0. A path
    # substring guessed at this and also caught other plugins whose directory
    # happened to contain the name.
    cb_read_file "$f" 1048576 | jq -r '
      (.plugins // {}) | objects | to_entries
      | map(select(.key | test("^choirbus(@|$)")))
      | .[].value | .. | objects | select(has("installPath")) | .installPath
      | select(type == "string")' 2>/dev/null || true
  done | head -n 64 | while read -r d; do
    (( SECONDS < deadline )) || break
    v="$(cb_tree_version "$d")"
    if [[ "$v" =~ ^[0-9]+(\.[0-9]+)*([-+][0-9A-Za-z.]+)?$ ]]; then printf '%s\n' "$v"; fi
  done | sort -V -r | sed -n 1p | grep .
}

# Is version $2 newer than version $1?
cb_version_newer() {
  [[ "$1" != "?" && "$2" != "?" && "$1" != "$2" ]] || return 1
  [[ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -1)" == "$2" ]]
}

# A newer installed plugin than the tree these scripts run from: prints its
# version, else fails. A running session keeps the plugin it started with, so a
# plugin update applies only after a restart (quit, then `claude --resume <id>`).
cb_newer_plugin() {
  local have want
  have="$(cb_tree_version "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)")"
  want="$(cb_newest_plugin_version)" || return 1
  cb_version_newer "$have" "$want" || return 1
  printf '%s' "$want"
}

# Version of an ai-agent-bus tree (checkout, plugin or host copy).
cb_tree_version() {
  local v
  v="$(cb_read_file "$1/.claude-plugin/plugin.json" | jq -r '.version // "?"' 2>/dev/null)" || v=""
  printf '%s\n' "${v:-?}"
}

# Epoch seconds → RFC 3339 UTC / local HH:MM, on GNU and BSD date alike.
cb_epoch_rfc3339() {
  date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -r "$1" +%Y-%m-%dT%H:%M:%SZ
}
cb_epoch_hhmm() {
  date -d "@$1" +%H:%M 2>/dev/null || date -r "$1" +%H:%M
}

# Claude Code was started with the MCP server as a channel (RT-6.12): the
# server pushes bus messages into the session, so no listener is needed. The
# server finds that out itself; it counts once the agent confirmed the server's
# check (channel-<uid>.env). CB_CHANNEL_PUSH=0 turns it off.
cb_channel_push() {
  case "$(printf '%s' "${CB_CHANNEL_PUSH:-}" | tr '[:upper:]' '[:lower:]')" in
    0 | false | no | off) return 1 ;;
  esac
  local f
  f="$(cb_bot_state_file channel "$(cb_state_key "${1:-}")")" && [[ -f "$f" ]]
}

# --- a bot kept for `claude --continue` (RT-6.10) ------------------------------
# A release before 0.121.0: the MCP server's exit handler kept the bot of a Claude session that may be
# resumed: its session file stays in the state dir, marked
# CB_SERVER_ENDED=<epoch s>, CB_KEPT_WORKDIR=<key of the real workdir> and
# CB_KEPT_CLAUDE_SID=<key of the Claude session id>, and its state directory
# hosted/<session>/ stays with it. Only keys (sha1, 16 hex digits): the workdir
# and the session id are never used as paths.

# The grace period of a kept bot: CB_SESSION_KEEP_SEC, default 24 h.
cb_keep_sec() {
  local k="${CB_SESSION_KEEP_SEC:-86400}"
  [[ "$k" =~ ^[0-9]+$ ]] || k=86400
  printf '%s' "$k"
}

# A claim whose start died (.<session>.env.taken-<pid>, RT-6.18 step 10)
# goes back under its name, a kept session again: reaped in time, never lost.
cb_restore_claims() {
  local dir="$1" f pid orig uid
  for f in "$dir"/.*.env.taken-*; do
    [[ -f "$f" && ! -L "$f" ]] || continue
    pid="${f##*.taken-}"
    [[ "$pid" =~ ^[0-9]+$ ]] || continue
    ! kill -0 "$pid" 2>/dev/null || continue
    # It got as far as this session's file: the bot is in use, the claim is
    # only a copy and must never be reaped as kept.
    uid="$(cb_kv "$f" CB_MM_BOT_USER_ID MM_BOT_USER_ID)"
    if [[ "$uid" =~ ^[a-z0-9]{26}$ ]] && grep -Eqx "(CB_)?MM_BOT_USER_ID=${uid}" "$dir"/*.env 2>/dev/null; then
      rm -f "$f"
      continue
    fi
    orig="${f%.taken-*}"
    orig="${dir}/${orig##*/.}"
    if [[ ! -e "$orig" ]]; then mv "$f" "$orig" 2>/dev/null || true; fi
  done
}

