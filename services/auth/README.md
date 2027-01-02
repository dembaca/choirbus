# The login service

The login service gives an agent its identity on the bus: agents log in with
Keycloak's device flow, and this service issues them short-lived NATS
credentials (ADR-014, `docs/arc42/09-architecture-decisions.md`). Go, because
the NATS Go client brings the auth callout and user JWTs ready-made (the
owner's decision, 2026-11-22).

It reads its configuration from the environment, answers a health probe and,
with `CB_AUTH_NATS_URL` set, answers the NATS server's auth callout: it checks
the Keycloak token a host presents, issues the agent a user JWT for 15 minutes
and names it. What the service is and what the others are:
[section 5.1](../../docs/arc42/05-building-block-view.md#51-whitebox-overall-system);
the login and the consumers it makes:
[RT-6.34](../../docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak),
[RT-6.35](../../docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers);
the rights it hands out:
[section 8.3](../../docs/arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights).

Setting it up with NATS, Keycloak and the bridge (Mattermost is the bridge's), in order:
[the setup guide](../../docs/operator-guide.md).

## Layout

```
services/auth/
  cmd/authd/          the program: configuration, start, wait for a signal, stop cleanly; `authd dir` too
  internal/config/    configuration from the environment, validated (`internal/envname` reads the CB_ names)
  internal/httpserver/ the HTTP server and its health endpoint
  internal/metrics/   the metrics page on a listener of its own (section 8.4)
  internal/token/     the check of the Keycloak access token
  internal/app/       the callout's settings and wiring
  internal/callout/   the auth callout: request, nkey proof, channels, permissions, brake
  internal/consumers/ the streams and the agents' and people's consumers (RT-6.35)
  internal/directory/ the channel directory on NATS (RT-6.39)
  internal/admin/     the directory's HTTP API (RT-6.40)
  internal/dircli/    the command line for it, `authd dir`
  internal/homes/     which homes there are and what state they are in, for the bridge (RT-6.50)
  internal/homegroups/ a home's Keycloak groups, beside the directory (RT-6.61)
  internal/realm/     the bus's read right on Keycloak's users (RT-6.40)
  internal/passkeys/  the rule of a person's key list (RT-6.55)
  internal/theft/     the watch against a stolen token (RT-6.34)
  internal/notices/   the theft notices of the operator console (RT-6.34)
  internal/signedobj/ ADR-024's signed objects, read strictly
  internal/kvlist/    listing a key-value bucket's keys
  internal/testrealm/ a Keycloak stand-in for tests (JWKS over httptest, real tokens)
  Dockerfile          static binary on a minimal image, base image pinned by digest
  nats-server.example.conf  the server's side of the callout, placeholders instead of keys
```

The module is separate from the rest of the repository: `go build ./...` here
touches nothing outside `services/auth/`.

## Configuration

Read from the environment only. Nothing secret belongs in the repository, and
no default carries a credential. Unknown variables are ignored, so one
environment can serve several services.

**Names.** Every name carries the `CB_` prefix. A *former* name (`AUTH_…`,
`AUTHD_…`, `MM_STATS_CHANNEL`) is refused, never ignored, since ignoring one
would drop a protection without a word; so are a disagreement between an old and
a new name, an unexpanded `${NAME}` placeholder, and a setting removed since
(`CB_AUTH_MM_…`, `CB_AUTH_NAME_BINDING`, `CB_AUTH_HOMES_PLANB`). Any other name
is unknown and ignored (above). Who refuses, and with which message:
[docs/env-names.md](../../docs/env-names.md).

| Variable | Default | Meaning |
| --- | --- | --- |
| `CB_AUTH_LISTEN_ADDR` | `:8080` | `host:port` the server listens on; the port must be 1–65535 |
| `CB_AUTH_LOG_LEVEL` | `info` | `debug`, `info`, `warn` or `error` |
| `CB_AUTH_SHUTDOWN_TIMEOUT` | `10s` | how long a stop may take before it is cut off |
| `CB_AUTH_METRICS_LISTEN_ADDR` | — | `host:port` of the metrics page's own listener (`GET /metrics`, no token), checked like `CB_AUTH_LISTEN_ADDR`; empty: no metrics page, no probe of Keycloak and no read of the streams' size. An address that cannot be bound fails the start (exit 1). What the page holds: [section 8.4](../../docs/arc42/08-crosscutting-concepts.md#84-metrics-of-the-central-components) |

With `CB_AUTH_NATS_URL` set the service answers the auth callout, and these
apply. Secrets are always files, never values in the environment; example
values are placeholders.

The NATS server's side of it is in
[`nats-server.example.conf`](nats-server.example.conf): the callout's account
and the tenant's, the two users of this service, `auth_callout`, TLS and
JetStream, with placeholders instead of keys. A test starts a server from it.

Over `tls://` the service connects with the TLS handshake first, before the
server's INFO, as the agents' hosts do: the server needs `handshake_first` in
its `tls` block. For a server whose older clients still connect in the classic
order, give it a duration instead of `true` (`handshake_first: "300ms"`): it
waits that long for a TLS handshake, then lets a classic client in; set it to
`true` once every client speaks TLS first. A `tls://` list that mixes in another
scheme is refused at the start. A loopback `nats://` stays plain, and `CB_AUTH_NATS_URL` and
`CB_AUTH_JS_URL` refuse `ws://` and `wss://`: the service runs beside NATS, and
its own connection stays on the standard listener, as a person's credential
does (RT-6.36).

**The limit per source** (#652, `internal/callout/limit.go`). NATS turns every
connect into a callout request, so once NATS faces the internet a flood of bad
connects could fill the callout's slots and keep real agents out (RISK-11).
Each request first takes a token from its source's bucket, keyed by the
client's address as NATS hands it (`client_info.host`): an IPv4 address alone,
an IPv6 address by its /64. A source over its limit is refused before the host's
signature, the token or the directory is touched; a refusal costs the
request's decryption and its server signature only. A refused login takes 9
tokens more, unless the service caused the refusal itself (its own deadline, the
directory not answering), so a source that only fails gets about one try per 10 s
once its burst is spent, while an honest team is not held after an outage. At
most 10,000 buckets are kept; when that is reached the tenth with the most
tokens go, the full ones first, so a source in debt is the last to go and a
spray of new addresses never resets a flooder. A refusal is logged at info once
per source and minute, with the number refused since, else at debug. Behind an
HTTPS gateway every WebSocket login has the gateway's address: name the gateway
in `CB_AUTH_CALLOUT_GATEWAYS`, which gives it 20 times the rate and burst and a
bucket that is never evicted, and let the gateway limit per source itself, since
only it sees the clients' addresses (RISK-26). The limit holds per process, like
the theft guard: a restart forgets it, and the service runs as one instance
(what else it keeps only in its process, the rate of the console's reads of a
home's posts and the pauses it lifts among them: [replicas and availability of
the central services](../../docs/arc42/07-deployment-view.md#replicas-and-availability-of-the-central-services)).
Rate, burst and gateways:
`CB_AUTH_CALLOUT_RATE`, `CB_AUTH_CALLOUT_BURST`, `CB_AUTH_CALLOUT_GATEWAYS`
below.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CB_AUTH_NATS_URL` | — | the NATS server, `tls://` (plain `nats://` only on a loopback host; websockets are refused, see above); unset: no callout, health only |
| `CB_AUTH_NATS_SEED_FILE` | — | file with the nkey seed of the service's own NATS user, one of the server's `auth_users` |
| `CB_AUTH_ISSUER_SEED_FILE` | — | file with the account key seed that signs the responses and user JWTs; its public key is the server's `auth_callout.issuer` |
| `CB_AUTH_XKEY_SEED_FILE` | — | file with the curve key seed that decrypts requests and encrypts answers; its public key is the server's `auth_callout.xkey`. Plain requests are refused |
| `CB_AUTH_PLAIN_REQUESTS` | unset | `allow` instead of an xkey: the server sends requests unencrypted. An explicit opt-out, for a test server only |
| `CB_AUTH_NATS_CA_FILE`, `CB_AUTH_NATS_CERT_FILE`, `CB_AUTH_NATS_KEY_FILE` | unset | the CA for the server's TLS certificate (unset: the system's), and a client certificate with its key if the server asks for one |
| `CB_AUTH_NATS_TLS_NAME` | unset | the name the NATS server's certificate is checked against (and sent as SNI) in place of the URL's host, for `CB_AUTH_NATS_URL` and `CB_AUTH_JS_URL`: an in-cluster address beside a certificate that names only the public one; only with `tls://`, else the service does not start |
| `CB_AUTH_ACCOUNT` | — | the tenant's account the agents land in |
| `CB_AUTH_BRIDGE_NKEY` | unset | the central bridge's public user nkey (#318, RT-6.39 step 7): a connection with that key, its signature over the server's nonce and no token gets the bridge's credential, for an hour, with the rights of each home the directory binds to Mattermost and keeps open (`callout/bridge.go`). The bridge then needs no static user in the NATS configuration; the bridge connects again when its homes change. Only the bridge's default buckets and inbox prefix are covered |
| `CB_AUTH_LOBBY` | unset | the lobby's channel name; granted only to its members, like any channel. Unset, the service warns once at its start (`CB_AUTH_LOBBY is unset: …`): no session then gets a lobby over NATS (#428) |
| `CB_AUTH_SUBJECT_PREFIX`, `CB_AUTH_PRESENCE_PREFIX`, `CB_AUTH_STATS_PREFIX`, `CB_AUTH_GOALS_PREFIX`, `CB_AUTH_ASKCARDS_PREFIX`, `CB_AUTH_TRUST_PREFIX`, `CB_AUTH_PROMPTS_PREFIX`, `CB_AUTH_NAME_PREFIX` | `bus`, `presence`, `stats`, `goals`, `askcards`, `trust`, `prompt`, empty | subject prefix of channels and direct messages, of presence and crown claims, of the agents' `STATS` lines (stream `STATS`, RT-6.43; all of them must differ, and none may be `deliver` or `_INBOX`), of the homes' goal records (stream `GOALS`, RT-6.46), of the full ask cards (stream `ASKCARDS`, #667), of a person's signed trust objects (stream `TRUST`, ADR-024, RT-6.52 step 10a) and of the bridge's permission prompt records for the console (memory stream `PROMPTS`, RT-6.43 step 15), the start of agent names (none by default, #274: the bridge's `CB_BRIDGE_MM_BOT_PREFIX` makes the Mattermost bot's name; if set, a letter or digit first, and the MCP server's `name_prefix` must be the same) |
| `CB_AUTH_JS_REPLICAS` | unset | the replica count of the streams and buckets: `1`, `3` or `5`, anything else refuses the start. Unset, an existing stream is left as it is and a new one is made with 1 replica; set, a new one is made with that count (with 1 and a warning when the server refuses it, a single server for one; a later start raises it) and an existing one is brought to it by `STREAM.UPDATE`, never failing the start; the consumers (all durable) get no count of their own, since a durable consumer sits on its stream's nodes, and, above 1, a creation (and the `STATS` info) answered 10008 by a cluster that is still starting is tried again for 2 minutes (one budget for the whole start, shared by all waits; the consumers' own requests, the lookups of an existing directory bucket and the replica step do not wait; the step runs in the background beside the service); set above 1, so is a request with no answer within 5 s (no meta leader yet) and a creation answered 10005 (a node still offline; it also covers lasting causes such as too little storage, which wait out the budget before the fallback to 1), and when the 2 minutes end on 10005 the stream is made with 1 copy and a warning names it and says to set the count again and restart once all nodes are up ([RT-6.45](../../docs/arc42/06-runtime-view.md#645-the-stats-history-a-year-of-stats-and-the-import-from-the-stats-channel), [section 8.3](../../docs/arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights)) |
| `CB_AUTH_JS_SEED_FILE`, `CB_AUTH_JS_URL` | —, `CB_AUTH_NATS_URL` | file with the user nkey seed of the service's own user in the tenant account, the only one with JetStream API rights, and its server; required with `CB_AUTH_NATS_URL`: the service makes the streams and every agent's consumers (RT-6.35) and does not start without them. That user needs only (`TestTheDocumentedMinimalRightsSuffice`): publish `$JS.API.STREAM.CREATE.<S>`, `$JS.API.STREAM.INFO.<S>`, `$JS.API.CONSUMER.*.<S>` and `$JS.API.CONSUMER.*.<S>.>` for `<S>` = `BUS`, `PRESENCE`; `$JS.FC.PRESENCE.*.*` and `$JS.FC.*.*.PRESENCE.*.*` (the bye watcher's ordered consumer answers flow control there; without it the server logs a `Publish Violation` every few seconds and the watcher stalls; the second is the form a server with the feature flag `js_ack_fc_v2` uses, `$JS.FC.<domain>.<account hash>.<stream>.…`, off in nats-server 2.15 and granted ahead of a server default that has not arrived yet); `$JS.API.STREAM.CREATE.STATS` and `$JS.API.STREAM.INFO.STATS` for the `STATS` lines (RT-6.43), and `$JS.API.CONSUMER.*.STATS` and `$JS.API.CONSUMER.*.STATS.>` for the operators' consumers on them, and `<presence>.person.*.v1` for each console login's own record (RT-6.43); for the channel directory (RT-6.39), which also holds the trust index an operator's consumers are filtered by (RT-6.43), `$JS.API.INFO`, `$JS.API.STREAM.CREATE.KV_BUS_DIRECTORY`, `$JS.API.STREAM.INFO.KV_BUS_DIRECTORY`, `$JS.API.DIRECT.GET.KV_BUS_DIRECTORY.>`, `$KV.BUS_DIRECTORY.>`, and for its key listings `$JS.API.CONSUMER.CREATE.KV_BUS_DIRECTORY`, `$JS.API.CONSUMER.CREATE.KV_BUS_DIRECTORY.>` and `$JS.API.CONSUMER.DELETE.KV_BUS_DIRECTORY.*` (the first, without name and filter, is the subject nats.go remakes the listing's ordered consumer on when the reset falls into a reconnect, #767) and, for that ordered consumer's flow control, `$JS.FC.KV_BUS_DIRECTORY.*.*` and `$JS.FC.*.*.KV_BUS_DIRECTORY.*.*` (with another `CB_AUTH_DIRECTORY_BUCKET`, its name in place of `BUS_DIRECTORY`); for the attestations (RT-6.41) `$JS.API.STREAM.MSG.GET.PRESENCE` and `<presence>.attest.*.v1`; for the identity and anchor records of people (RT-6.42) `<presence>.identity.*.v1` and `<presence>.anchor.*.v1`, and for the key list record of a person (RT-6.55) `<presence>_keys.*.v1`, on a stream of its own, `KEYS`, whose five rights `$JS.API.STREAM.CREATE.KEYS`, `$JS.API.STREAM.INFO.KEYS`, `$JS.API.CONSUMER.*.KEYS`, `$JS.API.CONSUMER.*.KEYS.>` and `$JS.API.STREAM.MSG.GET.KEYS` are the trust objects' kind (without them the service starts with the carrier off, no record is written and the stream is tried again until a reload grants them); for the homes' goal records (RT-6.46) `$JS.API.STREAM.CREATE.GOALS`, `$JS.API.STREAM.INFO.GOALS`, `$JS.API.CONSUMER.*.GOALS` and `$JS.API.CONSUMER.*.GOALS.>` (without them the service starts with the goal records off, one throttled line, and makes the stream once a reload grants them); for the full ask cards (#667) `$JS.API.STREAM.CREATE.ASKCARDS`, `$JS.API.STREAM.INFO.ASKCARDS`, `$JS.API.CONSUMER.*.ASKCARDS` and `$JS.API.CONSUMER.*.ASKCARDS.>` (each console login's consumer on them; without them the service starts with the ask cards off, as the goal records); for the trust objects' carrier (ADR-024) `$JS.API.STREAM.CREATE.TRUST`, `$JS.API.STREAM.INFO.TRUST`, `$JS.API.CONSUMER.*.TRUST` and `$JS.API.CONSUMER.*.TRUST.>` (each agent's trust consumer; without them the service starts with the carrier off); for the bridge's own buckets `$JS.API.STREAM.CREATE.<B>` and `$JS.API.STREAM.INFO.<B>` for `<B>` = `KV_BUS_BRIDGE`, `KV_BUS_BRIDGE_SEEN` (the service makes the bridge's two buckets, 256 and 64 MiB, and its consumer `bridge_presence` at its start when they are missing, once, whether or not a bridge runs; without these four it starts all the same, logs one line naming them and the operator makes both buckets and the consumer by hand, the setup guide's appendix on installing without the chart, the bridge, and rights granted later take effect at the next start); for the permission prompts the console shows (RT-6.43 step 15) `$JS.API.STREAM.CREATE.PROMPTS`, `$JS.API.STREAM.INFO.PROMPTS`, `$JS.API.CONSUMER.*.PROMPTS` and `$JS.API.CONSUMER.*.PROMPTS.>` (a memory stream; without them the prompts stay off and no login is refused); for the STATS history (RT-6.45) `$JS.API.STREAM.UPDATE.STATS` (the in-place update of an existing stream's limits) and `<stats>.import.*` (the import's lines on `<stats>.import.<bot>`), granted before an upgrade starts the service, or the start stops with an error that names the update right; with `CB_AUTH_JS_REPLICAS` set (below) and only while the count changes, `$JS.API.STREAM.UPDATE.<S>` for the other streams and buckets (`BUS`, `PRESENCE`, `GOALS`, `ASKCARDS`, `TRUST`, `KEYS`, `PROMPTS`, `KV_BUS_BRIDGE`, `KV_BUS_BRIDGE_SEEN`, `KV_BUS_DIRECTORY`, `KV_BUS_NOTICES`; commented out in `nats-server.example.conf`, since an update right can change a stream's whole configuration): without it the service logs a warning that names the stream and the right and starts; for the theft notices the console shows until their owner confirms them (RT-6.34) `$JS.API.STREAM.CREATE.KV_BUS_NOTICES`, `$JS.API.STREAM.INFO.KV_BUS_NOTICES`, `$JS.API.DIRECT.GET.KV_BUS_NOTICES.>`, `$KV.BUS_NOTICES.>`, `$JS.API.CONSUMER.*.KV_BUS_NOTICES`, `$JS.API.CONSUMER.*.KV_BUS_NOTICES.>` (its bucket and each console login's consumer on it) and `$JS.FC.KV_BUS_NOTICES.*.*` and `$JS.FC.*.*.KV_BUS_NOTICES.*.*` (the flow control of the listing that keeps an owner under the cap), granted before an upgrade starts the service; without them, or without an answer from JetStream, the service starts with the console's theft notices off, logs `theft notices for the console are off: <reason>; trying again` at most every five minutes, tries again in the background, at the latest every minute, and takes the bucket once they are granted, without a restart; meanwhile the agents' notices on PRESENCE go on, the skipped writes are counted, and a person logs in without the notices consumer, which their next login makes (RT-6.35 step 6); an existing bucket with unsafe settings found at the first try still stops the start, while one found only by a later try (JetStream gave the first no answer within five seconds) keeps the console's theft notices off, is never opened and is logged as an error, at once and then at most every five minutes; subscribe `_INBOX.>` and `notice.confirm.*.*` (the owners' "Seen", which the service takes and answers none; a subscription the server refuses keeps the console's theft notices off as a missing bucket right does, since no "Seen" would be taken). The service opens a third connection, `authd-notices`, as this user for those confirmations, beside `authd` (the callout's user) and `authd-js` (this user): a NATS server that limits connections per user or account must allow one more; no new right is needed. For a closed home and the bridge's homes (RT-6.50 steps 8 and 12, #318): publish `<presence>.homestate.*.v1` (an agent's home state record), `<presence>.home.*.v1` (each channel's home record) and `_INBOX_bridge.>` (the answers to the bridge's requests, in the bridge's own inbox prefix, `CB_BRIDGE_INBOX`), and subscribe `bridge.members.mattermost.*` and `bridge.chatid.mattermost.*` (the bridge's two requests, which only the bridge's user may publish), on a fourth connection, `authd-homes`; without them the logins go on, and the server logs the refused publishes and subscriptions |
| `CB_AUTH_REQUEST_TIMEOUT` | `1.5s` | bound of one request (the token check, the directory, the answer), at most 1.8 s, or the service does not start (#1006): nats-server sends a client its first PING 2 s after its CONNECT, also during the login, and a Go client reads it before its PONG as a failed connect ("expected 'PONG', got 'PING'"); keep it below the server's callout timeout, and the server's `ping_interval` at 2 s or above |
| `CB_AUTH_CALLOUT_RATE` | `1` | the auth callout's requests per second and source (an IPv4 address, an IPv6 /64), 0 to 1000; `0` turns the limit off, logged as a warning at the start (see "The limit per source") |
| `CB_AUTH_CALLOUT_BURST` | `30` | the most requests a source may make at once, 1 to 10000 |
| `CB_AUTH_CALLOUT_GATEWAYS` | — | IP addresses and CIDR prefixes, comma-separated, that carry many clients: the HTTPS gateway in front of the NATS WebSocket listener, a load balancer that source-NATs, a known NAT. Each gets 20 times the rate and burst, keyed by its own address, so list a gateway by its address: a listed IPv6 /64 would give each of its addresses such a bucket. A wrong entry refuses the start. Behind a gateway, NATS hands the callout the gateway's address as the client's (the TCP peer; `X-Forwarded-For` goes only into NATS's own connection name), so the theft guard sees every WebSocket login from that one network (RISK-26, the setup guide's chapter 2). |
| `CB_AUTH_CALLOUT_SAME_NETWORKS` | — | Groups of IP addresses and CIDR prefixes, `;` between groups and `,` within one (`10.7.0.0/16,203.0.113.135/32;10.20.0.0/16,2001:db8:40::/48`): each group counts as one network for the watch against a stolen token, for an installation reached from several networks that are one place (a LAN behind a hairpin NAT and its public address; a VPN, a LAN and public addresses). At most 16 groups of 16 entries, nothing wider than IPv4 /8 or IPv6 /32, no two groups overlapping, no group overlapping a gateway prefix (and never the range the service sees gateway or proxy clients under); anything else refuses the start. The limit per source does not read it ([RT-6.34](../../docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), ADR-033 point 7, amended 2026-12-19). |
| `CB_AUTH_BRAKE_FILE` | unset | the emergency brake (below) |
| `CB_AUTH_KEYCLOAK_ISSUER`, `CB_AUTH_KEYCLOAK_JWKS_URL`, `CB_AUTH_KEYCLOAK_CLIENT_ID` | — | the realm and the bus's client |
| `CB_AUTH_KEYCLOAK_AUDIENCE`, `CB_AUTH_APPROVER_GROUP`, `CB_AUTH_APPROVER_CLAIM`, `CB_AUTH_TOKEN_LEEWAY` | client id, unset, `groups`, `30s` | see the token check |
| `CB_AUTH_CONSOLE_RP_ID`, `CB_AUTH_CONSOLE_ORIGIN` | unset | (RT-6.55 step 4) the relying party id and the web origin of the console's passkeys, both or neither (a mismatch or a value a browser would not make refuses the start); a person's first key is made for exactly this pair; unset: `PUT /v1/me/keys` answers 503 |
| `CB_AUTH_CONSOLE_CLIENT_ID`, `CB_AUTH_OPERATOR_GROUP`, `CB_AUTH_PERSON_PREFIX`, `CB_AUTH_PERSON_MAX_LOGINS` | unset, —, `person-`, `8` | the operator console's path (RT-6.43): the console's own Keycloak client (unset: no person's credential is issued; it must differ from the bus's client and audience), the group a token must list at every issue (required with the client; matched as `CB_AUTH_MEMBER_GROUP` is: a top-level group with or without its leading `/`, so `ops`, `/ops` or a client role mapped from an LDAP group, a subgroup only by its full path; `/` alone, a trailing `/` or white space refuses the start. Where the `groups` claim carries short names (the group mapper's full path off, or client roles mapped from LDAP groups), any group or role of that name counts, a subgroup's too, however the setting is written: for the operators' group that means reading the whole bus, so keep its name unique in the realm, or turn the mapper's full path on, where a subgroup matches only by its full path, RISK-49), and the start of a person's name (letters, digits, `-` and `_`, ending in `-`; it and `CB_AUTH_NAME_PREFIX` may not start each other), and how many logins one person holds consumers for at once (1 to 64). A console login writes the identity and anchor records too, as an agent's login does (RT-6.42 step 3, `callout/identity.go`): only a token that carries the group claim says whether its person is an approver and may lower the flag (an agent's login, or a console client with the group mapper); a console token without the claim keeps the flag of the same person's stored record. So give the console's client the group mapper, writing the approvers' group as `CB_AUTH_APPROVER_GROUP` names it (a top-level group matches with or without its leading `/`, so the console's full path `/X` and a short `X` are the same group; a subgroup's path `/parent/X` matches only itself, which holds only for a client whose group mapper writes full paths: with full path off, Keycloak writes a subgroup as its bare name `X`, so any group named `X` counts; any other form lowers the flag at every console login, which fails closed). To remove an approver at once: deactivate their Mattermost account, or take their anchor off the trusted humans |
| `CB_AUTH_LDAP_ID_CLAIM` | `ldap_id` | the token claim with the LDAP entry's id (a protocol mapper of the user attribute `LDAP_ID`): a Mattermost account that logs in over LDAP with that `auth_data` is proven to be the identity's ([RT-6.42 step 3](../../docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats)). `LDAP_ID` must be written by the LDAP federation alone: unmanaged attributes off or admin-only, no self-registration, no local accounts that could carry it, else a user could bind another person's Mattermost account to their own anchor |
| `CB_AUTH_DIRECTORY_BUCKET` | `BUS_DIRECTORY` | the channel directory's key-value bucket in the tenant account (ADR-016, RT-6.39): letters, digits, `-` and `_`. Until the one-time import from Mattermost has written `meta.imported`, every identity's anchor is its name of today, so agents keep their names; from then on the directory says who is a member (RT-6.39) |
| `CB_AUTH_ADMIN_LISTEN_ADDR` | — | where the directory's admin API listens (RT-6.40), `host:port`; empty: no admin API. Requires `CB_AUTH_DIRECTORY_ADMIN_GROUP`; without a certificate a loopback IP literal only (`127.0.0.1`, `::1`; `localhost` is not taken) |
| `CB_AUTH_ADMIN_TLS_CERT_FILE`, `CB_AUTH_ADMIN_TLS_KEY_FILE` | — | the admin API's certificate and key, together |
| `CB_AUTH_DIRECTORY_ADMIN_GROUP` | — | the Keycloak group (as the group mapper writes it, with or without the leading `/`) whose members administer the directory; nothing in the directory makes anyone an admin |
| `CB_AUTH_MEMBER_GROUP` | — | **required** (ADR-032 point 3): the Keycloak group (as the group mapper writes it, with or without the leading `/`) whose members may use the bus; unset, the start refuses. The agents' callout refuses a token without it (`login: not a member of the bus's group`), and so does the admin API's person rule (a console token), the person's credential too |
| `CB_AUTH_HOME_GROUPS_FILE`, `CB_AUTH_HOME_GROUP_PARENT` | unset | the Keycloak groups a home's owner may name ([RT-6.61](../../docs/arc42/06-runtime-view.md#661-a-homes-keycloak-groups)): a file of full paths, one per line, and one parent whose subgroups are all allowed. Both unset: no home names a group. A bad line refuses the start naming its number; so does a group that is or holds one of the bus's own role groups. With groups allowed and no `CB_AUTH_REALM_CLIENT_ID`, the start warns: the groups grant, but the bridge adds no group people |
| `CB_AUTH_DIRECTORY_IMPORTED` | `false` | set `true` once the one-time import has run: from then on a missing bucket is never made anew and a bucket without the import's mark refuses every login, instead of the bucket being made anew (RT-6.39; `directory.Open`) |
An invalid value stops the program at start with a message naming the variable.
A service that starts with half its configuration is worse than one that refuses.
A taken port is a start failure too, but exit code 1 rather than the
configuration's 2: the configuration was fine.

## Keys: making the static NATS keys

The server's static users and the account key are made once, by hand, before
the first start. Which keys are static, and the rule that a seed goes straight
into the secret store and is never printed: [the operator
guide](../../docs/operator-guide.md#make-the-keys-and-secrets). Everything else
— a person's and an agent's nkey — is made by the login service at runtime;
nobody handles those. The service reads a seed file at start, never a variable
that holds one.

**Tool.** `nsc` from the `nats-io/nats-tools` Homebrew tap
(`brew install nats-io/nats-tools/nsc`), or `nk` from `go install
github.com/nats-io/nkeys/nk@latest`.

```bash
# macOS: any directory only you can read, e.g. ~/.config/choirbus/secrets.
SEED_DIR=/run/secrets
umask 077    # the files are 0600 from the moment they exist

nsc generate nkey --user    | awk -v f="$SEED_DIR/callout-user.seed" 'NR==1{print > f} NR==2'
nsc generate nkey --account | awk -v f="$SEED_DIR/issuer.seed"       'NR==1{print > f} NR==2'
nsc generate nkey --curve   | awk -v f="$SEED_DIR/xkey.seed"         'NR==1{print > f} NR==2'
```

With `nk` instead, the seed is all it prints, and `-pubout` derives the public
key from the file without printing the seed:

```bash
umask 077
nk -gen user > "$SEED_DIR/callout-user.seed" && nk -inkey "$SEED_DIR/callout-user.seed" -pubout
```

Into a secret store, without the seed in argv (where `ps` would show it), and
the plain file gone afterwards:

```bash
vault kv put secret/bus/callout-user seed=@"$SEED_DIR/callout-user.seed"
vault kv put secret/bus/issuer       seed=@"$SEED_DIR/issuer.seed"
vault kv put secret/bus/xkey         seed=@"$SEED_DIR/xkey.seed"
rm "$SEED_DIR"/{callout-user,issuer,xkey}.seed
```

## Endpoints

| Path | Answer |
| --- | --- |
| `GET /healthz` | `200` with `{"status":"ok","service":"authd","version":"…"}`, always while the process runs |
| `GET` or `HEAD /metrics`, on the listener of `CB_AUTH_METRICS_LISTEN_ADDR` only | `200`, Prometheus's text format 0.0.4, no token; the metrics and their labels are in [section 8.4](../../docs/arc42/08-crosscutting-concepts.md#84-metrics-of-the-central-components). Any other path there `404`, any other method `405` |

`/healthz` is a liveness probe: it says the process is up and serving, not that
a dependency is reachable; mixing the two makes a dependency outage look like a
dead process.

Anything else, and any method other than `GET` and `HEAD`, gets `404` or `405`.

## Running it

```bash
cd services/auth
go vet ./... && go test ./...
go run ./cmd/authd
curl -s localhost:8080/healthz
```

As a container, from the repository root:

```bash
docker build -f services/auth/Dockerfile -t choirbus-auth services/auth
docker run --rm -p 8080:8080 choirbus-auth
```

Each merge to `main` that changes this directory publishes the image to
`ghcr.io/dembaca/choirbus-auth`, tagged with the full commit SHA (and a
moving `:main`), once the tests in `.github/workflows/auth.yml` passed. Deploy
it by the digest from that run's job summary, not by a tag; where and how is in
the [deployment view](../../docs/arc42/07-deployment-view.md).

Both base images are pinned by digest. A tag can be moved; a digest cannot, and
the running service should change only when this repository changes. When a
base image needs updating, the digest changes in the same pull request that
says why.

The final stage is `gcr.io/distroless/static-debian12:nonroot`: a Debian root
filesystem with the CA certificates and `/etc/passwd` and nothing else — no
shell, no package manager, no libc. The binary is static, so nothing else is
needed. It runs as `nonroot` (uid 65532).

## Token check (`internal/token`)

`token.Verifier` checks the Keycloak access token an agent presents (ADR-014,
point 6). The auth callout calls it with the request's deadline.

What is checked and what follows from it — the person from
`preferred_username` bound to `sub` (`email` is never read), the approvers'
group, the identity record: [section
5.1](../../docs/arc42/05-building-block-view.md#51-whitebox-overall-system) and
[RT-6.42 step
3](../../docs/arc42/06-runtime-view.md#642-peoples-posts-onto-nats). The two
mappers the check needs in Keycloak (an audience mapper for `aud`, a group
mapper for the claim): [the deployment
view](../../docs/arc42/07-deployment-view.md#software-to-infrastructure-mapping).
The audience mapper is not optional: Keycloak puts only `account` into `aud`
by default, and a token whose `aud` lacks the bus's client is refused as one
for another client.
What only this section says:

- **Signature and lifetime** against the realm's JWKS
  (`github.com/golang-jwt/jwt/v5`, keys from `github.com/MicahParks/keyfunc/v3`).
  Only the configured asymmetric methods pass (default RS256), also when the
  JWKS names no `alg`, so `alg: none` and an HS256 token keyed with the public
  key fail. The token must name a key id (`kid`) of a signing key: a key with
  `use: enc` or without `use` is never taken. `iss` must be the realm exactly;
  `exp` is required; `exp`, `nbf` and `iat` allow a clock skew of 30 s by
  default, 60 s at most. A token over 16 KiB is refused unparsed.
- **The bus's client:** `aud` (a string or a list) must contain the configured
  audience (default: the client id) and `azp` must be the client; `typ` must be
  `Bearer`, so no ID or refresh token passes.
- **Keys:** the JWKS is fetched hourly, and when a token names an unknown key,
  at most once a minute. A token with an unknown key in between is refused at
  once when the next fetch is more than 10 s away, and otherwise waits for it;
  the caller bounds `Verify` with a deadline of its own. Each fetch has 10 s,
  follows no redirect and reads at most 1 MiB. A realm that is down at the start
  is fetched again on the first token. Failed fetches go to
  `Config.KeyFetchError` for the caller to log.
- **Errors** are one reason each (`ErrAudience`, `ErrExpired`, `ErrIdentity`, …),
  without the token or a key id from it. The package does not log.
- **Tags** on the credential: `owner:<owner>`, `host-nkey:<nkey>`, and
  `approver` for a member of the approvers' group.
- **What it keeps:** the anchor per identity and the account index in the
  directory ([RT-6.39](../../docs/arc42/06-runtime-view.md#639-the-channel-directory-membership-and-anchors)),
  the theft guard's networks and the limit per source in the process
  (`internal/theft`, `internal/callout/limit.go`); the name itself is still
  computed from the request, not stored.
- **Limits:** 64 subscriptions, 1 MiB per message, plain NATS connections and
  the WebSocket listener (#658), no leafnode or MQTT; no JetStream API, no
  key-value subject, no `$SYS`, no `_INBOX` (the reasons: ADR-014 point 16, the
  rights themselves: [section
  8.3](../../docs/arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights)).
- **The proof** is `internal/callout/native_sender_test.go`: an embedded
  nats-server (the version in `go.mod`) with this callout, attacked on every
  subject and header, with controls that show the forgery succeeds once
  acknowledgements, schedules or rollups are allowed. An update of the NATS
  server (2.15.3 today) is allowed only after this suite is green on it.
- **Why 15 minutes from the check, not up to the token's `exp`** (decided,
  ADR-014 point 7): every issue checks the Keycloak token and the person again,
  and nothing issued can be used without the host's nkey seed.

**The brake holds the admin API too** (RT-6.39 step 4), on every route, at
the next request: a person a `sub:` or anchor line holds gets 403 `stopped by
the emergency brake`, administrators included. An identity the directory
does not know yet is compared by its username, the anchor its first login
would write, so a line of that name holds it before any login; one the
directory knows by its own anchor alone. A line `*` holds everyone the same
way except a bus client token of an administrator (`authd dir`, and their
agents' hosts too, never a console token), which keeps the routes that clean
up during a bus-wide stop (`cleanupRoutes` in `internal/admin`: halt a home,
remove a chat account or a claim, and the directory reads that find them);
nothing that adds, lifts a halt, retires, changes members, hands a home on or
reads a post; a key line of theirs holds them all the same, so add one for an
administrator whose host is in doubt. A configured brake file that cannot be
read answers 503 `the emergency brake cannot be read` to everyone who gets that
far. The brake comes before the login rule, so a console person it holds is
never enrolled. The API reads the caller's anchor only when the brake has a
line; a directory that cannot be asked answers 503. Each hold is logged
(`emergency brake`, `event` `held`, `by`, `sub`, `anchor`, the route).

**Audit.** One JSON log line per issue and per refusal (`event` `issued` or
`refused`) with the server id, the client's address, the connection's user
nkey, and once known the host nkey, owner, token `sub` and `jti`, agent name,
granted channels and the reason; one line per refused channel; one line per
request that is not answered. Never a token, a seed or a password.

**The NATS server's side** is
[`nats-server.example.conf`](nats-server.example.conf): accounts for the callout
service (with its nkey user) and for each tenant, and `authorization.auth_callout`
with `issuer` (the account key's public key), `account` (the callout's account),
`auth_users` (the service's nkey; at least one nkey user also makes the server
send the nonce a host signs) and `xkey` (so requests and answers are encrypted).
Only the users in `auth_users` bypass the callout. Rotating the issuer key means
changing the server's `issuer` and the service's seed file together; the server
knows one issuer at a time.

**Emergency brake.** `CB_AUTH_BRAKE_FILE` names a file with one key per line,
or `*` for everyone; `#` starts a comment. A line is a Keycloak identity by its
anchor or `sub:<sub>` — the anchor fixed at the identity's first login (its
username when that was free, else its `sub` in lower case, with a suffix `.1` to
`.8` when another identity already held that value), so a rename in Keycloak
does not change it: hold the anchor or the `sub`, never the name the person
shows today ([RT-6.39 step
4](../../docs/arc42/06-runtime-view.md#639-the-channel-directory-membership-and-anchors)).
A `sub:` line holds the Keycloak identity with that `sub` (the admin console
shows it as the user's ID; every `issued` and `refused` log line names it),
compared as it is; any other line holds the identity whose anchor it is,
compared in lower case.
An agent's `issued` log line names the `anchor` where it differs from the
username (`owner`); otherwise the username is the anchor
(`callout/service.go`).
A line that is neither key is logged once when the file is read, with its line
number (`line_no`), and holds nobody. The file is read again when it changes,
without a restart, and takes effect at the next issue, so within 15 minutes; the
sweep removes the person's consumers every 10 s, an agent's and a console
login's, by the anchor and the `sub` they carry ([RT-6.35 step
5](../../docs/arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers)).
Replace it atomically (write a new file, rename it over the old one). A
configured brake file that cannot be read stops everyone. Ending a connection at
once needs a disconnect through the server's system account; that is an open
point, not this service's job (RISK-28).

**Open points and known risks of the callout**

- **A stolen access token.** The host's nkey proves only that the connecting process holds some key, not that it is the host that made the device approval. Whoever steals an access token (300 s in the lab) can connect with a nkey of their own and gets an agent for up to 15 minutes (ADR-014 point 7); the watch against a copied one: [RT-6.34](../../docs/arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak), RISK-26 and RISK-27 in [section 11](../../docs/arc42/11-risks-and-technical-debt.md). Binding the token to the nkey (a claim the host adds at the device approval, or DPoP) would close it; that needs Keycloak's side and is not built.
- **A name is the realm's word** (ADR-032 point 3): the login service no longer
  compares it with a Mattermost account. The account index (name beside `sub`)
  follows the token's `preferred_username` at every login, and a name now
  carried by another `sub` moves only by the index's rules (`AccountIndex`,
  [RT-6.40 step
  7](../../docs/arc42/06-runtime-view.md#640-maintaining-the-channel-directory-and-the-import-from-mattermost)).
  That holds only as far as the realm's names can be trusted: no
  self-registration and no change of usernames in the realm, no identity
  brokering or federation that takes names from outside, and realm admins
  trusted as far as the chat's owners. Offboarding is Keycloak's and the
  directory's (disable the identity, or remove it from the homes): a person
  deactivated in Mattermost is no longer refused by the bus.
- **One tenant per account:** one service instance issues into one account
  (`CB_AUTH_ACCOUNT`), and rights inside a stream shared by tenants are not
  built (ADR-014 point 4).

## The directory from the command line (`authd dir`)

`authd dir <command>` is the command line for the channel directory's admin
API (RT-6.40); the same binary, no service is started. It logs in with
Keycloak's device flow on every run: it prints Keycloak's plain verification link
and a code, the person opens the link, logs in and types the code (never the
complete link, with which Keycloak would skip its code page), and the access token lives only in that
process's memory: never on disk, never printed, never in the environment.

| Setting | Flag | Environment |
|---|---|---|
| the admin API's base URL (https; http only on a loopback IP) | `--api` | `CB_AUTHD_DIR_API` |
| the Keycloak issuer | `--issuer` | `CB_AUTH_KEYCLOAK_ISSUER` |
| the bus's public client | `--client-id` | `CB_AUTH_KEYCLOAK_CLIENT_ID` |
| an extra CA for the API's certificate | `--ca-file` | `CB_AUTHD_DIR_CA_FILE` |

| Command | What it does |
|---|---|
| `ls`, `show <channel>` | the channels one may see, one channel with its revision |
| `create <channel> [--owner <sub>] [--public] [--bridge <product>]` | a new channel (admins); `--owner` only one's own `sub`: a home for another person is an offer; `--bridge mattermost` binds it to that product under its own name, as a home made on the Homes page, so the bridge carries it |
| `offer <channel> <name>` | offer a home to a person by chat username (admins): a new one, one without an owner, or one whose owner Keycloak no longer knows; they accept it in the console or with `accept` (RT-6.50 step 7). The owner of a home whose owner exists changes only by that owner's handover |
| `halt <channel> [--why <text>]`, `lift <channel>`, `retire <channel> --yes` | an administrator's halt, lifted only by an administrator, and the retirement of any home, which cannot be undone (RT-6.50 step 7) |
| `agents <channel> [--ask-mode …] [--mandate <home> …] [--mandate-off] [--debug …] [--debug-off]` | a home's agent settings (its owner's, or an administrator's; ADR-029), at least one; `authd dir -h` lists the values |
| `orphaned` | the homes whose owner Keycloak no longer knows (admins; needs `CB_AUTH_REALM_CLIENT_ID`) |
| `group ls <home>`, `group add <home> <path>`, `group rm <home> <path>` | a home's Keycloak groups (admins, [RT-6.61](../../docs/arc42/06-runtime-view.md#661-a-homes-keycloak-groups)): whether each counts and its people where the realm client reads them; add only a group the operator allows, by its full path (quote a path with spaces), set under the home's owner; over the group record's revision just read. A record that is no group record shows as unreadable with its revision, and `add` or `rm` replaces it over that revision |
| `accept <channel>`, `decline <channel>` | take over or turn down a home offered to you, as yourself (any person, RT-6.50 step 6) |
| `public <channel> on` or `off` | visibility (admins), over the revision just read |
| `chat-id <channel> <product> <id>` or `-` | the channel's chat id for one product, `-` removes it (admins), over the revision just read |
| `init` | marks a new directory that has nothing to import (admins, once; then `CB_AUTH_DIRECTORY_IMPORTED=true`) |
| `members add` or `rm <channel> <name>… [--sub <sub>…]` | members (the channel's owner), over the revision just read: by chat username, which the service resolves (all or nothing, each name printed with its `sub`), and after `--sub` by Keycloak id (RT-6.40 step 5) |
| `account show <name>`, `account set <name> <sub> [--rev N]`, `account rm <name> --rev N` | the Mattermost account index (admins): which identity a name resolves to, with `moved_from` when it moved; set creates without `--rev` and replaces over it |
| `pending`, `confirm <name>`, `drop <name>` | the claims of password accounts (with the full channels one waits on), an admin's confirmation over the listed revision, and deleting a claim over the listed revision |

`--json` writes the answer as the
server sent it, for pipes and scripts, not for a terminal (text output is the
cleaned one); an answer that is not JSON is an error and nothing is written. A change made meanwhile by
someone else ends with "changed meanwhile; run again" (exit 1); a usage
error exits 2. Text the server sends is printed without control characters.

## Tests

`go test ./...` covers the configuration (defaults, overrides, every rejection),
the server (health answer, method and path handling, clean shutdown) and the
token check: real JWTs signed with keys made in the test, a JWKS served by
`httptest`, and every refusal (wrong `aud` or `azp`, expired, a stranger's key,
`alg: none`, HS256, RS384 and PS256 when not configured, a key not for
signing, another issuer), a key rotation and a realm down at the start, both
with a JWKS that answers in 50 ms, and a fetch that is redirected or too large.
The callout's
tests run a real `nats-server` embedded with `auth_callout` and an xkey, and
connect real clients: a granted and a refused channel, publishing under
another name, an expired token, a nonce signed by another nkey, a
post that reaches another agent, another account that shares nothing, and the
emergency brake. The tests need no network, no container, no Keycloak and no
Mattermost.
