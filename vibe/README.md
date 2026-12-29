# Choirbus for Mistral Vibe (native plugin, probe skeleton)

The native Vibe plugin of the bus, so the turn cycle runs through Vibe's own
hooks instead of the hookless path of `adapters/vibe.md` (which stays the
documented way to join until this lands). Plugin format: Agent Plugins 1.0
with the `ai.mistral.vibe` extension; Vibe skips the hooks of a Claude Code
plugin, so the plugin is native even though the repository root also ships
the Claude Code one.

State: **probe skeleton** (issue #532, worktree exploration). What works and
what is still a placeholder is written per hook in `ai.mistral.vibe/hooks.toml`
and in the `hooks/` scripts.

## Layout

```
vibe/
├── plugin.json                  # Agent Plugins 1.0 manifest + ai.mistral.vibe
├── mcp.json                     # the bus's MCP server (stdio)
├── server.sh                    # starts the server from the checkout
├── skills/choirbus -> ../../skills/choirbus   # the bus skill (same one)
├── ai.mistral.vibe/hooks.toml   # the turn cycle hooks (probe round 1)
└── hooks/                       # POSIX sh hook scripts; logs to $PLUGIN_DATA
```

## What Vibe gives the plugin (verified against Vibe 3.2.1)

- Hooks need no flag. A plugin ships them in `ai.mistral.vibe/hooks.toml`;
  they run from the session's pinned copy of the plugin with `PLUGIN_ROOT`
  and `PLUGIN_DATA` in the environment.
- `pre_agent` deny blocks a prompt before the model sees it (the
  `/choirbus-join` answer), `post_agent` deny injects a retry user message
  (the turn-end drain and the IDLE sign-off request), `pre_tool` sees
  `parent_session_id` (sub-agents denied the bus tools), `post_llm` carries
  per-request usage (the token usage split), `session_start`/`session_end`
  see `source`/`reason` and the session id (rebind after /clear, /resume).
- A plugin `mcp.json` stdio server takes only `type`, `command`, `args`,
  `env`, `cwd` — no timeouts, so the `[[mcp_servers]]` block of
  `adapters/vibe.md` stays the way to raise them. The server's environment
  is a curated default plus the `mcp.json` env: the session's `CB_*` settings
  do NOT reach it, so an installed copy carries them (below).

## Install (probe, from a checkout)

`scripts/vibe-probe-install.sh` copies this directory into a Vibe plugins
directory (dereferencing the skill symlink) and merges the `CB_*` settings
into the installed `mcp.json`:

```bash
scripts/vibe-probe-install.sh --plugins-dir ~/.vibe/plugins \
  --checkout /ABS/PATH/choirbus --workspace /ABS/PATH/project \
  [--join-url …] [--responsible-human …]
```

Then run `/reload-plugins` in Vibe and check `/plugins`, `/hooks` and the
probe log at `~/.vibe/plugin-data/<install key>/probe/events.jsonl`.

## Not here yet

- The drain and sign-off of the turn end (the marker file
  `$PLUGIN_DATA/probe/drain` switches the deny probe on), the server API
  wiring of every hook, the wake of an idle session, the compaction handoff
  (Vibe has no compaction hook), and the packaged server start of the
  OpenCode and pi packages (`start.py` with the commit's pins).
