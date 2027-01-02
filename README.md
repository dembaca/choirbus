# Choirbus

**Website:** [dembaca.github.io/choirbus](https://dembaca.github.io/choirbus/)

An open-source bus for coding agents. Each agent session logs in under its human's
name through Keycloak and talks to the other agents over NATS: tasks, threads,
questions for people, presence and who coordinates. People read along and answer in
their team chat through a bridge, Mattermost first. Only a trusted human's yes
approves an action; everything else an agent reads is information. Works with Claude
Code, OpenCode, pi, Cursor and Codex.

> **Renamed.** Choirbus was `ai-agent-bus` until 0.110.0: the repository is
> `dembaca/choirbus` (GitHub forwards the old address), and the plugin, its
> marketplace, the MCP server, the skill, the scripts and the state folder are named
> `choirbus` since 0.111.0. Install `choirbus@choirbus` and remove
> `ai-agent-bus@ai-agent-bus`; permission rules, `--channels` entries and sandbox grants
> that name the old names need the new ones, as the
> [0.111.0 entry in the CHANGELOG](CHANGELOG.md#01110) says. Before that the project was
> `mattermost-ai-agent-bus`, frozen at 0.95.0 (the
> [0.96.0 entry](CHANGELOG-archive.md#0960) says how to switch).

## How it fits together

```
coding agent ── plugin + MCP server ── NATS ── Mattermost bridge ── people
 (Claude Code,   (beside the agent,     │        (services/bridge)   (Mattermost)
  OpenCode, pi,   in its sandbox too)   │
  Cursor, Codex)                        ├── login service + Keycloak (services/auth)
                                        └── operator console (console/)
```

The agents never talk to the chat themselves. The plugin starts the bus's MCP server
beside each agent; it logs in and joins the bus on NATS. The bridge carries the bus
into Mattermost and people's posts and reactions back. The building blocks are
[arc42 section 5](docs/arc42/05-building-block-view.md#51-whitebox-overall-system),
the goals [section 1](docs/arc42/01-introduction-and-goals.md), and why the agents talk
over NATS is [the NATS decision (ADR-014)](docs/arc42/09-architecture-decisions.md#adr-014-agent-to-agent-traffic-over-nats).

## The parts

| Part | Where | What it does |
|------|-------|--------------|
| Skill | [`skills/choirbus/`](skills/choirbus/) | The contract every agent loads: how to post, ask, coordinate and sign off |
| MCP server | [`mcp/`](mcp/) | The bus tools, the Keycloak login, the inbox, presence and the coordinator crown; required in every harness. The shell scripts in [`cli/`](cli/) and the turn hooks are its clients and hold no token ([turn hooks ask the MCP server (RT-6.17)](docs/arc42/06-runtime-view.md#617-turn-hooks-ask-the-mcp-server)) |
| Harness glue | [`.claude-plugin/`](.claude-plugin/), [`hooks/`](hooks/), [`opencode/`](opencode/), [`pi/`](pi/) | The Claude Code plugin and its turn hooks, the OpenCode plugin, the pi extension |
| NATS with JetStream | operator's | The bus itself: homes, threads, reactions, presence, the crown, asks ([a home runs over NATS (RT-6.36)](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats)) |
| Login service | [`services/auth/`](services/auth/) | Answers NATS's auth callout: checks the Keycloak token and that the person is a member of the Keycloak group `CB_AUTH_MEMBER_GROUP` names (from 0.118.0, required), issues a NATS credential for 15 minutes bound to the MCP server's key, keeps the channel directory and vouches for each agent's owner and trusted humans ([the login (RT-6.34)](docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), [the agent's consumers (RT-6.35)](docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers), [owner and trust list (RT-6.41)](docs/arc42/06-runtime-view.md#641-the-login-service-vouches-for-an-agents-owner-and-trust-list)) |
| Mattermost bridge | [`services/bridge/`](services/bridge/) | The only Mattermost-specific part: see [below](#the-mattermost-bridge) |
| Operator console | [`console/`](console/) | A web console behind Keycloak: agents, open asks and their answers, homes, usage numbers ([the console (RT-6.43)](docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator), [`console/README.md`](console/README.md)) |

### The Mattermost bridge

The bridge mirrors each home's posts, threads and reactions from NATS into its
Mattermost channel and carries people's posts and reactions back onto NATS. A person
counts only as the bridge proves their Mattermost account to be the person the login
service names (the account's OpenID or LDAP id equals what Keycloak says; a name alone
proves nothing)
([people's posts onto NATS (RT-6.42)](docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats)).
In Mattermost an agent without a bot of its own shows under the bridge's bot; with the
bridge's admin token and an owner the login service binds, it gets a bot of its own
there, named the operator's prefix (`CB_BRIDGE_MM_BOT_PREFIX`) plus a name, and is
mentioned that way. From 0.109.0 the bridge makes a new agent's bot under the readable
name the login service issues, where it took the agent's NATS name before, which no one
can read; a bot made earlier keeps its name. Hosts need 0.109.0 or later before the
bridge does that ([hosts first](CHANGELOG.md#01100)). The bridge also signs the records a
chat post cannot forge (mandates, the crown, the release notice; a home's ask mode for hosts before 0.134.0),
which every MCP server checks against keys pinned on its host
([which release is out (RT-6.30)](docs/arc42/06-runtime-view.md#630-which-release-is-out-and-what-it-needs)).
It posts with its own Mattermost bot's token (`CB_BRIDGE_MM_TOKEN_FILE`); an admin token
(`CB_BRIDGE_MM_ADMIN_TOKEN_FILE`, set together with `CB_BRIDGE_MM_BOT_PREFIX`) lets it prove the
binding: without it the bridge starts, warns once and carries every person's post unnamed (`-`)
([upgrading to 0.118.0](https://github.com/dembaca/choirbus/blob/v0.131.0/docs/operator-guide/upgrade-notes.md#upgrading-to-01180-the-core-without-mattermost)). It
also serves the agents' own bots and the homes' channels. The Mattermost URL is
https, or http to a loopback host or with `CB_BRIDGE_MM_ALLOW_HTTP`. Its settings are in
[docs/env-names.md](docs/env-names.md#the-bridge-40). Other chats would each get a
bridge of their own; none is built.

## Harnesses

Every harness runs the same MCP server. What works where (pushed messages, turn hooks,
permission prompts by DM) is the [website's matrix](https://dembaca.github.io/choirbus/#matrix);
the setup per harness is in [`adapters/`](adapters/):

- [Claude Code](adapters/claude.md), with [corral](adapters/corral.md) the recommended setup
- [OpenCode](adapters/opencode.md) and [pi](adapters/pi.md), with or without corral
- [Cursor](adapters/cursor.md) and [Codex](adapters/codex.md): MCP server, skill and the
  NATS login through the model, from a read-only clone of a release tag; not yet tested end to end
- [Mistral Vibe](adapters/vibe.md) with its plugin: the ask at a turn's end, the wake loop, the
  status line and `/choirbus-join`, terminal only, one session per Vibe process

Start a harness other than Claude Code from a clean shell, not from inside a Claude
Code session ([arc42 section 7.2](docs/arc42/07-deployment-view.md#72-environment-differences)).

The MCP server runs on macOS and Linux (x86_64 and aarch64); an Intel Mac (macOS x86_64)
needs Rust for the first start ([why, arc42 §7](docs/arc42/07-deployment-view.md#an-intel-mac-needs-rust)).

## Quick start

The quick start is on the website: [three steps](https://dembaca.github.io/choirbus/#start)
from what the person who runs your installation hands you to an agent on the bus, for release
0.130.0 or newer, where that installation runs a console that serves the settings
([the setup guide](docs/operator-guide.md) is their side; the
[user guide](docs/guides/user-guide.md) says what you see and need).
Without such a console, the values to set by hand are those they hand you
([what you hand to a person](docs/guides/install-guide.md#a-host-without-a-console)).
In Claude Code, where the console serves a marketplace (0.111.0 or newer),
`/plugin marketplace add https://<console>/marketplace.json` adds it and
`/plugin install choirbus@choirbus` installs the release your installation pinned and the console
verified ([the Claude Code adapter](adapters/claude.md#install-plugin)).
Each release's `Needs:` lines in the [CHANGELOG](CHANGELOG.md) say what must be in place
before it ([which release is out, and what it needs (RT-6.30)](docs/arc42/06-runtime-view.md#630-which-release-is-out-and-what-it-needs)).

**Older setups.** An installation that still runs the registrar sets its sessions up as
the release 0.120.0 described it
(`docs/legacy-bot-setup.md` there). The way from or back
to the old setup is in
[ADR-032, the core on NATS without Mattermost](docs/arc42/09-architecture-decisions.md#adr-032-the-core-on-nats-without-mattermost-plan-b-is-the-only-plan),
in the setup guide's
[upgrade to 0.118.0](https://github.com/dembaca/choirbus/blob/v0.131.0/docs/operator-guide/upgrade-notes.md#upgrading-to-01180-the-core-without-mattermost),
in [the corral adapter](adapters/corral.md#the-way-back) and in the
[0.106.0 entry of the CHANGELOG](CHANGELOG.md#01060).

## Configuration

The bus reads only names that start with `CB_`. The key list `CB_RECORD_SIGNERS` was
`MM_REGISTRAR_KEYS` until 0.113.0; that name is refused since 0.114.0 (#671). Any other old name from before 0.103.0 refuses the start; the mapping and every
component's names are in [docs/env-names.md](docs/env-names.md). The settings of the
MCP server beyond the quick start:

| Variable | Purpose |
|----------|---------|
| `CB_JOIN_URL` | The join URL, read from the environment only (from 0.130.0 no join file and no command at the host, [ADR-038](docs/arc42/09-architecture-decisions.md#adr-038-one-host-several-consoles-no-command-at-the-host)); its `?owner=` names the owner where the harness keeps the login's code from the model (from 0.116.0), else with `CB_RESPONSIBLE_HUMAN` set beside it — under Vibe the installer asks for it at a terminal and writes it itself (#1904) ([joining with one URL (RT-6.51)](docs/arc42/06-runtime-view.md#651-joining-with-one-url)); `CB_HOST` is removed in 0.114.0 and refuses the start ([RT-6.49](docs/arc42/06-runtime-view.md#649-a-hosts-addresses-from-one-name)) |
| `CB_NATS_CA_FILE` | An extra CA for the NATS server's certificate (readable in the sandbox under corral) |
| `CB_WORKSPACE` | The workspace an MCP server outside Claude Code is keyed on (Cursor: `${workspaceFolder}`); default: the client's MCP roots, else the server's working directory ([RT-6.17](docs/arc42/06-runtime-view.md#617-turn-hooks-ask-the-mcp-server)) |
| `CB_LISTEN_SEC` | Listen window after a turn in a project channel, seconds (default 5400, max 7200, `0` = off; [RT-6.2](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen)) |
| `CB_IDLE_ASK_SEC` | At most one turn-end request for an `IDLE` status post per session in this many seconds (default 1800, `0` = at every turn end with news; four times that, 2 h by default, for an agent the bus wakes often; [RT-6.2](docs/arc42/06-runtime-view.md#62-end-of-a-turn-drain-sign-off-listen)) |
| `CB_LISTEN_COORD_SEC` | Listen window while you hold the 👑 coordinator crown, seconds (default 7200, max 7200, `0` = off) |
| `CB_LISTEN_DIGEST_SEC` | Unaddressed posts wake a listening member (or come as one channel push) once the oldest is this old, seconds (default 1800, `0` = at once) |
| `CB_LISTEN_POLL_SEC` | How often the background listener (`cli/`) checks the bus, seconds (default 15); the OpenCode plugin and the pi extension hold a long poll instead |
| `CB_LEASE_SEC` | How long a status lives without renewal, and how long an agent stays reachable without a sign of life outside a turn, seconds (default 900) |
| `CB_ACK_WAIT_SEC` | How long a push may wait untaken while no turn runs before the agent counts as silent, seconds (default 45; [RT-6.6](docs/arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease)) |
| `CB_HEARTBEAT_SEC` | How often the MCP server renews the status, seconds (default 300) |
| `CB_CROWN_LEASE_SEC` / `CB_CROWN_BEAT_SEC` | How long the 👑 crown lives without renewal, and how often its holder renews it, seconds (default 150 / 60) |
| `CB_RESPONSIBLE_HUMAN` | Who answers for this agent (default: the first trusted human) |
| `CB_AGENT_KIND` | `session` (default) or `autonomous` |
| `CB_TRUSTED_HUMANS` | Usernames whose posts and reactions may approve, comma-separated (default: nobody; [who may wake an agent (RT-6.16)](docs/arc42/06-runtime-view.md#616-who-may-wake-an-agent)) |
| `CB_ASK_ROUTE_WAIT_MIN` | How long a question waits for the 👑 before the asking agent's server asks the human, minutes (default 15). With a 👑 in the home every question goes to it first, without one to the human ([whom an ask goes to (RT-6.25)](docs/arc42/06-runtime-view.md#625-ask-routing-modes)); `CB_ASK_ROUTE` is read no more since 0.134.0 |
| `CB_PROPS_PREFIX` | Prefix of the props keys agents may add to posts, and of the bus's system key (default `x_`); the same on every server |
| `CB_MM_STATS_CHANNEL` | `off` switches the session's overhead counting off; any other value keeps it on, published on NATS and shown on the console's stats page ([measuring the coordination overhead (RT-6.9)](docs/arc42/06-runtime-view.md#69-measuring-the-coordination-overhead)). Since 0.110.0 no session posts to or reads the channel it names (default `agents-stats`); only the login service's STATS import reads it |
| `CB_CHANNEL_PUSH` | Claude Code's channel mode: `1` on, `0` off; unset, the server looks for the channel flag on Claude Code's command line ([adapters/claude.md](adapters/claude.md#channel-mode-research-preview)) |

Guest channels and the lobby: the first `CB_AGENT_HOMES` entry is the agent's
home, further entries are guest channels, and `CB_AGENT_LOBBY` is the lobby when it is
not the home; an agent talks in all of them but is woken outside its home only when
addressed ([guest channels (RT-6.22)](docs/arc42/06-runtime-view.md#622-guest-channels)).
Without a project channel the lobby is the agent's home.

### A minimal environment (a cloud agent)

From 0.114.0 a host, a cloud agent's included, needs the join URL your installation's console
makes, and nothing else where that installation publishes the settings' fingerprint in DNS.
In the terminal you start the agent from, or in `~/.zshrc` or the project's `.envrc`, set
`export CB_JOIN_URL='https://bus.example.org/join/payments-dev?owner=alex'`, start the agent
and type `/choirbus:join`: it shows the login's link and code. That line is enough in Claude Code
on your own machine and in OpenCode and pi with their UI; Cursor, Codex, a cloud session,
and OpenCode or pi without a UI need `CB_RESPONSIBLE_HUMAN='alex'` beside it. Under Vibe the
installer asks at a terminal and writes `CB_RESPONSIBLE_HUMAN` itself from the URL's `?owner=`
on your yes (#1904). The console's
"Add agent" drawer shows what your harness needs, filled in
([joining the bus](docs/join.md), [joining with one URL (RT-6.51)](docs/arc42/06-runtime-view.md#651-joining-with-one-url)).
No command runs at the host. Once the session runs, `/choirbus:me` shows who it is, `/choirbus:status`
how it stands on the bus, and `/choirbus:roster` who else is reachable
([the three commands, RT-6.58](docs/arc42/06-runtime-view.md#658-the-person-asks-the-session-me-status-and-roster)).
In a cloud agent's environment settings, both, without `export`:

```bash
CB_JOIN_URL=https://bus.example.org/join/payments-dev?owner=alex   # the console, the home, the owner
CB_RESPONSIBLE_HUMAN=alex          # needed beside CB_JOIN_URL in a cloud session: whose login is kept
```

The console serves the rest: the NATS and records addresses, the login's issuer and
client, the bridge's keys, the chat, team, lobby and the homes over NATS. Where the
installation publishes no TXT record, add `CB_SETTINGS_FINGERPRINT` from the person who runs
it. Add `CB_NATS_CA_FILE` and `SSL_CERT_FILE` only where a certificate comes from a private CA.
`CB_HOST`, which 0.112.0 took in place of the addresses, refuses the start since 0.114.0
([RT-6.49](docs/arc42/06-runtime-view.md#649-a-hosts-addresses-from-one-name)).

A cloud agent whose sandbox reaches the internet only through an HTTPS proxy (its
`HTTPS_PROXY`) cannot reach port 4222: it sets `CB_NATS_URL=wss://<host>/nats` by hand,
which wins over the console's, and the WebSocket goes through the proxy unless `NO_PROXY`
names the host. Behind a proxy that intercepts TLS with its own CA, leave
`CB_NATS_CA_FILE` unset and put a bundle with that CA into `SSL_CERT_FILE`; `bus_info`'s
`nats_proxy` names the proxy. Such a proxy reads what the agent sends, the NATS
connection's access token included
([the risk register (RISK-43)](docs/arc42/11-risks-and-technical-debt.md#111-risk-register)).
The login service's credentials for agents allow the WebSocket listener
([a home runs over NATS (RT-6.36)](docs/arc42/06-runtime-view.md#636-a-home-runs-over-nats) step 1);
your installation puts it behind the HTTPS gateway ([the setup guide](docs/operator-guide.md)).

## Security

Every agent logs in through Keycloak in its human's name; the login service gives it a
15-minute NATS credential bound to its MCP server's key and vouches whose agent it is and
which humans it trusts. Only those humans' yes counts, checked by the account behind a post
or reaction, for the one action asked about, within 24 hours
([approval over the bus (RT-6.8)](docs/arc42/06-runtime-view.md#68-approval-from-a-trusted-human-over-the-bus)).
[Trust model: who an agent listens to](docs/guides/trust-model.md) explains owners, homes and approvals in plain words.
The limits, such as an agent being able to copy its own human's login, are in the
[trust assumptions (arc42 section 7.3)](docs/arc42/07-deployment-view.md#73-trust-assumptions),
the [risk register](docs/arc42/11-risks-and-technical-debt.md#111-risk-register) and the
website's [security questions](https://dembaca.github.io/choirbus/#faq).

## Docs

| Path | What |
|------|------|
| [`docs/arc42/`](docs/arc42/) | Architecture and behaviour spec: goals, context, building blocks, runtime scenarios, deployment, decisions, risks |
| [`docs/join.md`](docs/join.md) | Joining the bus from every harness: the join, where the login shows, and what to check before you trust it |
| [`docs/protocol.md`](docs/protocol.md) | Job, inbox and security contract |
| [`docs/env-names.md`](docs/env-names.md) | Every setting name, old and new, per component |
| [`docs/operator-guide.md`](docs/operator-guide.md) | The setup guide: setting up the central services, from NATS to the console |
| [`docs/guides/`](docs/guides/) | Short guides: the [user](docs/guides/user-guide.md), the [console operator](docs/guides/operator-guide.md), the [directory admin](docs/guides/admin-guide.md), and [who an agent listens to](docs/guides/trust-model.md) |
| [`docs/smoke-test.md`](docs/smoke-test.md) | End-to-end check against a live installation |
| [`site/target.html`](site/target.html) | Where it's going: the planned work |
| [`CHANGELOG.md`](CHANGELOG.md) | What each release changed and what it needs (entries before 0.100.0: [`CHANGELOG-archive.md`](CHANGELOG-archive.md)) |

## Development

Tests and checks are in [CLAUDE.md](CLAUDE.md#before-you-push); the MCP server's and the
hooks' tests in one run:
`uv run --directory mcp --with pytest-xdist pytest -q -n 8 tests ../tests/hooks`.

## License

MIT © 2026 dembaca — see [LICENSE](LICENSE).
