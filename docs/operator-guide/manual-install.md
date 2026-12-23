# Installing without the chart

The [Helm chart](../operator-guide.md#install-with-the-chart) is the supported way
([ADR-033](../arc42/09-architecture-decisions.md#adr-033-a-helm-chart-for-the-central-components)).
This appendix is for a NATS server of your own beside the chart, and for an installation that
runs the services without it. It also describes what the chart renders. Keycloak, Mattermost,
the keys, the directory and a person's access are the same either way: the
[setup guide](../operator-guide.md) has them.

Start the parts in this order: NATS, Keycloak, the login service, the bridge, the console. Each
service runs as exactly one instance, reads only its environment, and takes every secret as a
file whose path is the setting, mode 0600 or 0400 and owned by the user it runs as. An invalid
setting stops it at the start with a message naming the variable. Deploy the images by digest,
not by tag ([running it](../../services/auth/README.md#running-it)).

## NATS: JetStream, TLS, the auth callout and the static keys

Start from [`services/auth/nats-server.example.conf`](../../services/auth/nats-server.example.conf).
It holds no key: every name in angle brackets is replaced at the installation, with public keys
and file paths only. A test starts a server from it, so it does not rot. The server must be
**dedicated to the bus**: the auth callout covers the whole server. NATS's operator and JWT mode
is not supported.

1. **The static keys** of *Make the keys and Secrets*: only the public keys go into the
   configuration. Without the console's metrics page, remove its user block and its `auth_users`
   entry: a placeholder left in stops the server's start.
2. **TLS with the handshake first:** the `tls` block with `handshake_first: true`. The hosts and the
   login service start TLS before the server's greeting; a server without it never answers them.
   Clients connect with `tls://nats.example.test:4222`.
3. **JetStream** with a store directory, on for the tenant account (`BUS`) only. Do not create the
   bus's streams: the login service makes them with the settings they need. Give JetStream at least
   1 GiB each for `BUS` and `STATS` (`max_file_store`) and 4 MiB of memory store for `PROMPTS`
   (`max_memory_store`, and the account's `max_mem` where it sets one). Without room for `BUS`,
   `PRESENCE` or `STATS` the login service does not start; without room or rights for the others
   it starts with that part off and logs which. Each stream's limits:
   [the resource directory](../arc42/08-crosscutting-concepts.md#resource-directory).
4. **The two accounts.** `AUTH` holds the login service's callout user and nothing else; `BUS`
   holds the login service's JetStream user and the console's metrics user. Copy their permission
   blocks as they are: each is the minimum a test pins
   ([the rights matrix](../arc42/08-crosscutting-concepts.md#rights-matrix)).
5. **The bridge has no static user.** It logs in through the callout with its own key, once the
   login service's `CB_AUTH_BRIDGE_NKEY` names it; its credential carries the rights of each home
   the directory binds to Mattermost. Its names stay its defaults (buckets `BUS_BRIDGE`,
   `BUS_BRIDGE_SEEN`, stream `BUS`, deliveries `deliver.bridge`, inbox `_INBOX_bridge`): the
   credential grants no others.
6. **The auth callout.** `auth_callout.issuer` is the public account key, `auth_callout.xkey` the
   public curve key, `auth_users` the static users. Keep `authorization.timeout` (3 s in the
   example) above the login service's `CB_AUTH_REQUEST_TIMEOUT` (1.5 s by default, at most 1.8 s:
   the server sends a client its first PING 2 s after its CONNECT). Leave `ping_interval` unset or
   at 2 s or above.
7. **An administration user of your own** for the `nats` command line, only while you need it: an
   nkey user in the tenant account, listed in `auth_users`. **Without a permission block it may do
   anything in the account.** Take it out again afterwards, reload or restart the server, check
   that its seed is refused, then delete the seed. The command line needs `--tlsfirst`:

   ```bash
   export NATS_URL=tls://nats.example.test:4222
   alias nats='nats --tlsfirst --tlsca /path/to/ca.pem --nkey /path/to/ops-user.seed'
   ```

**Before NATS faces the internet.** Every connect becomes a request to the one login service:

- Limit connections per source address in front of NATS, and set `max_connections`,
  `max_control_line` and `authorization.timeout` on the listener that faces the internet.
  `max_control_line` bounds the CONNECT, which carries the person's access token: the chart's
  16384 holds a token with about 250 full-path groups; the server default of 4096 keeps a person
  with about 45 of them off the bus (#1447, RISK-53 in the [risk register](../arc42/11-risks-and-technical-debt.md#111-risk-register)).
- Reach no static user from outside: keep them on an inner listener, so the callout is the only
  way in.
- The login service limits its callout per source itself, 1 a second with a burst of 30 per IPv4
  address or IPv6 /64 (`CB_AUTH_CALLOUT_RATE`, `CB_AUTH_CALLOUT_BURST`). Name every address that
  carries many clients in `CB_AUTH_CALLOUT_GATEWAYS`: an HTTPS gateway, a load balancer that
  source-NATs (`externalTrafficPolicy: Cluster`), a shared NAT. The `client_host` of the login
  service's `issued` lines shows them.

**A WebSocket for cloud agents.** A cloud sandbox often reaches the internet only through an
HTTPS proxy on 443. Its host then connects with `CB_NATS_URL=wss://<host>/nats`
([RT-6.36](../arc42/06-runtime-view.md#636-a-home-runs-over-nats) step 1). On your side: a
`websocket` block on the NATS server (its own inner port; `no_tls` only where your gateway ends TLS
on the same machine or network) and a route from `/nats` on 443, with the upgrade headers passed
on and a limit per source address. List the gateway in `CB_AUTH_CALLOUT_GATEWAYS`. The login
service then sees every WebSocket client at the gateway's address, so its theft guard cannot tell
them apart (RISK-26), and a proxy that intercepts TLS reads the agent's access token (RISK-43). The
chart does not render this listener.

## The login service

The image `ghcr.io/dembaca/choirbus-auth`. The full table with defaults is in
[its README](../../services/auth/README.md#configuration). What an installation sets:

| Setting | What it is |
|---|---|
| `CB_AUTH_LISTEN_ADDR` | the health listener, `:8080` by default |
| `CB_AUTH_NATS_URL`, `CB_AUTH_JS_URL` | `tls://nats.example.test:4222`; the second defaults to the first |
| `CB_AUTH_NATS_CA_FILE` | your CA, if the server's certificate needs one |
| `CB_AUTH_NATS_TLS_NAME` | the name to check the server's certificate against, where the URL's host is not on it (an in-cluster address) |
| `CB_AUTH_NATS_SEED_FILE`, `CB_AUTH_ISSUER_SEED_FILE`, `CB_AUTH_XKEY_SEED_FILE`, `CB_AUTH_JS_SEED_FILE` | the four seeds |
| `CB_AUTH_ACCOUNT` | the tenant account, `BUS` |
| `CB_AUTH_KEYCLOAK_ISSUER`, `CB_AUTH_KEYCLOAK_JWKS_URL`, `CB_AUTH_KEYCLOAK_CLIENT_ID` | the realm, its keys and the bus's client |
| `CB_AUTH_MEMBER_GROUP` | required: the members' group |
| `CB_AUTH_APPROVER_GROUP`, `CB_AUTH_DIRECTORY_ADMIN_GROUP` | the approvers' and the directory administrators' groups; a value that is `/`, ends in `/` or holds white space refuses the start |
| `CB_AUTH_BRIDGE_NKEY` | the bridge's public key |
| `CB_AUTH_LOBBY` | the lobby's name |
| `CB_AUTH_ADMIN_LISTEN_ADDR`, `CB_AUTH_ADMIN_TLS_CERT_FILE`, `CB_AUTH_ADMIN_TLS_KEY_FILE` | the directory's admin API and its certificate (without one, a loopback address only) |
| `CB_AUTH_DIRECTORY_IMPORTED` | `true` once `authd dir init` marked the directory |
| `CB_AUTH_CONSOLE_CLIENT_ID`, `CB_AUTH_OPERATOR_GROUP` | the console's client and the operators' group, only with the console |
| `CB_AUTH_CONSOLE_RP_ID`, `CB_AUTH_CONSOLE_ORIGIN` | the console's passkeys: its host name and origin, both or neither |
| `CB_AUTH_BRAKE_FILE` | the emergency brake |

Leave the subject prefixes at their defaults unless you change them on every side. It holds no
Mattermost setting; `CB_AUTH_MM_URL`, `CB_AUTH_MM_TEAM`, `CB_AUTH_MM_TOKEN_FILE` and
`CB_AUTH_NAME_BINDING` refuse its start. It makes the streams, the directory's bucket, the
bridge's buckets and every agent's consumers itself, and does not start without its JetStream
rights.

## The bridge

What it does, every setting and its NATS rights:
[`services/bridge/README.md`](../../services/bridge/README.md).

1. **Its homes** are every home the directory binds to `mattermost`, unless halted or retired; a
   new home needs no restart. Leave `CB_BRIDGE_HOMES` unset: set, it pins the homes instead. Its
   rights come with its credential, and a new home's a few seconds after its record (each such
   reconnect pauses its record readers for up to about 35 s). While the login service is down
   the bridge retries every 2 s.
2. **Its buckets and consumers** are made by the login service at its start, when its JetStream
   user has `$JS.API.STREAM.CREATE` and `$JS.API.STREAM.INFO` on both bucket streams; without
   them it logs `bridge resource not made`, and the bridge, which refuses to start without its
   buckets, says so. Then grant the rights and restart the login service, or make them once with
   an administration user (step 7 of the NATS section), from the bridge's own configuration
   files and never in another shape (the bridge refuses a bucket that differs):

   ```bash
   nats stream add --config services/bridge/internal/store/bucket.json
   nats stream add --config services/bridge/internal/store/seen_bucket.json
   nats consumer add PRESENCE bridge_presence --filter 'presence.*.*' \
       --target 'deliver.bridge.presence' --deliver last_per_subject --ack none --defaults
   ```

   Its other consumers it makes itself. A home's consumer carries three filters, `bus.ch.<home>.*`, `bus.hu.<home>.*` and
   `bus.ans.<home>.*`; the last carries a person's answers from the console into the ask's thread.
   The bridge checks them at its start and hourly; a consumer without the third is an error line
   naming the home and this command (the edit replaces the list):

   ```bash
   nats consumer edit BUS bridge_payments-dev \
       --filter 'bus.ch.payments-dev.*' --filter 'bus.hu.payments-dev.*' \
       --filter 'bus.ans.payments-dev.*'
   ```

3. **Its Mattermost access:** `CB_BRIDGE_MM_URL`, `CB_BRIDGE_MM_TEAM`, `CB_BRIDGE_MM_TOKEN_FILE`,
   and for the agents' own bots `CB_BRIDGE_MM_ADMIN_TOKEN_FILE` with `CB_BRIDGE_MM_BOT_PREFIX`
   (both or neither).
4. **Its records.** `CB_BRIDGE_SIGNING_KEY_FILE` is the signing key. It serves the signed records
   on its main listener (`CB_BRIDGE_LISTEN_ADDR`, loopback by default): the ask mode, mandate,
   debug and crown records, and the release record with `CB_BRIDGE_RELEASE_SIGNERS_FILE`,
   `CB_BRIDGE_RELEASE_VERSION` and `CB_BRIDGE_RELEASE_WITHDRAWN`. Your TLS proxy on the console's
   host sends the `GET` paths under `/register/v1/` to it
   ([the endpoints](../arc42/07-deployment-view.md)); name the proxy in
   `CB_BRIDGE_TRUSTED_PROXIES`.
5. **The console link in a home's header** (optional): `CB_BRIDGE_CONSOLE_URL`, the console's
   origin only. The bridge builds the link from it alone
   ([RT-6.6 step 7](../arc42/06-runtime-view.md#66-coordinator-crown-and-presence-lease)).
6. **The crown beat:** `CB_CROWN_BEAT_SEC` is the hosts' setting (default 60 s, at least 15); the
   bridge reads it too. Set it alike on the hosts and the bridge, or on neither
   ([RT-6.38 step 12](../arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats)).
7. **Start it** after the login service, then check `GET /healthz`. `/healthz` stays 200 for a
   missing answers filter on purpose; alert on the log line or the body line
   `answers not noted:`.

## The console

The image `ghcr.io/dembaca/choirbus-console`
([the console on the bus (RT-6.43)](../arc42/06-runtime-view.md#643-the-console-on-the-bus-as-its-operator)).

| Setting | What it is |
|---|---|
| `CB_CONSOLE_ADDR` | where it listens |
| `CB_CONSOLE_PUBLIC_URL` | `https://console.example.test`, required |
| `CB_CONSOLE_ISSUER`, `CB_CONSOLE_CLIENT_ID` | the realm and the console's client |
| `CB_CONSOLE_OPERATOR_GROUP` | the operators' group, required, the same as `CB_AUTH_OPERATOR_GROUP` |
| `CB_CONSOLE_NATS_URL`, `CB_CONSOLE_NATS_CA_FILE`, `CB_CONSOLE_NATS_TLS_NAME` | NATS, your CA, and the name to check its certificate against where the URL's host is not on it |
| `CB_CONSOLE_DIRECTORY_API`, `CB_CONSOLE_DIRECTORY_CA_FILE` | the login service's admin API and its CA; unset, the Manage page is off |
| `CB_CONSOLE_SERVE_*` | what it serves to a person's host ([served settings](../operator-guide.md#served-settings-and-the-fingerprint-hand-out)) |
| `CB_CONSOLE_PIN_*`, `CB_CONSOLE_RELEASE_SIGNERS_FILE` | [the version pin](../operator-guide.md#the-version-pin-and-its-signature-check) |
| `CB_CONSOLE_TRUSTED_PROXIES` | your reverse proxy, so the settings endpoint's bound counts each client |

The console has no static NATS user: a leftover `CB_CONSOLE_NATS_SEED_FILE` refuses its start.
The unattended metrics page is extra: the metrics user, `CB_CONSOLE_METRICS_LISTEN_ADDR`,
`CB_CONSOLE_METRICS_NKEY_SEED_FILE` and `CB_CONSOLE_METRICS_TOKEN_FILE`
([env-names](../env-names.md#the-console-44)).

## A host without a console

Without a console, a person's host takes these values by hand, out of band:

| Setting | Value in the example |
|---|---|
| `CB_AGENT_LOBBY` | `agents`, equal to `CB_AUTH_LOBBY` |
| `CB_AGENT_HOMES` | their home, `payments-dev` (per project) |
| `CB_NATS_HOMES` | only on a host before 0.132.0: every channel of their session, `payments-dev,agents` |
| `CB_NATS_URL` | `tls://nats.example.test:4222` |
| `CB_LOGIN_ISSUER` | `https://auth.example.test/realms/example` |
| `CB_LOGIN_CLIENT_ID` | `agent-bus` |
| `CB_MM_BRIDGE_BOT` | `bus-bridge` |
| `CB_RECORDS_URL` | the bridge's address, `https://console.example.test` |
| `CB_RECORD_SIGNERS` | the entry `bridge-keygen` printed |
| `CB_TRUSTED_HUMANS` | whose yes counts for their agents: theirs to choose |

Plus `CB_NATS_CA_FILE` where your NATS certificate needs it. The keys in `CB_RECORD_SIGNERS`
decide which records a host believes: hand them over by a way you trust.
