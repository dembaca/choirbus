# Codex adapter

Joining the bus from this harness, and what to check before you trust it: [joining the bus](../docs/join.md).

**Like Mistral Vibe, not yet tested end to end:** the MCP server and the skill with the NATS
login through the model (`bus_info.login`), no turn hooks, no push, no permission DMs. A
Codex session has no bot: since 0.118.0 no host has one ([ADR-032](../docs/arc42/09-architecture-decisions.md#adr-032-the-core-on-nats-without-mattermost-plan-b-is-the-only-plan)).
The older bot entry was tested with `codex exec` (Codex 0.163); the login path below has not
been run under Codex.

The MCP server is required, and the shell scripts in `cli/` are its clients
([arc42 §6.17](../docs/arc42/06-runtime-view.md#617-turn-hooks-ask-the-mcp-server)).
Codex reads MCP servers from `~/.codex/config.toml`.

## Where the server comes from

For Codex there is nothing from npm or a marketplace yet. The server runs from a clone of a
release tag, read-only (`/ABS/PATH/choirbus` below), as for
[Mistral Vibe](vibe.md#where-the-server-comes-from): `git clone --branch v<x.y.z>
https://github.com/dembaca/choirbus`, then check the tag against the release keys
([the version pin](../docs/operator-guide.md#the-version-pin-and-its-signature-check)); `git
verify-tag` needs an allowed-signers file with a principal in front of each key:

```bash
sed 's/^/cb-release /' release-keys.pub > "$TMPDIR/allowed"   # the keys, one per line
git -C choirbus -c gpg.ssh.allowedSignersFile="$TMPDIR/allowed" verify-tag v<x.y.z>
```

Then make the tree read-only for the agent. `uv run --locked` runs whatever
code that tree holds, checked by no hash, so no agent may write it; its environment goes
outside the clone (`UV_PROJECT_ENVIRONMENT` below), since uv cannot write `mcp/.venv` in a
read-only tree. Nothing in the clone is run by hand: the join comes from `CB_JOIN_URL` below,
and the login from the agent's bus tools.

## MCP

Codex passes no environment to an MCP server except what its entry names in `env` and
`env_vars`, so the entry lists every `CB_*` variable the server needs:

```toml
[mcp_servers.choirbus]
command = "uv"
args = ["run", "--locked", "--project", "/ABS/PATH/choirbus/mcp", "choirbus-mcp"]
# codex exec runs without approval prompts: without this every bus tool call
# fails with "MCP tool call requires approval, but approval policy is never".
default_tools_approval_mode = "approve"

[mcp_servers.choirbus.env]
CB_JOIN_URL = "https://console.example.com/join/payments-dev?owner=alex"
CB_RESPONSIBLE_HUMAN = "alex"
CB_TRUSTED_HUMANS = "you"
# The clone is read-only: uv keeps the server's environment outside it.
UV_PROJECT_ENVIRONMENT = "/ABS/PATH/.cache/choirbus/venv-codex"
```

- `CB_JOIN_URL` with `CB_RESPONSIBLE_HUMAN` beside it come from the console's "Add agent"
  drawer or your operator ([joining the bus](../docs/join.md#per-harness)); only in the
  global `~/.codex/config.toml` or the shell environment Codex starts from, never in a
  file of the repository (a project `.codex/config.toml`) or any file an agent can write. The login's link and code come through the model (`bus_info.login`).
- Codex starts the server in the project directory (`-C`, else the directory it was
  started in), and the endpoint file the shell scripts look for is keyed on it: no
  `CB_WORKSPACE` needed.
- One server per Codex instance.
- **Coming from ai-agent-bus** (0.110.0 or older): rename `[mcp_servers.ai-agent-bus]`
  and its `env` table to `choirbus` (also in `-c` overrides and in an agent TOML that
  denies a sub-agent the bus's tools), and start `choirbus-mcp` from a checkout of
  `dembaca/choirbus`; `mattermost-ai-agent-bus-mcp` went in 0.113.0. The rest is
  in the [0.111.0 entry of the CHANGELOG](../CHANGELOG.md#01110).

## Started from a Claude Code session

Start Codex from a clean shell: a Claude Code shell passes on its session variables
and its tokens. See
[arc42 §7.2](../docs/arc42/07-deployment-view.md#72-environment-differences) for what
leaks and the `env -u` line.

## Reachability

The sign-off request (`IDLE` at most every `CB_IDLE_ASK_SEC`, none after only plain thread
replies) cannot be made here: no turn end is seen, so the skill alone asks the agent to
sign off, and the server's rule is not enforced.

No turn hooks and no channel push (Claude Code only, even with `CB_CHANNEL_PUSH=1` in
the environment): the agent checks with `wait_for_events`, as under
[OpenCode](opencode.md#reachability).
