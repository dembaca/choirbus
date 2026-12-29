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
└── hooks/                       # POSIX sh hook scripts and their JSON helper; logs to $PLUGIN_DATA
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

The plugin is installed per project, into `<project>/.vibe/plugins`: its bus session serves
that one folder. You need `uv` and Vibe. The server runs from the checkout for as long as the
plugin is installed, so give it a checkout folder of its own, outside the project and outside
every folder an agent works in: an agent that changes it changes the server. In your own
terminal, with your values:

```bash
# 1. a checkout of its own, from a clone you have; the branch until this is merged
cd /ABS/PATH/clone && git fetch origin
git worktree add --detach /ABS/PATH/choirbus-vibe origin/feat/532-vibe-install

# 2. the settings
export CB_AGENT_HOMES='<home>'                    # the home, then guest channels
export CB_JOIN_URL='https://<console>/join/<home>?owner=<you>'   # from the console's "Add agent"
export CB_RESPONSIBLE_HUMAN='<you>'               # required beside CB_JOIN_URL, see below
export CB_TRUSTED_HUMANS='<you>'                  # whose yes counts for your agents
# and, where you use them: CB_SETTINGS_FINGERPRINT, CB_SETTINGS_URL,
# CB_AGENT_LOBBY, CB_NATS_CA_FILE

# 3. install into the project
cd /ABS/PATH/choirbus-vibe
scripts/vibe-probe-install.sh --checkout "$PWD" --workspace /ABS/PATH/project

# 4. start a new session, in the project's folder itself
cd /ABS/PATH/project && vibe
```

5. Vibe asks "Trust this folder?": choose "Trust folder". It reads a project's
   `.vibe/plugins` only in a trusted folder; without that the plugin is not there. If
   you once chose "Don't trust", Vibe does not ask again:
   `vibe --trust` trusts the folder for that one session.
6. Send a first message. The agent then calls `bus_info`, which starts the bus session. If a
   login waits, it shows you the link and the code.

`/plugins` and `/hooks` in Vibe list what was loaded. A session that already runs keeps the
plugin it started with, so after every install start a new session.

What the installer does:

- **Settings** come from its environment alone, are written unchanged into the installed
  `mcp.json` (Vibe hands a plugin's server none of the session's `CB_*` values) and are
  printed. It never makes up a value: without `CB_AGENT_HOMES` it stops, and a
  `CB_SETTINGS_FINGERPRINT` is written only when you set one. With `CB_JOIN_URL` but without
  `CB_RESPONSIBLE_HUMAN` it stops too: under Vibe the login's link and code pass through the
  model, so the server does not take your name from the URL's `?owner=`, and the installer does
  not either. Any other `CB_*` name it finds,
  `CB_NATS_URL` for one, is named and not written.
- **The server's environment** is built first, so that the server starts within the 10 s Vibe
  gives it. To update, run
  `git fetch origin && git checkout --detach origin/feat/532-vibe-install` in the checkout and
  the install again.
- **Replacing** is safe: the new copy is built and checked beside the old one. If anything
  fails, the old install stays.

The installed copy holds paths of your machine and your settings, so keep it out of the
project's commits: `echo .vibe/plugins/choirbus-vibe/ >> .git/info/exclude`. To uninstall,
delete `<project>/.vibe/plugins/choirbus-vibe`. An earlier probe in Vibe's user-wide plugins
directory and a `[[mcp_servers]]` block for the bus ([adapters/vibe.md](../adapters/vibe.md))
would each start a server of their own: remove them first.

The hooks log to `<Vibe's home>/plugin-data/<install key>/probe/events.jsonl`, readable by
you alone: event, session and tool names and token counts, never a prompt, a reply or a tool's
arguments.

## Test

```bash
uv run --directory mcp pytest ../tests/vibe -rfEsxX
```

runs the plugin in a real `vibe -p`, against a fake model and a dummy MCP server, and stops
both again: no login, no provider, no bus, nothing read from `~/.vibe`. It checks that every
hook runs, that a tool call arrives and that a `deny` stops one. One run has the real server,
put there by the installer, off the bus: it must start within Vibe's 10 s and answer
`bus_info`. The installer's own checks are in
[tests/vibe/test_vibe_install.py](../tests/vibe/test_vibe_install.py) and need no Vibe. Without `vibe` on the PATH
the Vibe runs are skipped and the exit status is 0. Known gaps are `XFAIL`; one that is mended turns the
run red (`XPASS(strict)`) until its mark is taken off. The tested Vibe version is
`VIBE_VERSION` in [tests/vibe/test_vibe_e2e.py](../tests/vibe/test_vibe_e2e.py).

## Not here yet

- The drain and sign-off of the turn end (the marker file
  `$PLUGIN_DATA/probe/drain` switches the deny probe on), the server API
  wiring of every hook, the wake of an idle session, the compaction handoff
  (Vibe has no compaction hook), and the packaged server start of the
  OpenCode and pi packages (`start.py` with the commit's pins).
