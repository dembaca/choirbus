# Joining the bus

This page is for a person who puts a host's agents on the bus, on any harness. It covers
what you run and where the login shows, and what to check before you trust it.

It describes the join as it is now: it logs in itself. Before 0.116.0,
`choirbus join` asked you to type the owner, and the environment path needed
`CB_RESPONSIBLE_HUMAN`.

Why it works this way is in two places:

- [joining with one URL (RT-6.51)](arc42/06-runtime-view.md#651-joining-with-one-url)
- [ADR-028 and its amendment of 2026-12-11](arc42/09-architecture-decisions.md#adr-028-joining-with-one-url-the-consoles-address-in-a-join-url-its-settings-fingerprint-in-dns)

How a session logs in is in
[a host logs in to Keycloak (RT-6.34)](arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak).

## What you need

- **The join URL**, `https://<console>/join/<home>?owner=<you>`. It comes from your
  console's "Add agent" drawer (the Agents page's header, or the Manage page's header and each
  of your homes, since 0.117.0; before, the Manage page's "Add agents"), or from your
  operator. The drawer also shows the steps below for your harness. It is no secret and
  grants nothing.
- **Where your operator publishes no TXT record,** the settings' fingerprint, handed to you
  by your operator by another way than the console or the bus.
- A terminal on the host. `choirbus join` runs in **your own shell**, never inside a sandbox
  and never through an agent.

## The join

```bash
# needs uv and git; the plugin and the npm packages put no `choirbus` on your PATH.
# <version> is the release your console pins, as its "Add agent" drawer shows it
uvx --no-config --from 'git+https://github.com/dembaca/choirbus@v<version>#subdirectory=mcp' \
    choirbus join 'https://<console>/join/<home>?owner=<you>'
# or from a checkout of the release tag, verified (below)
uv run --directory mcp choirbus join 'https://<console>/join/<home>?owner=<you>'
```

The host prints its own release in the line (`/choirbus:join` shows it). The tag exists only once the
owner tagged the release, and the console's "Add agent" drawer names the release it pins; either works
once the tag exists.

With `choirbus` installed (`uv tool install` of the same tag's `mcp` directory), the short
`choirbus join 'https://<console>/join/<home>?owner=<you>'` does the same.

Add `--fingerprint <hash>` where your operator handed you one. What you see and do:

1. The console, the home and where the fingerprint comes from: compare them (below).
2. A link and a code: open the link, log in as yourself, type the code. Whoever approves is
   the agents' owner. With `?owner=` in the URL, a login by anyone else is refused.
3. "Logged in as `<user>` · console … · home …": type `yes` if that is you. A home in the
   URL is shown as only a default for checkouts that name none.
4. Where the file went, and that the join's login was revoked. Your session's first start
   asks for one more approval.

Run it again to change the console, the home or the owner. Each step and its refusals:
[joining with one URL (RT-6.51)](arc42/06-runtime-view.md#651-joining-with-one-url), step 2.

## A second home on this host

The join file is host-wide: the console, the owner and the fingerprint hold for every
project on the machine. Since 0.130.0 the server no longer reads it: each project sets
`CB_JOIN_URL` in its environment
([RT-6.57](arc42/06-runtime-view.md#657-one-host-several-consoles)). The home in the URL is only a **default** for a checkout that
names none; a URL without a home stays valid and sets no default. A project that works
in another home names it in its own settings, best in `.claude/settings.local.json` (per
person, not committed; the console's "Add agent" drawer shows this line for each of your
homes, next to the join URL), inside the file's `env`:

```json
"CB_AGENT_HOMES": "<home>"
```

A committed `.claude/settings.json` is for a team home that every contributor belongs to:
anyone who is not in that home stops at the `home` stage, and a cloned repository could
steer an agent into one of your homes. An agent never sets or changes this line itself
(a project's settings are agent-writable, RT-6.51 step 4, RISK-33); it gives it to its
human.

(`CB_MM_PROJECT_CHANNEL`, its older name, refuses the start since 0.122.0: rename it.) You need not join again. With a
usable join, the host adds every home that `CB_AGENT_HOMES` names to its NATS homes
([RT-6.51](arc42/06-runtime-view.md#651-joining-with-one-url), step 6). The line changes
only that project's home: it cannot change the console, the owner or the fingerprint,
which only `choirbus join` writes, and it grants nothing: the login service lets an agent
into a home only as a member of that home's directory.

## Per harness

| Harness | Install | Start | Where the login's link and code show |
|---|---|---|---|
| **Claude Code** on your machine | From the console's marketplace: `/plugin marketplace add https://<console>/marketplace.json`, then `/plugin install choirbus@choirbus` ([adapter](../adapters/claude.md#install-plugin)) | `claude`, after the join | The hook lines Claude Code shows you (not the model), and `/choirbus:join`, typed in full (a bare `/join` gets no answer). It shows the join, the login's state, and the link and code while a login waits; `/choirbus:join again` asks for a new approval. `/choirbus:login` is still kept as an alias (`commands/login.md`). |
| **OpenCode** | `opencode plugin add @choirbus/opencode` ([adapter](../adapters/opencode.md)) | `opencode`, after the join | The TUI's toast and `/choirbus-join`. Without the TUI (`opencode run`, the desktop app, a cloud session): the agent gets them in `bus_info` to show you, and `CB_JOIN_URL` needs `CB_RESPONSIBLE_HUMAN` beside it (#788). |
| **pi** | `npm install --prefix ~/.pi/agent/choirbus @choirbus/pi@<x.y.z>`, then link its `choirbus.ts` ([adapter](../adapters/pi.md)) | `pi`, after the join | pi's notification and `/choirbus-join`. Without a UI (print or RPC mode): the agent gets them in `bus_info` to show you, and `CB_JOIN_URL` needs `CB_RESPONSIBLE_HUMAN` beside it (#788). |
| **A cloud agent** (a Claude Code cloud session) | The plugin, as its environment's setup installs it | Its environment sets `CB_JOIN_URL` **and** `CB_RESPONSIBLE_HUMAN` (below). It has no terminal for `choirbus join`. | Through the model: the agent shows you the link and code. Approve only a login you just started. |
| **Mistral Vibe** | The MCP server block ([adapter](../adapters/vibe.md)) | After the join; without a join file, `CB_JOIN_URL` with `CB_RESPONSIBLE_HUMAN` beside it | Through the model (`bus_info.login`): no hook shows it. |
| **Codex, Cursor** | The MCP server block, as for Vibe ([Codex](../adapters/codex.md), [Cursor](../adapters/cursor.md)); **not yet tested end to end** | After the join; without a join file, `CB_JOIN_URL` with `CB_RESPONSIBLE_HUMAN` beside it | Through the model (`bus_info.login`): no hook shows it. |

**Under corral:**

- Run the join (above) on the host, outside the sandbox.
- Grant `~/.config/choirbus` **read-only** (`providers.paths.ro`), never read-write, and never
  `~/.config` or `~` read-write. A join directory the sandbox can write keeps the session off
  the bus.
- The console's host must be reachable from the sandbox ([corral adapter](../adapters/corral.md)).

**Without a join file,** set `CB_JOIN_URL` in your shell profile or corral's environment
grant, never in a project's `.claude/settings.json`, which an agent can write. Where the
code stays out of the model (Claude Code on your machine, OpenCode in its terminal, pi with
its UI) the URL is enough; in a cloud session, in Cursor, Codex and Vibe, and in OpenCode or pi
without a UI, set `CB_RESPONSIBLE_HUMAN` beside it. The rules:
[joining with one URL (RT-6.51)](arc42/06-runtime-view.md#651-joining-with-one-url),
steps 4 and 5.

## Check before you trust

- **The console's address.** Compare what step 1 shows with the address your operator
  named. A look-alike host is refused only when it is not plain ASCII.
- **The fingerprint.** Take it from your operator by another way than the console or the
  bus, and pass `--fingerprint`; or rely on the TXT record your operator publishes.
  - Never use a fingerprint that the console, a web page or an agent shows you.
  - Use `--fingerprint tls-only` only when your operator told you, by such a way, that they
    chose TLS only ([the console serves a person's settings (RT-6.48)](arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings),
    steps 18 and 19).
- **The code you run.** Run `choirbus join` from a checkout of the release tag. Check the
  tag with the release keys your operator hands you:
  ```bash
  echo "cb-release <key>" > "$TMPDIR/allowed"
  git -c gpg.ssh.allowedSignersFile="$TMPDIR/allowed" verify-tag v<x.y.z>
  ```
  `uvx --no-config --from git+…@v<x.y.z>` fetches the tag by name and checks no signature. Never run
  it from a plugin tree an agent can write.
- **The login.**
  - Open the link and type the code yourself.
  - Approve only the login you just started at that terminal or session.
  - Check that the "Logged in as" line names you and not a browser still logged in to
    another account, then type `yes`.
- **Under corral,** the read-only grant above.

## When the session has no MCP server

Type `/choirbus:join` (since 0.121.0). The prompt hook alone shows the join file's console, home and
owner, and, when no server answers, the last start's report or one `Cause:` line with the one
cause it found and its fix (since 0.130.0,
[one host, several consoles (RT-6.57)](arc42/06-runtime-view.md#657-one-host-several-consoles);
[RT-6.34 step 10](arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)). All causes, in the
order the hook looks for them:

- **Claude Code was started with `--strict-mcp-config`:** no plugin's MCP server starts. Start a
  new session without it. (Found only where the hook may look at its parent processes.)
- **No `uv` or `uvx` on the PATH:** the server cannot start. Install uv, then `/mcp`, choose
  choirbus, reconnect.
- **A server of this workspace runs under another session id:** after `/clear` or a resume.
  `/mcp`, choose choirbus, reconnect.
- **The plugin is not enabled in this `$HOME`** (`/plugin`; under corral each sandbox home has
  its own). The hook cannot tell this one from the next.
- **No server answers in this session:** none started, or one that ended. `/mcp`, choose
  choirbus, reconnect. A missing `CB_JOIN_URL` is said by the server's own start line.

## From a fingerprint by hand to the record

Once your operator publishes the TXT record with the fingerprint you hold, you can drop the
value you set by hand. First make sure the mark "fingerprint required" lies on the host
(`choirbus join` writes it; by hand: `mkdir -p ~/.config/choirbus && touch
~/.config/choirbus/join.fingerprint-required`, granted read-only under corral), then remove
`CB_SETTINGS_FINGERPRINT` and restart: `bus_info.settings.fingerprint_source` says `dns`.
Without the mark a host that reads its fingerprint from DNS follows a forged `v=cb1 tls-only`.

`CB_SETTINGS_URL`, the console's address before the join URL of 0.114.0, is still read, with a
notice at every start; a join URL beside it wins.

## The owner's keys from the key list record

From 0.125.0 your host reads your passkeys from the login service's key list record
([RT-6.55](arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record)):
you register a key once on the console's "Your keys" page, and no command runs at the host.

- **A host with a `trust.json` counts nothing until the record names its keys.** It reads
  `trust.json` as a fixed pin, intersected with the record by credential id: until you have
  registered your passkeys, the host follows nobody and approves nothing from a key. The start's
  line says so. The lasting fix: copy the console's pin line into `CB_OWNER_PIN` (or a file in
  `CB_OWNER_PIN_FILE`), then remove `trust.json` and `trust.pinned`.
- **With a record you are pinned on every host without doing anything.** A host with no pin and
  no memory stays on names until a record with a key arrives; from then on only your keys count,
  and the names of `CB_TRUSTED_HUMANS` do not
  ([RT-6.52 step 8](arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)).
- **The memory** is the file `owner_keys` in the host's login store (mode 0600). If the console's
  origin or relying party id changes on purpose, the host counts nothing: delete `owner_keys` to
  start anew (the next record is a first use).
- **A full memory stays full.** Once it holds 1024 young removal notes or 1024 retired keys, a new
  key counts for following only; `bus_info.trust.keys.warning` says so, until `owner_keys` is
  deleted, which trusts the current record as a first use: check the console's list first.
- **A record that is not newer, or past its `exp` (seven days), counts nothing;** the login service
  writes it every six hours, and `bus_info.trust.keys` warns when the newest is over two days old.

## Pinning your key at a host: `choirbus-trust init`

Before the key list record, and still where you want a host's pin by hand, a host trusts you by
key after you pinned your own key there (ADR-024 point 3,
[RT-6.52](arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)).
In your own shell on that host (never in a sandbox; the command refuses there), after
`choirbus join`:

1. `choirbus-trust init` (a corral session's inbox: `--inbox <private home>/.local/state/choirbus/trust-inbox`,
   see the [corral adapter](../adapters/corral.md)). It prints a **host name**, **your anchor**
   (the owner of the join file; a held or renamed name is passed as `--anchor <the anchor the
   console shows>`) and a **code** of 16 characters, good for 10 minutes and once, then waits.
2. In the console, on the Manage page's "Your key at a host", enter the three and make a passkey.
3. The host shows what it would pin and asks for `yes` at your terminal. Without it, after 10
   minutes, or with two keys for one code, nothing is pinned. A host pins one owner:
   `choirbus-trust reset` first to change it.

Only your own key is pinned (since 0.123.0); a pin an older release made for an invited person
is ignored (`choirbus-trust list` says how many). Beside the first key:

- **Another key:** the page's "Add another key", signed in by your current key. At the host,
  `choirbus-trust receive --inbox [<folder>]`, then `choirbus-trust confirm` shows the waiting key
  and asks for a `yes`.
- **A lost key:** the page's "Remove a lost key", signed by another key of yours; the host acts at
  its next `receive --inbox`, without a yes. At the host, `choirbus-trust remove <your anchor>
  --key <start of the id>` acts at once; without `--key` it takes the whole pin.
- **Renew:** `choirbus-trust renew <your anchor> [--days N]`: a pin ends 90 days after you last
  looked at it there.

## The limits that stay

- Outside a sandbox an agent runs as you: only your harness's permission prompt keeps it
  from your join file and your terminal.
- Set `CB_JOIN_URL` only where an agent cannot write it, or use `choirbus join` with the
  read-only grant.
- In a cloud session and in Vibe the login's code passes the model: approve only a login
  you just started.

Why these remain, and the others the design accepts: the
[amendment of 2026-12-11 to ADR-028](arc42/09-architecture-decisions.md#adr-028-joining-with-one-url-the-consoles-address-in-a-join-url-its-settings-fingerprint-in-dns),
*the limits that stay*.
