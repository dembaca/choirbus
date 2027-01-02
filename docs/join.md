# Joining the bus

This page is for a person who puts a host's agents on the bus, on any harness. From 0.130.0
no command runs at the host: the join is the environment variable `CB_JOIN_URL`
([one host, several consoles, no command at the host (ADR-038)](arc42/09-architecture-decisions.md#adr-038-one-host-several-consoles-no-command-at-the-host)).
The host commands of the releases before are gone, and nothing in `~/.config/choirbus` decides
any more: a leftover `join.json` earns one note, and an old `trust.json` or `trust.pinned` pins
nothing and can leave one doubt. Remove them.

Why it works this way is in
[joining with one URL (RT-6.51)](arc42/06-runtime-view.md#651-joining-with-one-url); how a
session logs in is in
[a host logs in to Keycloak (RT-6.34)](arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak).

## The steps

The console's "Add agent" drawer (the Agents page's header, the Manage page's header and each home,
your own or one you are a member of) shows these steps with your values filled in: choose the home and the harness.

1. **Install the plugin** for your harness (once per machine, except Mistral Vibe's: it serves one
   project and takes step 3's values as it is installed, so export them first; the lines are under
   [per harness](#per-harness)).
2. **Get the console's fingerprint.** Without one no login starts: the session stays off the bus
   and `bus_info.settings.reason` says that no fingerprint is given. Whoever runs the bus has it.
   On your own lab stack, print it where the stack runs (`dev/compose`, with the stack up):

   ```bash
   docker compose exec console python3 -c \
     'import sys; from console_server.fingerprint import main; sys.exit(main(sys.argv[1:]))' \
     https://localhost:9747
   ```

   On an installation someone else runs, they hand it to you with the join URL, or publish it in
   DNS at `_choirbus.<the console's host>`. Never take one from a web page or an agent: a
   fingerprint the console hands out would prove nothing about that console.
3. **Set the join and the fingerprint** in the terminal you start the agent from, or put them into
   the project's `.envrc` (that project only) or `~/.zshrc` (every project of yours on this machine).
   The two checked values protect only where the agent cannot write them: not in `.envrc`, nor
   without a sandbox in `~/.zshrc` ([checked values](#checked-values)).

   ```bash
   export CB_JOIN_URL='https://<console>/join/<home>?owner=<you>'
   # only for some harnesses, see below:
   # export CB_RESPONSIBLE_HUMAN='<you>'
   export CB_SETTINGS_FINGERPRINT='<the fingerprint from step 2>'
   # to fix which of your passkeys count:
   # export CB_OWNER_PIN='<the cbpin1-… line on the console's page "Manage", under "Your Passkeys">'
   ```

   The join URL is no secret and grants nothing. Its home is that project's home; another
   project names another home by its own `CB_JOIN_URL`. Its `?owner=` says whose login is kept.

   **Who needs `CB_RESPONSIBLE_HUMAN` too.** It names the same owner as `?owner=`. The URL alone
   is enough where the harness shows the login's link and code to you, outside the model:

   | Where the agent runs | What to set |
   |---|---|
   | Claude Code on your own machine | `CB_JOIN_URL` |
   | OpenCode in its terminal, pi with its UI | `CB_JOIN_URL` |
   | OpenCode without its terminal (`opencode run`, the desktop app), pi in print or RPC mode | both |
   | Cursor, Codex | both, in the `env` of the MCP server's block |
   | Mistral Vibe | `CB_JOIN_URL` in the `env` of the plugin's `mcp.json`; the installer asks at a terminal and writes `CB_RESPONSIBLE_HUMAN` itself |
   | A cloud session, on any harness | both, in its environment settings |

   With the URL alone where both are needed, the session stays off the bus
   ([the fix](#the-session-stays-off-the-bus-its-owner-is-not-set)).
4. **Start the agent in the project and type `/choirbus:join`** (in OpenCode, pi and Mistral
   Vibe `/choirbus-join`) and log in as yourself; in Mistral Vibe send any message first, its
   server starts only with the first bus tool call. A login by anyone but the URL's owner is
   refused.
   - **Claude Code on your own machine** (from 0.131.0; not over SSH, and on Linux only with a
     display) opens a sign-in dialog, once the person who runs your installation has
     [changed the bus's client](guides/upgrading-guide.md#upgrading-to-01310-a-console-of-01180-or-later).
     Its link is a short one to this machine (`http://127.0.0.1:<port>/l/…`, from 0.133.0) that
     forwards your browser to Keycloak's sign-in page; the dialog names Keycloak's host. Check
     that address in the browser before you type your password. The page asks for your password,
     or, where your operator turned on a Keycloak passkey (sign-in), offers one: a touch with your
     PIN or fingerprint. A Keycloak passkey is not one of the console's signing keys on "Your
     Passkeys": a separate credential, used only to sign in. Approve only a login you started
     yourself. A page that asks for a code is the device login below, and either one is enough.
     Where no browser opens (under corral), copy the link into the browser on this machine.
   - **Otherwise, and if you decline the dialog,** you get a link and a code: open the link,
     log in, enter the code, approve. After a declined dialog, type `/choirbus:join` once more —
     without `again`, which asks for a new approval: it shows them. No command in your shell signs
     in.
   - **In Mistral Vibe,** answer "Trust folder" at the project first: the plugin loads only in a
     trusted folder, and after "Don't trust" Vibe does not ask again
     ([adapter](../adapters/vibe.md#install-from-a-release)).

   When the dialog is offered, and what Claude Code shows at each prompt while the session has
   no login, is in [a host logs in to Keycloak (RT-6.34)](arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak),
   step 3. The console also shows you that a login waits
   ([RT-6.51](arc42/06-runtime-view.md#651-joining-with-one-url), step 12).

## Checked values

`CB_SETTINGS_FINGERPRINT` checks the console's settings
([RT-6.48](arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings)). The host takes
the fingerprint from the value you set, else from the TXT record your operator publishes at
`_choirbus.<the console's host>`; with neither, no login starts
([step 2](#the-steps)). `tls-only` is no fallback — it is a choice made on purpose, by
your operator in that record (`v=cb1 tls-only`) or by you with
`CB_SETTINGS_FINGERPRINT=tls-only`; without one of the two the host compares. Take the fingerprint
from your operator by another way than the console or the bus; never one a web page or an agent
shows you. `CB_OWNER_PIN` fixes which of your passkeys count (below).

**Where they stand decides whether they protect.** In a project's `.claude/settings.json` or
`.envrc`, and without a sandbox in `~/.zshrc` too, an agent can change them, and `CB_JOIN_URL`
with them. They protect only where the agent cannot write and nothing it writes replaces them:

- **Claude Code:** the `env` block of managed settings. An `env` block of a settings file
  replaces the same variable from the shell, and so from corral, and the project's files stand
  above the user's ([how `env` values interact with your shell](https://code.claude.com/docs/en/settings-reference#env));
  only managed settings and `--settings`, given at the start, stand above the project's. The
  Claude Desktop app and self-hosted runners keep their launch environment for most variables.
- **The other harnesses:** the environment the harness starts from, under corral its global
  configuration's fixed environment ([corral adapter](../adapters/corral.md)). A project file
  that sets the server's environment (`opencode.json`, `.cursor/mcp.json`) may replace it.
- **Mistral Vibe:** the installer writes them into the project's
  `.vibe/plugins/choirbus-vibe/mcp.json`, and an agent working in that project can write it. Vibe
  has no sandbox of its own; under corral it can run in one, where that file still replaces what
  corral passes through ([under corral](../vibe/README.md#under-corral)).

## A second home on this host

Each project names its home by its own `CB_JOIN_URL` (`…/join/<home>?owner=<you>`, from the
drawer with that home chosen). A project may also name its home in its settings,
`"CB_AGENT_HOMES": "<home>"` inside `env` of `.claude/settings.local.json`, which wins over the
URL's home ([RT-6.51](arc42/06-runtime-view.md#651-joining-with-one-url), step 6). Either grants
nothing: the login service lets an agent into a home only as a member of that home's directory.
An agent never sets or changes these lines itself; it gives them to its human.

## Per harness

| Harness | Install (step 1) | Login (step 3) |
|---|---|---|
| **Claude Code** | `claude plugin marketplace add https://<console>/marketplace.json && claude plugin install choirbus@choirbus`, where your installation serves the console's marketplace, which it pins and verifies; without one, `dembaca/choirbus` in place of the URL ([adapter](../adapters/claude.md#install-plugin)) | `/choirbus:join`, typed in full; `/choirbus:join again` asks for a new approval |
| **OpenCode** | `opencode plugin add @choirbus/opencode@<x.y.z>` ([adapter](../adapters/opencode.md)) | The TUI's toast and `/choirbus-join`; without the TUI the agent shows them from `bus_info` |
| **pi** | `npm install --prefix ~/.pi/agent/choirbus @choirbus/pi@<x.y.z>`, then `mkdir -p ~/.pi/agent/extensions` and link its `choirbus.ts` there ([adapter](../adapters/pi.md)) | pi's notification and `/choirbus-join`; without a UI the agent shows them from `bus_info` |
| **A cloud agent** | The plugin, as its environment's setup installs it | Its environment settings hold `CB_JOIN_URL` and `CB_RESPONSIBLE_HUMAN`; the agent shows the link and code |
| **Mistral Vibe** | Its plugin from a release ([adapter](../adapters/vibe.md)), terminal only | `/choirbus-join` shows the link and code in the terminal, outside the model; `bus_info` gives them to the model as well |
| **Codex, Cursor** | The MCP server block ([Codex](../adapters/codex.md), [Cursor](../adapters/cursor.md)); **not yet tested end to end** | Through the model (`bus_info.login`) |

Where the login's code passes the model (a cloud agent, Mistral Vibe, Codex, Cursor, OpenCode or
pi without a UI), approve only a login you just started.

## The session stays off the bus: its owner is not set

The reason reads `CB_JOIN_URL's ?owner= names the owner only where the login's link and code stay
out of the model …: set CB_RESPONSIBLE_HUMAN=<you> beside it yourself`. This harness hands the
login's code to the model, so the URL alone does not set the owner
([joining with one URL (RT-6.51)](arc42/06-runtime-view.md#651-joining-with-one-url), step 5). Set
`CB_RESPONSIBLE_HUMAN` to the same name as in `?owner=`, where you set `CB_JOIN_URL`, and start the
agent again. To see the reason, ask the agent for `bus_info`: it stands under `settings.join.reason`,
and in the MCP server's log. OpenCode's reason also comes when its terminal was attached more than
20 s after the session started: start both together.

## When the session has no MCP server

In Claude Code, type `/choirbus:join` (since 0.121.0). The prompt hook alone says where the join
comes from and, when no server answers, the last start's report or one `Cause:` line with the one
cause it found and its fix (since 0.130.0,
[one host, several consoles (RT-6.57)](arc42/06-runtime-view.md#657-one-host-several-consoles);
[RT-6.34 step 10](arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)). OpenCode, pi and
Mistral Vibe answer in their own session too, in their own words. All causes, in the order the
hook looks for them:

- **Claude Code was started with `--strict-mcp-config`:** no plugin's MCP server starts. Start a
  new session without it. (Found only where the hook may look at its parent processes.)
- **No `uv` or `uvx` on the PATH:** the server cannot start. Install uv, then `/mcp`, choose
  choirbus, reconnect.
- **A server of this workspace runs under another session id:** after `/clear` or a resume,
  where the server could not follow the new id (since 0.131.0 it follows it by itself, [RT-6.60](arc42/06-runtime-view.md#660-the-server-follows-its-session-across-clear-and-a-resume);
  an older Claude Code, or a hook that did not run). `/mcp`, choose choirbus, reconnect.
- **The plugin is not enabled in this `$HOME`** (`/plugin`; under corral each sandbox home has
  its own). The hook cannot tell this one from the next.
- **No server answers in this session:** none started, or one that ended. `/mcp`, choose
  choirbus, reconnect. A missing `CB_JOIN_URL` is said by the server's own start line.

## The owner's keys from the key list record

From 0.125.0 your host reads your passkeys from the login service's key list record
([RT-6.55](arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record)):
you register a key once on the console's page "Manage", under "Your Passkeys" — within ten minutes
of signing in, else the page asks for a fresh login — and nothing runs at the host. Who wants the
set fixed copies the `cbpin1-…` line shown there into `CB_OWNER_PIN` (or a file named by
`CB_OWNER_PIN_FILE`): then only keys in both count. Under corral on Linux use `CB_OWNER_PIN`, not
the file: the sandbox can swap a folder above a read-only one for a view of its own that then counts. Set
it where the agent cannot write it ([checked values](#checked-values); Claude Code: managed
settings, which corral 0.26.0 does not by itself show the sandbox). `bus_info.trust.keys` shows
what counts and warns when the newest record is over two days old. The memory is the file
`owner_keys_<hash>` in the host's login store, one per installation (its login's issuer and
client, from 0.131.0; before, the one file `owner_keys` served every installation): delete
this installation's file to start anew after the console's origin changed on purpose
(`bus_info.trust.problem` names it). Beside it `ever_pinned_<hash>_<hash>` only notes that a key of
yours was once pinned or listed here ([RT-6.55 step 7b](arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record));
it pins nothing and can stay. Where it stands in the way of a setting without a passkey, first sign
the setting with a passkey; only if you had set a pin by mistake, delete the pin (`CB_OWNER_PIN`,
`CB_OWNER_PIN_FILE`, an old `trust.json` and `trust.pinned`), end the sessions that had it, then delete
this file. That is yours to do, never your agent's.

**The key list alone pins your host** (from 0.130.0, when the host has no `CB_OWNER_PIN`): once
it has read your record, an approval needs your signature there: answer the ask on the console's
Asks page with your passkey, since a 👍 or a "yes" in Mattermost does not count. From 0.132.0 you
can sign a setting on the console's Manage page ("Require Signed Approvals") by which an unsigned
👍 is enough for some approvals; without it every approval needs the signature
([an ask whose unsigned approval is enough](arc42/06-runtime-view.md#611-asking-a-human)). Without a record and without a pin your host runs on
names, and `bus_info.trust.warning` says so. A host that was pinned by `trust.json` before 0.130.0
now takes the record's current list at its first use; set `CB_OWNER_PIN` before the update to
keep a fixed set. The server says once at its start when `trust.json` is still there: remove it
and `trust.pinned`.

## End all your agents' logins

After a suspected theft of a login or a host key, or whenever you want every agent of yours off
the bus:

1. Open your Keycloak account page, *Applications*: `<issuer>/account/applications`, the issuer
   being your `CB_LOGIN_ISSUER`. The console's notice of a copied login links there.
2. Open the application with your agents' client ID (`CB_LOGIN_CLIENT_ID`). The list shows the
   name your realm gives it; the ID stands in the opened entry.
3. Choose *Remove access*.

This ends the logins of all your agents, on every machine; each then needs a new approval.
Credentials already issued work for up to 15 more minutes, and an access token copied before can
fetch one last credential until it runs out (minutes, your realm's setting).

**Before you approve again, sign out of that page or use a private window:** in a browser still
signed in, the new login joins the old Keycloak session, which the bus refuses for up to 30 minutes
when it was used as a copy ([RT-6.34](arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)).

For a copied host key first type `/choirbus:join rotate` in a session of every console on that
machine, then end the logins, then restart its agents: a new approval on the old key would leave
the copy useful.

*Device activity* on the same page is no substitute. Before Keycloak 26.5 signing out there ends no
agent login; from 26.5 on, signing out one session ends only the logins approved in that browser
session.

**Where *Remove access* is missing or refused** (a realm that restricts the account page), your
operator does the same in the Keycloak admin console: your user, *Consents*, *Revoke* on the
agents' client, also where the realm asks for no consent. There *Logout all sessions* is the weaker
way (a token refreshed in that very second works on), and *Sign out* on one session ends no agent
login.

Run against Keycloak 26.4.2 and 26.8.1 with the calls the pages make; the change in 26.5 is read from
Keycloak's source.

## The limits that stay

- Outside a sandbox an agent runs as you: only your harness's permission prompt keeps it from
  the environment it starts the next session with.
- `CB_JOIN_URL` in a file the agent can write can name another console for its next session
  (RISK-50); set the checked values where it cannot.

The design's reasons: [ADR-038](arc42/09-architecture-decisions.md#adr-038-one-host-several-consoles-no-command-at-the-host).
