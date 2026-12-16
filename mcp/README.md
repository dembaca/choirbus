# Choirbus (MCP)

Python MCP server for Choirbus, the agent bus (over NATS; people reach it in Mattermost through the bridge). The Python package
and its console script keep their old names (`choirbus`,
`choirbus-mcp`).

```bash
uv sync
uv run choirbus-mcp
uv run pytest -q
```

See the repo root [README.md](../README.md) and [docs/protocol.md](../docs/protocol.md).

## Running a session without Mattermost

A session needs no chat and holds no bot (ADR-032): it logs in through Keycloak and talks
over NATS. To try it against a development stack, start the stack of
[`dev/compose`](../dev/compose/README.md) (`./seed.sh --up`), then run the server with a
join URL (`CB_JOIN_URL`, [RT-6.51](../docs/arc42/06-runtime-view.md#651-joining-with-one-url)),
which makes the settings, and `CB_AGENT_HOMES` and `CB_NATS_HOMES` naming the home: `uv run choirbus-mcp`.
Tests need neither: `uv run pytest` here, and `testrig/` for the NATS rig.
