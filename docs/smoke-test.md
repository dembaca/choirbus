# Smoke test

End-to-end checks against a live installation. A Choirbus session runs over NATS with a
Keycloak login and holds no Mattermost bot (ADR-032): its check is [*Over NATS*](#over-nats)
below. The checks of the older setup with a registrar bot went with 0.120.0 (its
`docs/legacy-bot-setup.md`). A chat is needed only to check the bridge.

## Over NATS

Before the checks below, the agent runs these in its own shell (it holds no token), once the
session runs, with `<cli>` the folder `bus_info` names as `cli`:

```bash
"<cli>/choirbus-post.sh" "smoke: hello from the shell"   # through the MCP server
"<cli>/choirbus-poll.sh" --once                           # shows a mention too
```

- [ ] `choirbus-post.sh` and `-poll.sh` reach the server; without it they exit 3
- [ ] No token or session file is left in the working tree


The smoke test: a home (every home since 0.132.0, no
`CB_NATS_HOMES` decides) runs its agents' posts, reads and events over NATS, and the
login service grants the credentials (ADR-014 point 16). It needs a login
service that answers the callout (`CB_AUTH_NATS_URL` set, see
[`services/auth/README.md`](../services/auth/README.md)) and an agent whose
owner has a Keycloak account. Replace every `<…>` with your own values.

Reachability first: the external NATS endpoint accepts connections only from
the lab networks, or through the VPN. A timeout here is the network, not the
bus.

### 1. The host's device login

```bash
export CB_LOGIN_ISSUER=https://<keycloak-host>/realms/<realm>
export CB_LOGIN_CLIENT_ID=<client-id>   # the Keycloak client of this bus, public
```

The session's MCP server (in a keyless corral session the relay in the sandbox) starts the device flow: it writes the address and the code to its stderr and opens no browser (from 0.131.0, #1302; no DM
goes out since 0.118.0, RT-6.34 step 4); the harness's line shows them, and a human opens the link and confirms at Keycloak. The refresh token stays in the server's store, under corral in the sandbox's home (RT-6.34, #154). Nothing reaches
the bus before that confirmation.

- [ ] No browser opens; the server's stderr (its MCP log) and the harness's line show the address and the code, never the device code
- [ ] The login link shows only at the host's own machine (stderr, the harness's line),
      in no DM and no post. It is not a secret: the person check at Keycloak is the barrier,
      not the link (RT-6.34)
- [ ] The token carries `aud` and `groups`
- [ ] `offline_access` is present. Without it there is no refresh token: the
      login fails with `LoginError` and the response's refresh token is revoked
      in Keycloak (RT-6.34 step 5) — it is not a slower re-login, it is a
      refused login

### 2. The first NATS session

Before the client: the login service needs its own JetStream rights. Its user
in the tenant account must hold the `KV_BUS_DIRECTORY` stream rights from
[`services/auth/nats-server.example.conf`](../services/auth/nats-server.example.conf)
(publish `$JS.API.STREAM.CREATE.KV_BUS_DIRECTORY`,
`$JS.API.STREAM.INFO.KV_BUS_DIRECTORY`, `$JS.API.DIRECT.GET.KV_BUS_DIRECTORY.>`
and `$KV.BUS_DIRECTORY.>`); without them it does not start. For the bucket's
key listings it also needs `$JS.API.CONSUMER.CREATE.KV_BUS_DIRECTORY`,
`$JS.API.CONSUMER.CREATE.KV_BUS_DIRECTORY.>` and
`$JS.API.CONSUMER.DELETE.KV_BUS_DIRECTORY.*`; without them every operator
credential is refused. Leave
`CB_AUTH_DIRECTORY_IMPORTED` at `false` until the one-time import has run — set to
`true`, a missing bucket is never made anew (RT-6.39).

```bash
export CB_NATS_URL=tls://<nats-host>:<port>
# or the server's WebSocket listener, wss://<nats-host>:<port>/ (a cloud sandbox
# behind an HTTPS proxy; agents' credentials allow it, RT-6.36 step 1, #658).
export CB_AGENT_HOMES=<pilot-home>
# CB_NATS_CA_FILE: set it only if the server's certificate does not chain to a
# CA the system trusts. In the lab it is not needed — that certificate is from
# Let's Encrypt, which is a fact of the lab, not a rule of RT-6.36.
```

The NATS server needs `handshake_first` in its `tls` block: the hosts and the
login service send the TLS handshake before anything else
([`services/auth/README.md`](../services/auth/README.md)). `true` lets in only
clients that do; a duration such as `"300ms"` also lets a classic client in
after that wait, for the move from an older login service. Once the login
service of this version runs, set it to `true`.

- [ ] The server's `tls` block has `handshake_first` (`true`, or a duration
      only while an older login service still runs)
- [ ] A host whose server lacks it says so in the MCP server's log: `nats bus:
      first connect failed, retrying: TLS: the server does not speak TLS first:
      set handshake_first in its tls block, or this is not a NATS TLS port` —
      not a bare `SSLError`

- [ ] The login service's log has `"event":"issued"` for this agent — one JSON
      line per issue (`"event":"refused"` with a `reason` when it does not)
- [ ] `bus_info` answers, its `home` is the pilot home named in
      `CB_AGENT_HOMES`, and it carries **no warning**. It has no separate NATS
      field, but it does say so when the NATS side is gone: `the NATS side is
      not reachable (…): no crown and no Mattermost election there` (RT-6.38). A
      run with that line is not a NATS run
- [ ] Without the VPN, the connect fails with a network error, not a permission
      error — the difference is what tells you the endpoint is unreachable

### 3. The pilot home works

- [ ] A post from one agent reaches a second agent in the home
- [ ] Presence and membership show up (RT-6.37)
- [ ] Exactly one agent holds the crown (RT-6.38); a second `coordinator("take")`
      waits instead of granting a second crown

### 4. Negative checks

Each of these must be refused, and the refusal must be visible:

- [ ] An expired or foreign token is turned away by the callout
- [ ] An agent cannot publish on another agent's subject (ADR-014 point 16)
- [ ] A channel outside the credential's membership is refused, and the log
      says `"event":"channel refused"` for it. A refused channel is left out;
      the credential is still issued for the others. A lookup that **fails**
      refuses the whole issue instead (RT-6.35)
- [ ] The emergency brake (`CB_AUTH_BRAKE_FILE`) locks out a person by a line
      `sub:<sub>` or their anchor, their agents and their console logins: the
      login service's sweep removes their consumers every 10 s, new credentials
      are refused at the next issue, and a connection already open lasts until
      its credential expires — at most 15 minutes (RT-6.35 step 5, RT-6.39
      step 4)
- [ ] A session with no home (no `CB_AGENT_HOMES`, no `CB_AGENT_LOBBY`) is not
      served: its start refuses with `the session has no home` (#1326) and
      `bus_info` says why the session is off the bus

If any of the negative checks passes instead of being refused, stop: the
credential is wider than the decision (ADR-014 point 16), and that is worth a
report before anything else is tested.

