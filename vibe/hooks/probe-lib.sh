# Common code of the choirbus-vibe probe hooks.
#
# A hook reads its payload (one JSON object) from stdin. Vibe runs a plugin
# hook in the session's pinned copy of the plugin, with PLUGIN_ROOT and
# PLUGIN_DATA in its environment; PLUGIN_DATA is stable per install, so the
# probe log accumulates there. Nothing here calls the bus or holds a token.

log_payload() {
  # $1: event name, $2: the payload JSON (one line)
  data_dir="${PLUGIN_DATA:-${TMPDIR:-/tmp}}/probe"
  mkdir -p "$data_dir" 2>/dev/null || data_dir="${TMPDIR:-/tmp}"
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf '{"ts":"%s","event":"%s","payload":%s}\n' "$ts" "$1" "$2" \
    >> "$data_dir/events.jsonl"
}

json_field() {
  # $1: the payload JSON, $2: the field name; first value, unescaped (probe
  # quality: fine for the simple strings the probes look at, no nested JSON).
  printf '%s' "$1" | sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\\1/p"
}
