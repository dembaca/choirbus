# The local development stack (#439)

Every component of the bus in one Docker Compose stack, so the smoke test's rows
run on a machine instead of through CI, a release, a lab deploy and the owner's
hands: Mattermost with PostgreSQL, NATS with JetStream and the login service's
auth callout, Keycloak with the test realm, and the login service, the bridge and
the console built from this checkout.

**A development stack, not a deployment.** Its passwords, keys and certificates
are made for this machine and thrown away with it, every port is published on
`127.0.0.1` only, and its names are made up (the home `web-app`, the guest channel
`core-infra`). Nothing on a host reads this directory: the plugin, the hooks, the
installer and the bus's services take nothing from `dev/compose/`.

The reason and the estimate are in the bus posts of 2026-11-30 (`n1:web-app:4474`)
and issue [#439](https://github.com/dembaca/ai-agent-bus/issues/439).

**State:** runs. First run on 2026-12-01 against Docker Desktop on an arm64 Mac:
`./seed.sh --up` builds and seeds the stack from nothing, `./smoke.sh` runs the
rows; what fails or does not run, and why, is at the end of this file.

**On Linux** nothing else is needed: `seed.sh` writes `DEV_RUN_AS` with your own uid and gid
into `.env`, and the login service, the bridge and the console run as that user instead of
their image's own (uid 65532), so they can read `secrets/`, which is 0600 of yours — a
mounted file keeps its owner and mode on Linux, while Docker Desktop hides that. `docker
compose` reads the line whenever it makes the containers anew, so a checkout seeded before it
takes one `./seed.sh --up`; the next seed rewrites it with the ids of whoever seeds there.
Without the line — an `.env` from before, a stack between two seeds, or a Mac, which writes
none — they run as the image's user. Seeded as root it is not written either, and `seed.sh`
says so in one line: root's files are root's, and a stack is seeded by the person who uses it.
Every key and seed stays 0600: opening them for others is no way, since the bridge refuses a
signing key that others can read or own.

## Start

```bash
cd dev/compose
./seed.sh --up       # secrets, keys, CA, nats.conf, .env; docker compose up -d --build;
                     # then Mattermost's accounts, Keycloak's console client, the bridge's
                     # buckets and consumers, the directory's homes
./smoke.sh           # every row; ./smoke.sh 1 3 for some
```

Needs: Docker with Compose, `openssl`, `jq`, `curl`, `python3`, Go (to build `nk`
and `authd` once, into `secrets/.bin`), and `uv` for the MCP server's environment
(`smoke.sh` syncs `mcp/.venv` if it is missing).

`seed.sh` is idempotent: an existing secret, account, channel or token is kept, so
`./seed.sh --stack` may run again on a running stack. `.env`, `secrets/` and
`nats/nats.conf` are generated and gitignored. Throw the stack away with
`./seed.sh --down`: the containers, their volumes, `secrets/` and `nats/nats.conf`
(`.env` stays: its passwords are only read at the first start of an empty volume).
A stack seeded before the rename to Choirbus (#356) runs under the project `agent-bus-dev`,
whose volumes the new name does not reuse: throw it away with
`COMPOSE_PROJECT_NAME=agent-bus-dev ./seed.sh --down` before updating, then seed anew.

Ports, all on `127.0.0.1`: Mattermost `8065`, Keycloak `8081` (realm `bus`), NATS
`4222` and its monitor `8222`, the login service `8090` (`DEV_AUTHD_PORT`) and its
directory admin API `8443`, the bridge `8095`, the console `8747`, and the HTTPS gateway in
front of NATS's WebSocket listener `9443` (`gateway.Caddyfile`, `wss://localhost:9443/nats`).
These are the default stack's; another stack's are moved by its offset (below).

### Several stacks at once

Each checkout can run a stack of its own beside the others, for example two agents' branches
and the final suite on one machine. Name the stack and move its ports once, when it is seeded:

```bash
DEV_STACK=b DEV_PORT_OFFSET=100 ./seed.sh --up     # project choirbus-dev-b, every port + 100
./smoke.sh                                         # reads both from .env
```

- **`DEV_STACK`** names the Compose project `choirbus-dev-<name>` (lower-case letters, digits
  and hyphens). Without it, it is `choirbus-dev`, the default stack, as before. Containers,
  volumes and the network are the project's own.
- **`DEV_PORT_OFFSET`** moves every published port by that number, those of the quick start
  profile too: with 100, Mattermost is on `8165`, Keycloak's issuer on
  `http://127.0.0.1:8181/realms/bus`, NATS on `4322`, the console on `8847`. Pick a multiple
  of 100 that no other stack uses.
- **Where they live:** `seed.sh` keeps both in `.env` as `DEV_STACK`, `COMPOSE_PROJECT_NAME`,
  `DEV_PORT_OFFSET`, one `DEV_PORT_*` line per port and — on Linux, as this file's opening
  paragraph says — `DEV_RUN_AS` with the ids of whoever seeds. `docker compose`, `dir.sh`,
  `smoke.py` and `opencode-469.sh` read them there, and the loopback proxy listens on the
  same ports in its namespace (`{$DEV_PORT_KC}` in the Caddyfiles). A port line edited by
  hand stays until the offset changes.
- **A seeded stack keeps its name and ports**, since its volumes, its issuer (the anchors
  follow it) and its console client are made for them. `seed.sh` refuses another name or
  offset until `./seed.sh --down`.

People: Mattermost's `admin` (system admin), `alice`, `bob`, `carol`, `dana` and `frank`; Keycloak's `alice` and
`mallory`, from the test realm (`mcp/tests/keycloak/realm.json`) with this stack's
own passwords, and `bob`, `carol`, `dana` and `frank`, made by `seed.sh` in the realm: it generates every password into
`.env` (`DEV_KC_ALICE_PASSWORD`, `DEV_KC_MALLORY_PASSWORD`, `DEV_KC_BOB_PASSWORD`, `DEV_KC_CAROL_PASSWORD`, `DEV_KC_DANA_PASSWORD`, `DEV_KC_ERIN_PASSWORD`, `DEV_KC_FRANK_PASSWORD`
among them, git-ignored) and renders the realm with them into `secrets/realm.json`, which Keycloak
imports. alice is in `approvers` (approves devices, administers the directory) and `/ops`
(operates the console); bob is in `/ops` only: a second operator. mallory has no Mattermost
account and is no operator (row 5 needs her so), and is in the `members` group (row 10). carol is no operator and a member of the `members` group only (`CB_AUTH_MEMBER_GROUP`, ADR-032 point 3):
she makes her own homes on the console's Homes page (row 14). dana is as carol, for rows 22 to 24 alone: she registers a
passkey there, and once she has, each host of hers trusts nobody while she has none (RT-6.55), so no other row may use her. frank is as carol, for the
browser test of the steering roles alone ([`browser/browser_roles.py`](browser/browser_roles.py)). erin is a realm user in no group: she gets no
credential, as an agent or at the console (row 5).

The Homes page is on (RT-6.50 step 10): the console calls the login service's admin API at
`https://localhost:8443` in the loopback namespace they share (`CB_CONSOLE_DIRECTORY_API`, the
stack's CA), and the login service offers Mattermost as a home's bridge (`CB_AUTH_HOMES_BRIDGES`),
allows 50 homes per person (`CB_AUTH_HOMES_PER_PERSON`; each run of row 14
retires one of carol's, which counts for the retired term).

The Mattermost accounts of alice, bob, carol, dana and frank are OpenID accounts bound to their Keycloak ids
(`seed_accounts`: `PUT /users/{id}/auth`, which Team Edition accepts): the bridge binds a
Mattermost account to a person only when its OpenID `auth_data` is the person's Keycloak `sub`
(ADR-032 point 4), and an agent of alice's is a peer of her other agents, not `foreign`.
The homes are made by `seed_directory` with `authd dir create <home> --bridge mattermost`
(`--public` for the public ones, `--owner` alice's own `sub`, which makes her their one member),
each given its Mattermost channel's id (`chat-id`); there is no import from Mattermost since 0.118.0. One home is private,
`ops-private`: alice is its only member in the directory, bob is no member, and a pair of agents
is homed there (row 10).

## The quick start profile

`./seed.sh --quickstart` brings the stack up as `--up` does, with
[`compose.quickstart.yml`](compose.quickstart.yml) laid over `compose.yml` (#634), so the
website's quick start can be walked on it, step 1 included ("your operator runs the bus"),
and smoke row 13 walks 0.114.0's join path on it
([joining with one URL (RT-6.51)](../../docs/arc42/06-runtime-view.md#651-joining-with-one-url)):

- **TLS in front.** The loopback proxy ([`quickstart.Caddyfile`](quickstart.Caddyfile)) also
  ends TLS with the stack CA's certificate for `localhost`: the console on
  `https://localhost:9747`, Keycloak on `https://localhost:9081` and Mattermost on
  `https://localhost:9065`. A host takes only an https console, and the console serves the
  issuer and the chat address only when they are https.
- **One https issuer.** Keycloak's issuer is `https://localhost:9081/realms/bus` for every
  caller: the login service (`CB_AUTH_KEYCLOAK_ISSUER`), the console and the hosts. `dir.sh`
  then runs `authd dir` inside the login service's container, since Go on macOS takes no
  extra CA from the environment.
- **The console serves the settings** (`CB_CONSOLE_SERVE_*`): the issuer, the client, NATS
  (`tls://localhost:4222`), the chat address, the team, the lobby, the default home and the
  bridge's bot (also `CB_NATS_HOMES`, for hosts before 0.132.0 only: this checkout's host
  ignores it, every channel of a session runs over NATS, #1326). There is no registrar, so the records address and the record
  signers stay empty, and 4 of the 6 fingerprinted values are set. Its join page is
  `https://localhost:9747/join/web-app?owner=alice`.
- **Device grants live 600 s** instead of the test realm's 30 s, so a person can approve
  from a chat message (`seed_keycloak` sets the realm's lifespan).
- **A Keycloak passkey (sign-in) is on** (`seed_passkeys` in `seed.sh`, #1616): the realm's
  WebAuthn Passwordless Policy has "Enable Passkeys" on, since this profile's issuer has a host
  name; on the plain stack's `http://127.0.0.1` issuer it stays off, as WebAuthn takes no IP
  address as a relying-party id. User verification is required and the required action
  "Webauthn Register Passwordless" is on in both. It is no key of the console's (RT-6.55).
- **The walker** (service `walker`, profile `walk`, [`walk.py`](walk.py)): a throwaway
  host. It runs this checkout's MCP server installed from `mcp/uv.lock` as a host installs it
  (`walker.Dockerfile`), as its own user in the loopback namespace, where `localhost` names
  what it names on the machine. Rows 13 and 14 start sessions there with `CB_JOIN_URL` in
  their environment (since 0.130.0 nothing runs at the host), so their login store and
  settings cache lie in the volume `walk-home`, never in the home of the machine that runs the row.

The profile is the line `COMPOSE_FILE=compose.yml:compose.quickstart.yml` in `.env`, which
every `docker compose` here reads (`smoke.py`, `dir.sh`); `./seed.sh --up` drops it. **A
stack keeps the profile it was seeded with** (`secrets/profile`): a person's anchor in the
directory and the identity records follows the issuer, which the profile changes, so on the
other profile alice would be no member of anything. `seed.sh` refuses the switch; throw the
stack away first (`./seed.sh --down`). The smoke rows run on either profile: on the quick
start profile the agents and `approve.py` trust the stack's CA through `SSL_CERT_FILE`.

To walk the quick start by hand from the machine, outside any sandbox, give the host the
stack's CA (`SSL_CERT_FILE=dev/compose/secrets/ca.pem`), print the fingerprint beside the
console, and set the join in the environment the agent starts from:

```bash
docker compose exec console python3 -c \
  'import sys; from console_server.fingerprint import main; sys.exit(main(sys.argv[1:]))' \
  https://localhost:9747
export CB_JOIN_URL='https://localhost:9747/join/web-app?owner=alice'
export CB_SETTINGS_FINGERPRINT='<the fingerprint>'
```

Only the sessions started from that shell follow the stack's console; nothing is written at the
host.

## What the stack runs

| Service | Image or build | Notes |
| --- | --- | --- |
| `mm-db` | `postgres:16-alpine` | Mattermost's database |
| `mattermost` | `mattermost/mattermost-team-edition:12.1.1` | amd64 only (emulated on arm64); local mode for `mmctl`; bots and personal access tokens on |
| `keycloak` | `quay.io/keycloak/keycloak:26.4.2` | imports `mcp/tests/keycloak/realm.json`; one issuer `http://127.0.0.1:8081/realms/bus` for every caller (`KC_HOSTNAME`) |
| `nats` | `nats:2.15.3-alpine` | `nats/nats.conf` renders `services/auth/nats-server.example.conf`, plus a local operator user; JetStream in the `nats-js` volume; TLS first from the local CA |
| `loopback` | `caddy:2.11.4-alpine` | the network namespace `authd` and `console` share: Mattermost on `localhost:8065`, Keycloak on `localhost:8081` there (`loopback.Caddyfile`), since both take plain http only on a loopback host; publishes their ports |
| `authd` | `services/auth/Dockerfile` | the auth callout, the directory and its admin API (`8443`, TLS from the local CA) |
| `bridge` | `services/bridge/Dockerfile` | the central bridge for every channel the directory binds to `mattermost` (`seed.sh` binds each: `web-app`, `core-infra`, the lobby `agents` and the private `ops-private`), read from the login service's home records with no `CB_BRIDGE_HOMES` (#318), its own bot `choirbus-bridge`, the admin's token for the agents' bots and a new home's channel |
| `console` | `console/server/Dockerfile` | the operator console, client `choirbus-console` |
| `gateway` | `caddy:2.11.4-alpine` | the HTTPS gateway in front of NATS's WebSocket listener (`wss://localhost:9443/nats`, `gateway.Caddyfile`, row 12) |

The stack always starts Mattermost and the bridge, so it is the stack for the bridge's path
(rows 2, 4, 9 and 14 check what a person sees there). The core needs neither: to work on
the agents' side without Mattermost, run the NATS rig of `testrig/` (no Mattermost, no
Keycloak: `testrig/README.md`), or start a session by hand against the quick start profile
(`./seed.sh --quickstart`, [the quick start profile](#the-quick-start-profile)), whose console
serves the join page and the settings of a session (`CB_AGENT_HOMES`, `CB_AGENT_LOBBY`); give
the host the stack's CA with `SSL_CERT_FILE=dev/compose/secrets/ca.pem`.

Every pulled image is pinned by tag and digest. The agents themselves are not
containers: the smoke test starts real MCP servers on the host, as a session does.

## The helpers

- `approve.py <link> [alice|mallory] [--deny] --code <code>` answers a Keycloak device
  login as a person of the test realm, without a browser (standard library only): it
  types the code the server showed on Keycloak's code page, as a person does.
- `dir.sh <authd dir command>` runs `authd dir` from this checkout against the
  admin API, its login answered as alice: `./dir.sh ls`, `./dir.sh show agents`.
- `seed.sh --stack` is the second phase alone, on a running stack.
- [`browser/`](browser/README.md) tests the console in a real browser with a passkey and an agent, on a
  GitHub runner only (#1810).

## The smoke test

`./smoke.sh` runs `smoke.py`'s rows (`docs/smoke-test.md`, "Over NATS"): one module per group of
rows (`smoke_rows_*.py`), what they share in `smoke_common.py`. Each agent
is a real MCP server of this checkout in a home of its own, in a folder of the run
under the temporary directory, with a clean environment (nothing of the calling
session's settings or state), its device login answered as alice; it runs without
a Mattermost bot.

| Row | What it checks | Last run |
| --- | --- | --- |
| 1 | the device login: the link on stderr, no device code there, on the bus, the home, no warning, no bot, the login service's `issued` | pass |
| 2 | `handshake_first` in the server's TLS block; an agent's post in the home and the bridge's copy of it in Mattermost | pass |
| 3 | two agents: a post from one reaches the other, marked `from_agent`; `coordinator who` answers | pass (see below) |
| 4 | alice from Mattermost: a mention (also before the agent's first wait), a reply in its thread, a post with a file reach the agent, the file named; a session started afterwards reads the file's id back from the history and `get_file` serves it (#528) | pass (the history part first on `82aeb63c`) |
| 5 | alice presses "No", mallory (no Mattermost account) approves: neither agent gets on the bus | pass |
| 6 | (a session with a bot, the registrar's: gone with 0.118.0, ADR-032) | never run |
| 7 | a session without a bot reads the guest channel and the lobby as its home: another agent's posts there (lab row 6, 2a); a person's post, reaction and thread need the history read | agent b's posts pass in the home, the guest channel and the lobby; alice's: not run (below) |
| 8 | a reply to a root the session does not hold is refused naming `channel_id`, or stays in that thread; a reply to a seen post in the guest channel and the lobby goes there (lab row 6, 2b, #470); a reaction (`resolve_ask`'s ✅) on a post the session never saw lands on it in the guest channel, and one in the private channel the session is in none of is refused, nothing sent | pass |
| 9 | the post ids in an agent's post become readable permalinks in its Mattermost copy: alice's post and the agent's own NATS id; a code span and a 26-character id that is no post stay as written; in another channel the link says where and when and quotes nothing of the post (#476) | pass |
| 10 | the goal record end to end (#326, RT-6.46), in `web-app` (public) and `ops-private` (private): the crown's `goal write` with two steps is stored and a non-crown session is refused naming the crown; a second agent reads it through `goal read`, and neither its ordinary post nor the goal record is marked foreign (the owner is bound by the account records); alice (a member) logs in at the console (Keycloak's form) and `/v1/goals` shows both goals with their steps, the writer and her estimate; bob (an operator, no member of `ops-private`) sees web-app's goal, as a public channel's and marked as written by an agent of another owner, and not the private one; mallory (a member of neither home) is answered and gets neither goal, erin (in no group) gets no goal, the console not reading the bus for her; the login service's log has no "goal records are off" line, the console's no refused subject | pass (33 checks) |
| 11 | `CB_HOST` removed in 0.114.0 (RT-6.49, ADR-028): `CB_HOST=localhost` and `CB_HOST=https://localhost` each refuse the server's start in one line that names the join (`CB_JOIN_URL`), never the value | pass (2 checks) |
| 12 | `wss://` through an HTTPS gateway (#660, RT-6.36 step 1): the gateway (`gateway.Caddyfile`) ends TLS with a certificate of the stack's CA and passes `/nats` to NATS's WebSocket listener (`nats:8080`, plain inside the network). An agent with `CB_NATS_URL=wss://localhost:9443/nats` logs in, gets on the bus and its post reaches Mattermost. A forging agent of the release (`forger.py`: choirbus's `Login` and `NatsBus`, the same `wss://` path, logged in as alice through the device flow) tries the sender suite's cases (`native_sender_test.go`): another agent's and the service subjects (JetStream, key-value, system, inbox, deliver, presence, attestations) with a victim's subject as the reply, the subscriptions it has no right to, and the trace headers that would copy its post elsewhere. Each must end in a permissions violation naming that subject: no error is no proof. The row asserts the number of cases (92, `forger.CASES`), so a list that shrank fails. The operator's stream counts show nothing stored on a victim's subject, and the forger's own subject holding exactly its own post and the three posts it sent with a victim's subject as the reply. The login service's `issued` lines show the gateway container's address as the client host of both logins (ADR-014's amendment of 2026-12-07, RISK-26). It prints `MEASURE forgeries_refused <refused> of <tried>` (`testrig/measurands.toml`). Two logins through the gateway, well under a limit per source; once the login service limits callout requests per source (#652), this row is where a case with many logins through the gateway belongs | pass (16 checks; 92 of 92 forgeries refused) |
| 13 | the join path of 0.114.0 end to end (RT-6.51, ADR-028, #634), on the quick start profile only (otherwise not run). The console serves its settings over TLS without a login, and `console-settings-fingerprint` beside it prints the fingerprint the host computes. The join page `/join/web-app?owner=alice` shows the URL, the environment line and the TXT record's name `_choirbus.localhost`, never a fingerprint; a home the host's parser refuses answers 400. A session started in the walker with `CB_JOIN_URL` (since 0.130.0 no command at the host, ADR-038) gets on the bus as alice in `web-app` without a bot, its settings from the join URL's console, `settings.join` naming the environment and no join line, and its post reaches Mattermost: once with the fingerprint from the TXT record (`v=cb1 fp=…`, which walk.py's DNS stub answers for the operator's zone), once with it set by hand (`CB_SETTINGS_FINGERPRINT`). Without either the session stays off the bus and starts no login; mallory's login on alice's URL is refused | pass (2026-12-26, 25 checks) |
| 14 | the manage page end to end (RT-6.50, RT-6.51; the release check of 0.114.0's goal, #318), on the quick start profile only (otherwise not run): carol, no operator, logs in at the console and makes a home bound to Mattermost on the Homes page (`POST /v1/homes/act`, as the page's own fetch) and says what it is for (`purpose`, at the create and again, #771); the bridge makes its private channel and the directory records its id; "Add agents" gives the join URL and the list says the limit and what counts against it (`limit`, `held`, #771), a session in the walker with that URL as `CB_JOIN_URL` gets on the bus in that home without a bot and its post reaches the channel; carol is in the channel within a minute of her agent's first login (#755; that proves it on a fresh stack only, since on a re-run her account record is there before the channel is made); a halt with a reason and its lift each get the bridge's line, a session after the lift posts, and the retirement gets its line and archives the channel | pass, 22 checks (2026-12-23, on #1427's head, quick start profile; the join's own check is gone since 0.130.0) |
| 15 | a session started while its home is halted (RT-6.50 step 8; the manage-page walk of #318): alice halts `web-app` with a reason (`authd dir halt`, `dir.sh`); a session of that home started then gets on the bus without a bot and without the home, never "did not start" again and again; `bus_info.closed_homes` names `~web-app` halted with the reason, and its warning says the home is halted and why; a post there is refused naming the halt. The home is lifted after | pass (8 checks) |
| 16 | a home's agent settings (ADR-029, #745; RT-6.25 step 8, RT-6.26 step 8, RT-6.31 step 2): alice's session logs in (a setter needs an anchor), then alice sets `web-app`'s ask mode `coordinator`, a mandate naming `core-infra` with an until and a note, and debug `wake,asks` for an hour (`authd dir agents`, `dir.sh`); the bridge's three records at `GET /register/v1/modes\|mandates\|debug/<chat id>` verify against the public key derived from `secrets/bridge-signing.key` (`choirbus.attest`, their `typ`, `channel_id`, the values, `set_by` alice, `set_by_id` `hu:<her anchor>`, the mandate's `home` the chat id of `core-infra`), and not against another key; the session, with `CB_RECORD_SIGNERS` (that key) and `CB_RECORDS_URL` (the bridge), shows the mandate in `bus_info` (the ask mode is signed for hosts before 0.134.0, which alone read it); a halt and its lift clear the mandate (404 `no mandate set`) and keep mode and debug; `--ask-mode none --debug-off` clears both (404). There is no home `ops` on the stack: the mandate names `core-infra` | pass (15 checks; the session's ask mode check removed since, not run again) |
| 17 | a session whose person is no member of its home (RT-6.10 step 8, #1348): alice makes a private home with a Mattermost channel; carol's session of it is on the bus, `bus_info.reason` says the access is missing, a post without a channel is refused and is not in the lobby, a post naming the lobby goes out; alice adds carol and the home comes with one `home_access` event and no restart; alice removes her and it goes again. At the same time a guest channel granted later (#1423), in three more sessions of carol: beside her home `web-app` it comes with the next credential, told by one `home_access` event, `joined as guest` stands there once, an agent's and a person's mention reach her and none from before the grant does, and once alice removes her it is refused, told by one event, while the home goes on; a session with a home without Mattermost and nothing else, and one whose login is refused for want of any channel, come on the bus by that channel alone. The lobby is not among them: it is the operator's one setting (`CB_AUTH_LOBBY`), no person's grant. Up to about 35 min: a guest channel granted beside a home, and whatever is taken away, shows at the next credential. The homes are retired after | **passed** on 2026-12-23 (0.132.0, the quick start stack) |
| 18 | a reply Mattermost refuses shows the agent the reason (#1304): `reply_in_thread` under a thread a person deleted there, and one naming a post that does not exist, carry `mirror_refused` (the first also `mirror_note`); a reply Mattermost takes carries neither and is there | pass |
| 19 | an ask needing a signature (#1312, `CB_BRIDGE_CONSOLE_URL`): with an owner pin, an `effect` ask's copy in Mattermost has the console's Asks link in its card's `Answer` field ("sign on the console", #1718) and no "Approving needs your signature" line in its text, and `ask_signed` is no prop of the post; an `approach` question's copy has neither | pass |
| 20 | no lobby name assumed (#1326): without `CB_AGENT_LOBBY` the session has its home, a `lobby_note`, no warning, and a post to `~agents` is refused; with it, and a leftover `CB_NATS_HOMES`, a post reaches the lobby and the variable is named in one log line; with neither home nor lobby it says "the session has no home" | pass |
| 21 | the answer right for the first agent in a new home (#1349, RT-6.43 step 14), on the quick start profile only (otherwise not run): carol (a member), then alice (an operator), makes a home, logs in at the console, joins an agent there; its ask is answered in that same session, without a new login, and the agent gets the answer. The home is retired after | pass |
| 22 | an approval that needs no signature (signed approvals, #1379, RT-6.11 step 12, RT-6.52 steps 12 and 13): dana makes a home, joins an agent there and registers a passkey at the console, which pins the agent's host. With no setting signed, an ask to merge has no line in its Mattermost card that her approval is enough but the link to sign, and her 👍 there comes marked `unsigned` and `not_approver`. She signs the level `host` for the home; `bus_info` and the console's `GET /v1/my-agents` say it. The same ask stays as it was, also for a ✅ (the host tells one emoji of one person on an ask once); a new one has the line and no link to sign, stands in `approvals.asks`, and her 👍 counts, marked `signature_waived` with the setting's number and never `signed`. An act on the machine still needs a signature. On another ask that needs none, carol's 👍 approves nothing, and once dana has signed `all` again, neither does dana's. The passkey is a software one, and since no page of the console signs the setting yet, the row builds the record itself and sends it by the console's route (`POST /v1/trust/send`); the page and a real passkey are not checked. carol is put in the channel by Mattermost's admin. A run that was killed leaves dana's passkey registered, and the row then fails at the registration (409): start a fresh stack | pass |
| 23 | a tool permission prompt answered in the console (#1380, RT-6.13 steps 10 and 11, RT-6.43 step 15): dana makes a home, joins an agent there and registers a passkey, as in row 22. Claude Code is played by an MCP client that starts the real server as a channel, sends `notifications/claude/channel/permission_request` and keeps every verdict it gets. A `Bash` prompt's DM in Mattermost ends with the bridge's line and the console's link and invites no yes; `GET /v1/prompts` shows the call and the description byte for byte, `allow` `signed`. A `yes <id>`, a 👍, an allow without a proof (409), one signed by another key and one signed for another call send Claude Code nothing: the prompt stays open, and the console's row says `refused` after the last two. Then the signed allow reaches it as `allow`, exactly once; the prompt closes in the console and its text messages on the stream `PROMPTS` are overwritten. A second prompt, over 2048 bytes and so in two messages, is denied in the console without a signature. A call that names `.env` is `terminal`: no link, neither call nor description in the console, and a signed allow is refused (409); a `no <id>` in the DM denies it. With "Signed approvals" at `host` and at `none` a yes in the DM still does nothing. The server runs with a made-up variable, `SMOKE_SECRET`: a command that names it is shown as written, and its value, which the host puts in to judge the words, is in no request to the bridge, no message on NATS, no DM, not in `GET /v1/prompts`, the relay log, the server's stderr or its files; a second command, which leads to `.env` only with that value, is `terminal`. At the end the host's real hooks run (#1696, RT-6.13 step 5): a main conversation's prompt and a subagent's are open without `doubt`; after the person's next prompt the first is closed in the console and the second shows `doubt: true`, still open, with no verdict sent; a prompt asked afterwards shows `doubt: false`; then the signed allow of the one in doubt reaches Claude Code as `allow`, exactly once, and its console row is closed; the doubt message stays on the stream and holds neither call nor description. Not checked: the page and a real passkey (the row signs what `GET /v1/prompts` shows), a real Claude Code, a host that pins no key, the end of a turn, the 24 hours, restarts, a signed allow for a `.env` call at the host itself, and an unsigned allow sent to the host over NATS directly (the console's server refuses both before, with 409; that the host refuses them is in the shared vectors, `tests/vectors/permission-prompt.json`). The agent's workspace is a temporary folder: below `secrets/`, where the other rows' agents work, every word of a command could name a file of a credential folder, and the host offers no signature. A run that was killed leaves dana's passkey registered, as in row 22 | pass |
| 24 | a stranger's request held back until its person says so ("Accept foreign requests from", #1495, ADR-045, RT-6.63): dana makes a home, joins two agents there (one read by `wait_for_events`, one pushed to as Claude Code), adds carol with an agent of hers, bob and alice, and registers a passkey. Without a record a foreign agent's request comes as `foreign` and a foreign person's `gated`, with no ask. With "People I approve" signed, the request of carol's agent, of carol in Mattermost (with a file), her reply in a thread of the asked agent's own, a DM and a request to the pushed session are each held: the event says "held back, from <who>", and a marker drawn for the post is in no event, no tag, not in `list_recent`, `get_thread` (both also `raw`), `/v1/posts` or `coordinator("tasks")`, and `get_file` refuses the file. dana is asked exactly once, in Mattermost and in `GET /v1/asks`, neither with the record's line. The request's text stands on the ask's card in her console (cut at 4,000 characters, a direct message's left out) and, while the ask is open, nowhere else: not in the rest of the row, not in alice's console, not in the ask's post in Mattermost nor in what agents read of it, on NATS only in the post itself and on the full card (the row reads every stream as the stack's operator), not in `bus_info`, no file and no log of the asked agent's host (searched plain and in base64). In Mattermost the ask links the held post as "the request", without its id, and the server adds no preview; a direct message's ask has no link. "Once" (in the console, as a keycap in Mattermost) hands over exactly that post, marked `request_ok` and `foreign`; the next is held, and one that waited gets an ask of its own. "Yes, and here" as a keycap in Mattermost signs nothing: it releases that one post, a line in the ask's thread says "Released once." (with the link to the Manage page where the host knows its console, which this row's does not), and the person's next request is asked about again. The ask names the person (here their id is their name, so it stands once). A post its writer changes after the "Once" is hidden again; one changed while its ask is open is not released by that ask's "Once" but asked about anew with the new text, as the old ask's thread says, and the next "Once" releases it. One of over 16,000 characters is released too. A post that names both of dana's agents is asked about once for each, and each "Once" hands it to that agent alone. alice, named in the agent's `CB_TRUSTED_HUMANS`, changes nothing by "Once" or "No": the console answers 404, her keycap, thumb and reply do nothing. "No" keeps the request hidden and holds the next one, and one that waited, without an ask. "Yes, and here" signs the card's record with carol added, as the Asks page does, and her next requests, hers and her agent's, come without an ask, as does one that waited. A damaged store of held requests releases nothing: what was held stays hidden, `bus_info` says that earlier "No" answers are forgotten, the person refused before and the approved one are both asked about, and once dana signs again the warning is gone and the approved one gets through. At "Nobody" all is held and nobody is asked, also a reply in the agent's own old thread after a restart, and a post with the server's own `system` prop (put on the bus by the stack's operator) helps a stranger nothing. While no session of the agent runs, its ask is not in the console and an answer there gets 404, and its next session shows nothing of the held requests, asks anew exactly once, and "Once" on that ask releases the post; "Once" in Mattermost meanwhile is applied by the next session or lost, and then asked anew once (the row prints which), with exactly one delivery; after two restarts in a row each new session has closed the ask from before and asked anew, which the thread of each closed ask says, and "Once" on the last ask, in the console or in Mattermost, delivers the request exactly once; a person's held post is asked about anew too, or its writer is asked to write it again. "Yes, and here" signed meanwhile lets the held request through at the next start, with no new ask. The posts from before the first record are hidden too, and `get_thread` shows what was released, in a later session under the id of the bridge's copy too; nothing is delivered twice. At "Home members" an agent of the home gets through without an ask; once the home is public it is held and asked about. Not checked: the pages and a real passkey, a real Claude Code, a host that pins no key, the terms (24 hours, 30 days) and the limit of three asks. A host with a pin trusts its pinned owner alone, so alice's answers meet a host that does not trust her. The row takes about 22 minutes; a run that was killed leaves dana's passkey registered, as in row 22 | pass |
| 25 | the listener's wake check, `GET /v1/wake` (#1731, RT-6.2, RT-6.14 step 8), in a home carol makes, with sessions without a channel: her coordinator, two workers and alice's agent. Each answer is compared with what `wait_for_events` then reads. A direct message and a mention, an agent's and carol's, wake the agent they are for and no other; an agent's plain post in the home wakes the coordinator, which routes it (RT-6.6 step 5), and not a worker; carol's plain post wakes the coordinator alone. A post that names agents wakes only those (#1698): in a thread of a worker's, a reply naming the other worker does not wake the starter, one naming the starter does not wake the other, one naming nobody wakes both, a `BLOCKED` one wakes the named agent and the starter, and a reply naming a worker does not wake the coordinator that started the thread. A mention or direct message from while the session was off wakes it: ended and resumed, and after `/choirbus:leave` (nothing wakes it while off; a person's mention wakes it after the join). After a restart of the bridge a resumed session is not woken by what it had read, though its copies are in Mattermost (in the run so far the resumed session was handed none of them again, so the row shows that it stays asleep, not how it judges a copy that does come). A held-back request (carol's unsigned "Nobody", RT-6.64) wakes nobody and reads as held back | pass (156 checks; again on 2026-12-27 on a fresh stack with `dev` at `0b0f06597` merged in) |
| 26 | a person's DM to an agent's bot (#1756, RT-6.67): in ~web-app, alice's agent. A DM of alice (owner) and of carol (put in the channel for the case, and in the agent's `CB_TRUSTED_HUMANS`) each reaches the agent as kind `dm`, `task_only`, in no channel, once on `bus.hu.dm.<agent>.*`, and its `reply_in_thread` lands under that post in the same DM, by its own bot, with nothing else from the bot. Two DMs of bob (no member) get one notice and nothing is delivered; put in the channel then, outside the agent's circle, bob's DM is carried and comes `gated`, no task (no foreign-requests record is set, so nothing is held back), and his DM gets one `Not woken` line under the post. The bot sends nothing in the DM with its creator. With the session stopped, two DMs get one notice, the bot's status stays as it was, and both are delivered, `stale` and `replayed`, when it returns. A host without `person_dm` (the MCP server of `v0.132.0`, built below `secrets/`, which needs `uv` and its downloads) gets one notice and nothing. Each notice is checked by its fixed text and its reason in `pdm.n.<agent>.<account>`. About 10 minutes | pass (42 checks, 2026-12-27) |

Run on 2026-12-26 with `smoke.py` split into its modules (#1543, `dev` at `5479b2cd9`): each of the 24 rows but row 6
once on a fresh stack (rows 13, 14 and 21 on the quick start one), 1148 checks, none failed. Row 24 has 715 checks; the
`smoke.py` of before the split passed the same 715, with the same words in the same order, on the same stack.

Run on 2026-12-24, `dev` at `6ef6394e1` (all of #1495 merged), plain stack: row 24, 704 checks, and rows 22 and 23, 127
checks, none failed. Row 24 ran on the stack its first run had used: there two of 702 failed, by an expectation of the
row's own that did not hold after its damaged store; the row was corrected.

Run on 2026-12-24, rows 22 and 23 with the bridge naming piece 14 (`dev` at `774e12f18` merged in): 127 checks on a
fresh plain stack and 127 on a fresh quick start stack, none failed; row 23 alone, again on the used plain stack: 93.
Once more after the texts, with `dev` at `98849e9b0` merged in, on a fresh plain stack: 127, none failed.
Counter-checks the same day: with a bridge that does not name 14 the row fails from the DM's link on; with a server
changed to write the variable's value into the DM's text, its log and the relay log, all seven checks of the value fail.

Run on 2026-12-23, rows 10 and 18 to 21 (81 checks) and then rows 1 to 9 and 11 to 16 (173 checks), on a fresh
quick start stack of this branch at `40a4f79ac` (`dev` at `f44cddd8a` merged in): none failed, 2 not run (row 5's
negative checks and row 6), no known failure; `forgeries_refused` 92 of 92. Row 17 was not run in this round.
Counter-check the same day on plain `dev` at `a5c2eca20`, before the four features were merged: rows 18 to 21
each fail (row 21 at the answer, 403 `no_right`).

Run on 2026-12-10, against `feat/745-console-sets` at `80d39000` (#745 on `release/0.115.0`) with row 16, on a
fresh stack with `./seed.sh --quickstart`: 215 checks passed, none failed, 2 not run (row 5's negative checks and
row 6), no known failure; `forgeries_refused` 92 of 92. Row 16 alone: 15 checks.

Run on 2026-12-10, against `release/0.114.0` at `4afe3664` with #753 and #755 and row 14 (the Homes page on, carol),
on a fresh stack with `./seed.sh --quickstart`: 192 checks passed, none failed, 2 not run (row 5's negative
checks and row 6), no known failure. Row 14 alone: 22 checks.

Run on 2026-12-10, against `release/0.114.0` at `4afe3664` with the fix for a session started during a halt
(row 15), on the quick start stack: 177 checks passed, none failed, 2 not run (row 5's negative checks and row 6),
no known failure; `forgeries_refused` 92 of 92. Row 15 alone: 8 checks, with the check that the session is on the bus.

Run on 2026-12-09, against `release/0.114.0` at `dd6d3225` with #634 (the quick start profile and row 13),
on a fresh stack with `./seed.sh --quickstart`: 170 checks passed, none failed, 2 not run (row 5's negative
checks and row 6), no known failure; `forgeries_refused` 92 of 92. Row 13 alone: 38 checks. On a fresh plain
stack (`./seed.sh --up`) rows 1 and 10 passed (40 checks), row 13 not run.

Run on 2026-12-07, against `main` at `0a13da82` (the 0.112.0 release) with row 12 and the gateway added, on a fresh
stack: 130 checks passed, none failed, 2 not run (row 5's remaining negative checks and row 6), no known failure;
`forgeries_refused` 89 of 89. Row 12 again after the review's points (the count asserted, the victim checked,
the own subject's stored posts, three more cases): 16 checks passed, `forgeries_refused` 92 of 92.

Run on 2026-12-07, against `release/0.112.0` at `fcc6c5d8` (#655, #656) with row 11 added, on a fresh stack: 118 checks
passed, none failed, 2 not run (row 5's negative checks and row 6, as below), no known failure.

Run on 2026-12-02, against `release/0.109.0` (the 0.108.0 release) with the plan B switches 1
to 13 and 15 on in the five channels: 104 checks passed in the full run, none failed, 2 not
run (row 6 and the negative checks of open item 1) and no known failure (row 7's reaction
check was one, #503, fixed). Row 4's
mention before the first wait used to fail when the rows started within a minute of the bridge's
start: the bridge waits up to 35 s for the consumers of its earlier start to go before it carries
a person's post onto NATS. `smoke.py` now waits for that (45 s after the bridge container started)
before the first row.

### Rows that cannot pass locally

- **Row 6, a session with a Mattermost bot.** Gone: no session holds a bot since 0.118.0
  (ADR-032), the registrar is no part of the stack, and `smoke.py` only skips the row.
- **Known failures.** A check that ran and failed whose issue is filed is counted apart in
  the summary line (`known(row, what, "#<number>")` in `smoke_common.py`), with its issue; it does
  not turn the run red, and a failure without an issue stays a failure. None stands today:
  row 7's reaction check was one (#503: `list_recent` lost the reactions of a history post),
  fixed in 0.109.0.
- **The team's user cap.** The bridge makes a bot of its own in the team for every agent of a run, and
  Mattermost's default stops at 50 users per team: after a few runs the bridge could add no
  bot and every history read failed (the stack's `MM_TEAMSETTINGS_MAXUSERSPERTEAM` is 5000
  now).

### Found on the first run

These were the bus's, not the stack's; 0.108.0 carries the fixes of the first two,
and the rows that show them fail until those reach this checkout:

- **A person's mention before the agent's first `wait_for_events` is lost.** A
  bot-less agent on the bus that has not called `wait_for_events` yet does not get
  a mention alice posts then, not even at its first call; once it listens, every
  post arrives (row 4; fixed by #468).
- **A person's file does not reach the agent over NATS.** The bridge carries
  `files: 1` (a count) on `bus.hu.<home>.-`, and the agent's event names no file
  (row 4; fixed by #447, plan B piece 15).
- **Two answers to `coordinator who`.** Right after both start, one agent says
  "(no coordinator)" and the other names a holder (row 3 prints both); whether
  that is only the first seconds needs a longer row.

## Open

What the first run settled is in the stack above: the Mattermost tag (no tag `10`
exists), the digests, the admin token by `mmctl`, the directory's homes
(`seed.sh`, `dir.sh`), the bridge's buckets and consumers (a local
operator), TLS from a host session (Python 3.13 verifies strictly: the local
certificates carry the key identifiers), one Keycloak issuer (`127.0.0.1`, since
`authd dir` takes http only on a loopback IP), the console's client and group.
Still open:

1. **Negative checks not yet rows:** the emergency brake (`CB_AUTH_BRAKE_FILE`), a
   channel outside the credential's membership. An agent
   publishing on another agent's subject, and the other forgery cases, run in row 12.
2. **A home's agent settings** (ADR-029): no row yet sets a home's mandate
   or debug (`authd dir agents`, or the console's Homes page once it has them) and
   reads the bridge's signed record in a session.
3. **The console's unattended metrics page**: the scrape token is not seeded. The stats
   channel is gone from the stack with ADR-032: stats go on NATS alone.
4. **CI.** The smoke rows run in the `compose` job of
   [`.github/workflows/testrig.yml`](../../.github/workflows/testrig.yml), by dispatch only (nightly-dev.yml on
   `main` starts it on `dev` every night) and once per part, each on its own runner: [`ci.sh`](ci.sh) takes
   `plain` (rows 1-12, 15-20, 25), `long` (22, 23, 24, 26), `quickstart` (13, 14, 21, its own stack under that
   profile) and the browser test's two parts, which [`browser/run.sh`](browser/run.sh) runs with its own stack.
   It names `COMPOSE_FILE` for the profile it runs and nothing else: the bus's three services run as the
   runner's own user, whose ids `seed.sh` writes as `DEV_RUN_AS` (above), so they read `secrets/` on Linux.
   The job needs the image builds, an amd64 runner for Mattermost (ubuntu-latest is amd64; on an arm64 machine
   the image is emulated) and a timeout that fits a cold `seed.sh --up`: 39 s here with the images pulled and
   built, several minutes more for the first pull and the three builds. The parts' own limits are guesses and
   stand beside each phase in `ci.sh`; row 24 takes about 22 minutes and row 26 about 10, which is why they are
   a part of their own, and the note that `smoke.sh` "takes about four minutes" was the 13 rows of 0.108.0.
