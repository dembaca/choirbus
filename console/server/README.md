# The console's server (ADR-015 pilot)

The server of the console ([ADR-015](../../docs/arc42/09-architecture-decisions.md)):
it serves the API of ADR-015 point 10 and the built browser app
([`console/web`](../web)). Each logged-in operator reads the bus **as
themselves**, with a NATS credential the login service issues for that person;
the server holds no NATS secret of its own, and before a login it reads nothing.

Each route's answer, what a card carries and why each right is there:
[RT-6.43](../../docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator) —
this file does not say it a second time. The subjects a credential may publish,
subscribe or read are [the rights matrix (8.3)](../../docs/arc42/08-crosscutting-concepts.md#rights-matrix).
What stays here: how to build, run and test the server, its settings, the
Keycloak client and the deployment notes, and the few statements that stand
nowhere else (under `## What it reads`).

**The login:** the access token is **verified against the realm's JWKS** before
anything is served (RISK-12), and nothing is stored on disk: a session lives in
the process.

**The unattended variant** is three settings: `CB_CONSOLE_METRICS_NKEY_SEED_FILE`
(the seed of the console's subscribe-only nkey, whose two consumers the login
service makes), `CB_CONSOLE_METRICS_TOKEN_FILE` (the Bearer scrape token), both
or neither — the start refuses half a pair — and `CB_CONSOLE_METRICS_LISTEN_ADDR`
(host:port, default `127.0.0.1:8748`). What that page serves, and why a scrape is
not a copied cookie, is
[RT-6.43 step 10](../../docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator).

## What it reads

Each login's reading, and every route's answer, is
[RT-6.43](../../docs/arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator)'s;
this table is only the way in.

| Route | Where |
|---|---|
| `/login`, `/callback`, the login's key pair and its credential | RT-6.43 steps 1 and 2 |
| `GET /v1/fleet` (server-sent events), and what a card carries | steps 3, 6, 16 and 17 |
| the renewal, a new login key after missing deliveries, the end, and `/v1/me`'s `bus` | step 4 |
| `GET /v1/asks`, the ask cards, `/v1/threads/<id>` | steps 5 and 6 |
| `GET /v1/stats?range=`, `GET /v1/agent-stats` | steps 7 and 8 |
| `POST /logout` | step 9 |
| `GET /metrics`, and the unattended page | step 10 |
| `GET /v1/groups`, `GET /v1/graph`, `GET /v1/goals` | steps 11 to 13 |
| `POST /v1/asks/answer`, `POST /v1/asks/remark` | step 14 |
| `/v1/prompts`, and the answer to a permission prompt | step 15 |
| `GET /v1/services`, the Stats page's four service tiles | [RT-6.66](../../docs/arc42/06-runtime-view.md#666-the-central-services-status-records) |
| `POST /v1/notices/confirm`, the owner's "Seen" on a theft notice | [RT-6.34](../../docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak) |
| `/settings/v1`, `/marketplace.json`, the version pin | [RT-6.48](../../docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings) |
| `/v1/homes`, `/v1/homes/act`, `/v1/my-agents` (the Manage page) | [RT-6.50](../../docs/arc42/06-runtime-view.md#650-a-persons-own-homes) |
| `GET /v1/trust/own`, `POST /v1/trust/send` (the signed objects) | [RT-6.52](../../docs/arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects) |

Six statements stand only here, and stay until a chapter takes them over:

- A card's `lastPostAt`, `helloAt` and `ctx` are the own or trusted agents'
  alone, null on every other card; and a time a presence states more than 5
  minutes ahead of that presence's own server time is null too, never a guessed
  one.
- A session's "Seen" is taken at most five times in five seconds, whatever is
  confirmed; the sixth inside the window is a 429.
- A login's record that names no `answer_until` (a login service before 0.111.0)
  is read, not refused: the reading takes the answer right as held, and the
  publish tells.
- A `/v1/agent-stats` row's `tok24h`, the raw tokens of the last 24 hours, is
  named here alone; `tok24hEq` beside it is the same in input-token equivalents,
  null without the split, never 0 (RT-6.43 step 8).
- A card's `displayName` is the bot's username the agent's presence states,
  confirmed only while no other card states it too and it is no other card's bus
  name (full or short), else the short bus name; beside it `statedName` carries
  the stated username even when it is shared (`""` when the presence states
  none) and `nameShared` says so (#199: ADR-015 point 6 has the rule, the three
  field names are here).
- A `/v1/graph` edge's `id` is `<kind>:<from>-><to>`, on nodes whose ids RT-6.43
  step 12 gives.

## NATS for the console

Nothing of the console's own: no NATS user, no seed, no account, and no read
before a login. The pilot's console user in the NATS server's configuration, its
seed secret and `CB_CONSOLE_NATS_SEED_FILE` are gone (set, it refuses the start;
the settings table below has it). The login service's part is its console path on:
`CB_AUTH_CONSOLE_CLIENT_ID` and `CB_AUTH_OPERATOR_GROUP` (`services/auth/README.md`).

## Settings (all `CB_CONSOLE_*`, checked on start; fail closed)

| Variable | What |
|---|---|
| `CB_CONSOLE_PUBLIC_URL` | where the browser reaches the console (redirect URI); https off loopback |
| `CB_CONSOLE_ISSUER`, `CB_CONSOLE_CLIENT_ID` | Keycloak: the issuer and the console's own client |
| `CB_CONSOLE_OPERATOR_GROUP` | the realm group whose members see the views of the bus and get a NATS reader (required: without it the console refuses to start); every other person of the realm logs in for the Manage page alone (RT-6.43 step 1) |
| `CB_CONSOLE_DIRECTORY_API`, `CB_CONSOLE_DIRECTORY_CA_FILE` | the login service's admin API (`https://`, or `http://` on loopback; no path) and its CA: the Manage page's calls go there as the person (RT-6.50 step 10); unset, the page is off |
| `CB_CONSOLE_GRAFANA_URL` | the dashboard the service tiles on the Stats page link to (`https://` or `http://`, no user); unset, no link |
| `CB_CONSOLE_CHAT_SITE` | the one chat site the bridge's chat links may lead to (`https://`, no user, no path); a link to any other site is never shown; unset, no chat link |
| `CB_CONSOLE_ADDR` | listen, default `127.0.0.1:8747`; in a container set `0.0.0.0:8747` (a kubelet cannot probe a loopback listener) — outside one it stays loopback |
| `CB_CONSOLE_TOKEN_ALGS` | the access token's allowed algs, default `RS256` (asymmetric only, never `HS*`/`none`) |
| `CB_CONSOLE_NATS_URL` | `tls://` anywhere, `nats://` loopback only (as `natsbus`) |
| `CB_CONSOLE_NATS_CA_FILE` | the CA for `tls://` |
| `CB_CONSOLE_NATS_TLS_NAME` | the name the server's certificate is checked against (and sent as SNI) in place of the URL's host, for an in-cluster address beside a certificate that names only the public one; only with `tls://` |
| `CB_CONSOLE_PRESENCE_SUBJECT`, `CB_CONSOLE_PRESENCE_STREAM` | defaults `presence`, `PRESENCE` |
| `CB_CONSOLE_STATS_SUBJECT`, `CB_CONSOLE_STATS_STREAM` | the STATS lines' prefix (the login service's `CB_AUTH_STATS_PREFIX`) and stream, defaults `stats`, `STATS` |
| (the realm) | the console client's access token must carry `auth_time` (Keycloak 25 and later: the `basic` client scope, a default scope), else nobody can send keys from the console (403 `login_stale`, fail closed; RT-6.52 step 10a); a login whose token lacks it is logged as a warning that names the person and the scope |
| `CB_CONSOLE_BUS_SUBJECT` | the bus's subject prefix (the login service's `CB_AUTH_SUBJECT_PREFIX`), default `bus`: a person's answer to an ask goes out on `<it>.ans.<home>.<anchor>` (RT-6.43 step 14); one plain token, none of the presence or stats prefixes, `deliver` or `notice` |
| `CB_CONSOLE_TRUST_SUBJECT` | the trust carrier's subject prefix (the login service's `CB_AUTH_TRUST_PREFIX`), default `trust`: a person's signed object goes out on `<it>.<home>.<anchor>` (`POST /v1/trust/send`, RT-6.52 step 10c), which must equal the login service's `CB_AUTH_TRUST_PREFIX` (another one makes every send a `refused` one); one plain token, none of the presence, stats or bus prefixes, `deliver` or `notice` |
| `CB_CONSOLE_NAME_PREFIXES` | the bot username prefixes the agent list strips for an agent's short name, comma-separated, the longest first (#467); unset: none, names are shown whole |
| `CB_CONSOLE_NATS_SEED_FILE` | **gone**: set, it refuses the start (the static account's secret goes with it) |
| `CB_CONSOLE_WEB_DIR` | the built browser app (`console/web/dist`) |
| `CB_CONSOLE_SESSION_SEC` | session lifetime, default 8 h |
| `CB_CONSOLE_LOGIN_OFF` | **tests and the mock only** (loopback): no login, the operator is a stand-in |
| `CB_CONSOLE_SERVE_LOGIN_ISSUER`, `…_LOGIN_CLIENT_ID`, `…_NATS_URL`, `…_RECORDS_URL`, `…_RECORD_SIGNERS`, `…_MM_CHAT_URL`, `…_MM_TEAM`, `…_MM_CHANNEL`, `…_MM_PROJECT_CHANNEL`, `…_NATS_HOMES`, `…_MM_BRIDGE_BOT` | what `GET /settings/v1` serves to a person's host, under the host's own names (`CB_LOGIN_ISSUER` … `CB_MM_BRIDGE_BOT`, the keys as `CB_RECORD_SIGNERS`); each optional, unset is left out, none set serves an empty settings object; never the console's own issuer, client or NATS address. `…_NATS_HOMES` is still in the list only for hosts before 0.132.0, which run a channel over NATS only when it is listed there. Checked at the start: the three web addresses `https://`, the NATS address `tls://`, no user, query or fragment, every key entry a key, no blank, backslash, control, format (a bidi mark, a zero-width space) or lone surrogate character ([RT-6.48](../../docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings)) |
| `CB_CONSOLE_TRUSTED_PROXIES` | IPs or CIDRs of the proxies whose `X-Forwarded-For` gives `/settings/v1` a per-client bucket (20 a minute) beside the global 300 a minute; unset: the global bucket alone |
| `CB_CONSOLE_PIN_TAG`, `CB_CONSOLE_PIN_COMMIT` | the pinned release, `v<x.y.z>` and its 40-hex commit, both or neither |
| `CB_CONSOLE_PIN_TAG_FILE` | the tag object's bytes (`git cat-file tag v<x.y.z>`), its SSH signature checked once at the start |
| `CB_CONSOLE_RELEASE_SIGNERS_FILE` | the release keys, authorized_keys form (`ssh-ed25519` or `sk-ssh-ed25519`, no options); a pin that does not verify is served as `"pin": null` with its reason, never an earlier one |
| `CB_CONSOLE_MARKETPLACE_REPO` | the repository of Claude Code's marketplace at `GET /marketplace.json`, `owner/repo`, only an entry of `REPOSITORIES` in `scripts/package-start.py` (`dembaca/ai-agent-bus`, `dembaca/choirbus`), compared as written; any other value stops the start; unset: no marketplace, the path answers 404 |
| `CB_CONSOLE_MARKETPLACE_NAME` | the marketplace's name, default `choirbus`; Claude Code's rule (a letter or digit first, then letters, digits, `.`, `_`, `-`, no `..`, at most 64), not `claudeai-…` and none of Claude Code's own names, nor `official` beside `anthropic` or `claude` (compared without case); another value stops the start |

`console-settings-fingerprint <console address>` (a console script of this
package) fetches `/settings/v1` as a host will and prints the six fingerprinted
values and their fingerprint for the operator's hand-out; the values prove
nothing until compared with the services' own configuration
([the setup guide](../../docs/operator-guide.md#served-settings-and-the-fingerprint-hand-out)).
`GET /marketplace.json` serves Claude Code's marketplace beside `/settings/v1`,
under the same rate bound and from the same verified pin; without
`CB_CONSOLE_MARKETPLACE_REPO` the path answers 404
([RT-6.48](../../docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings)
steps 15 to 17; [the setup guide](../../docs/operator-guide.md#serving-claude-codes-marketplace)).

## The Keycloak client of the console's own (the lab's part)

- a **public** client with the authorization-code flow and PKCE enabled
  (the console is its own client, not the bus's device-flow client,
  ADR-014 point 6);
- one valid redirect URI: `<CB_CONSOLE_PUBLIC_URL>/callback`, exact;
- one valid post logout redirect URI: `<CB_CONSOLE_PUBLIC_URL>/`, exact
  (the logout's way back, RT-6.43 step 9; without it Keycloak refuses
  the logout's redirect);
- the **standard flow alone** (device authorization grant, direct access
  grants, implicit flow and service accounts off), refresh tokens on as
  Keycloak's default, and **no `offline_access`**: the server renews
  with the ordinary session's refresh token (RT-6.43 step 4);
- an **audience mapper** for the client: the verifier reads the client id
  in `aud` — Keycloak sets it only with one;
- no realm role: the login service takes a person's Homes calls by the bus's
  member group alone (RT-6.50 step 1), so the client needs neither Keycloak's
  `roles` scope nor a role scope mapping;
- a **group mapper** onto the `groups` claim: the match is the login
  service's — a top-level group with or without its leading `/` (`operators`
  and `/operators` are the same group, either way the mapper writes it), a
  subgroup only by its full path; `/` alone, a trailing `/` or white space
  refuses the start. With short names in the claim, any group of that name
  counts, a subgroup's too: keep the name unique in the realm or turn the
  full path on (RISK-49). The group marks the operators;
  it keeps nobody out (the owner's decision, ask n1:ai-agent-bus-dev:12489):
  to close the console to some people of the realm, close this client to
  them in Keycloak.

## The build version

The image build writes `build.json` (`{"version", "revision"}`) beside
`index.html`, with `console/web/scripts/build-info.mjs` (#182): the version
is the build argument `VERSION` (CI takes it from `.claude-plugin/plugin.json`),
the revision the build argument `REVISION`, the source commit. A build
without them says `unknown` in the labels and the metric and n/a in the
footer. The file is never served as a static file, not even by a path that
climbs out of `/assets/`. The server shows it as the `build` field of
`/v1/me`, as the series `choirbus_console_build_info{version,revision}` (1;
`unknown` where a value is missing; no other label) and the image carries it
as the OCI labels `org.opencontainers.image.version` and `.revision`. A run
from source has no `build.json`: both values are null.

Cache headers: files under `/assets/` (Vite's hashed names) are
`public, max-age=31536000, immutable`; `index.html`, the fallback to it for
any other path and `favicon.svg` are `no-cache` (revalidated on each load).

## Deployment notes

- **One replica.** The sessions live in memory (RISK-12: a restart logs
  everyone out, which is the state the pilot wants); a second replica
  would fight over login states and streams, and each login's NATS
  connection lives in the replica that made it.
- The Keycloak client needs **PKCE (S256)** and, in the **access token**:
  an **audience mapper** for the client id (`aud`, `azp`) and a **group
  mapper** onto `groups` (full path on, so the claim carries
  `/operators`; `CB_CONSOLE_OPERATOR_GROUP` names the group, with or
  without its leading `/`). **`preferred_username` is required** — it is the operator's
  name on every view — and `name` (the display name) is welcome.
- A `tls://` NATS URL needs the lab server's `handshake_first: true`
  (the console connects TLS first, as every host does).
- **`/healthz` is the readiness probe**; **`/livez` the liveness probe**.
  `/healthz` answers 200 when the settings held at the start and the NATS
  server answers on `CB_CONSOLE_NATS_URL` (a verified TLS handshake for
  `tls://`, a TCP connect for loopback `nats://`; asked at most every
  5 s), else 503 "the NATS server does not answer". It waits for no
  fleet: there is no reader before a login, and each login's connection
  renews and retries on its own. Its body names the pin's state (`pin: …`)
  and the marketplace's (`marketplace: served`, `off`, `not served: pin not
  verified` or `not served: pin before v0.111.0`) after the first line.
  `/livez` answers 200 while the server
  serves — **a liveness probe on `/healthz` would restart the pod while
  NATS is merely down**.

## Run

```bash
uv sync                       # installs the mcp package by path, editable
uv run python -m console_server

# the tests (the NATS ones run against a real nats-server, as mcp's:
# CI downloads it; locally point CB_NATS_SERVER at one)
CB_NATS_SERVER=./nats-server CB_TEST_NATS=1 uv run pytest -q
```

The image (`Dockerfile`, built from the repository root) carries the
built browser app and the server, no shell, not root, like the login
service's image. The release pins its bases by digest. `checks.yml`'s
`publish-console` job publishes it, and only after the console's two jobs
have passed: each push to `main` that changes `console/`, `mcp/` (the server's
path dependency) or that workflow builds it from the repository root and pushes `ghcr.io/dembaca/choirbus-console:<full commit
SHA>` and `:main`, with a build provenance attestation; the digest stands in
the job's summary, and a deployment names the image by its digest, never by a
tag — as `services/auth/README.md` puts it for the login service.
