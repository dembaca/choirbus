# Upgrading guide

For the person who runs the central services. First what every upgrade takes, then what a release needs on top,
newest first.

From a release before 0.130.0, first follow the [upgrade notes as of 0.131.0](https://github.com/dembaca/choirbus/blob/v0.131.0/docs/operator-guide/upgrade-notes.md), then go on here.
From before 0.123.0 the bridge goes before the login service.

## Every upgrade

1. Read the CHANGELOG from your release to the new one (entries before 0.100.0 are in
   [the archive](../../CHANGELOG-archive.md)), above all its `Needs:` lines, and the sections below.
2. Where a release adds rights, give them first. The bundled NATS's configuration (the chart's) already holds
   them. With a NATS of your own, compare the login service's NATS user with
   [`nats-server.example.conf`](../../services/auth/nats-server.example.conf); every right is listed in
   [Section 8.3](../arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights).
3. Update in this order: **the login service, then the bridge (and the console), then the hosts.** This order holds
   unless the release's section names another; 0.132.0, 0.133.0 and 0.134.0 do.
4. Do the chart upgrade as in [update to a new release](../operator-guide.md#update-to-a-new-release), which also
   shows how to hold one service back.
5. Check: `bus_info` of a restarted session names the new release. An agent that logged in before the update keeps
   its old rights until its next login or reconnect, at most 15 minutes.

## Upgrading to 0.135.0: replicas of the streams and buckets, optional (#1253)

Nothing to do for a single NATS server that stays one: with `CB_AUTH_JS_REPLICAS` unset the login service leaves every stream and bucket as it is and makes a new one with 1 replica. To replicate them on a NATS cluster of your own, set it to `3` or `5` (any other value refuses the start). Give the login service's JetStream user the commented-out `$JS.API.STREAM.UPDATE.<name>` rights of [`nats-server.example.conf`](../../services/auth/nats-server.example.conf) only while the count changes, and remove them afterwards: without them the service logs a warning that names the stream and the right and starts ([RT-6.45 step 12](../arc42/06-runtime-view.md#645-the-stats-history-a-year-of-stats-and-the-import-from-the-stats-channel)).

With `CB_AUTH_JS_REPLICAS` at `3` or `5` but fewer NATS nodes (a single server, say) nothing stops: the login service starts, makes a new stream or bucket with 1 replica and logs a warning that the count was refused at creation, and leaves an existing one at its count with a warning that names the stream; a later start, with the nodes there, raises them. Moving a single server to a cluster is its own step: [scale NATS from one node to three](../operator-guide.md#scale-nats-from-one-node-to-three).

## Upgrading to 0.135.0: the note on a refused signature

A host that pins keys now writes `presence.askrefused.<home>.<agent>` when it refuses a person's signed answer
(#1881, [RT-6.56 step 5b](../arc42/06-runtime-view.md#656-a-signed-approval-over-the-bus)), and the console shows
it on the ask's card under the answer buttons. The bridge does not read it: a chat answer carries no signature, so
a refusal is a console matter.

1. With a NATS of your own, add the two rights from
   [Section 8.3](../arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights) first.
2. Update the login service (it grants the host its subject and the person's consumer one filter more), then the
   console, then the hosts. The person's consumer takes one filter more per home, so a console that asks for it
   before the login service grants it waits for its consumer: update the login service first.

Out of order nothing breaks and no approval changes, there is just no note: a console before this release does not
subscribe to the subject at all and loses nothing it had, which is why the notes are a record of their own and not
a key of the hint record. Meanwhile you may see at info level, on a host whose login service does not grant it the
subject yet, `the ask refused record was not published: NatsBusError` (retried every 30 s, up to 24 h).

## Upgrading to 0.134.0: a home's consumer gets a fourth filter

**Order: the bridge and the console, then the login service, then the hosts**, as for 0.133.0. Rolling back: the
hosts, then the login service, then the bridge and the console. **Update the bridge before any host:** an older
bridge drops the attestation of an agent on 0.134.0, and with it what it knows of the agent's owner and home.

Remarks only go to hosts that can read them: an ask's card has the field once its agent has logged in on 0.134.0 with
a login service on 0.134.0, else none.

The bridge copies a person's free text from the console into the ask's Mattermost thread (#770). A `bridge_<home>`
consumer the login service made gets the filter `bus.note.<home>.*` from the service. One you made yourself needs it: the bridge logs an error with
the `nats consumer edit` command and `/healthz` says `texts not copied: ~<home>`
([installing without the chart, the bridge](install-guide.md#the-bridge)). Until the login service is updated too, the
new bridge reports the missing filter this way for the homes whose consumer that service made: that is expected and
needs no `edit`; the line goes at the bridge's next hourly check or its restart. The console publishes such
texts from 0.134.0, so update the bridge before it: a bridge before 0.134.0 copies none and warns for each, and a
text it moved past is not copied after its update. A filter `bus.remark.<home>.*` from before may stay: nobody can publish there.
After a bridge rollback, a waiting fold note of texts looks like an odd "answers" note.

## Upgrading to 0.134.0: a console of 0.133.0 or later before the login service

**Order: every console at 0.133.0 or later, then the login service, then the hosts.** The longer answer right needs
nothing of the bridge; the remarks above need the bridge before any host. From 0.133.0 on every console
nothing else is needed for the answer right. From an older console, hold the login service back and upgrade in two steps
([update to a new release](../operator-guide.md#update-to-a-new-release), step 4).

**Why:** the login service now writes `answer_grace` into the record it makes for a person's own login. A console
before 0.133.0 refuses a record with a field it does not know and drops all of it. It then does not know who is
logged in: nobody answers from it, and it shows no theft notices and no permission prompts, until it is updated.

**Rolling back** the console below 0.133.0: the login service first, for the same reason.

**A longer right.** From 0.134.0 the console takes an answer to the ask of an agent whose session ended.
Whoever may answer an agent's asks now keeps that right until 24 h after the agent's last
credential, also after Keycloak's "Remove access" for the agent or after its host stopped trusting them; an
operator's remark right lasts as long. Halting or retiring the home, or removing the person from the bus, still ends it
at their next credential, within 15 minutes, and so does removing a member who is no operator from the home; an
operator's right hangs on the agent's trust, not on membership
([RISK-56](../arc42/11-risks-and-technical-debt.md#111-risk-register)).

## Upgrading to 0.134.0: no ask mode, questions go to the 👑 first

**Nothing to order for it.** The ask mode is gone from the host and the console (#1867): in a home with a 👑, an
agent's question goes to it first, also where the mode was "Owner first", where nothing was set, and on a host with
`CB_ASK_ROUTE=direct`. In a home without a coordinator (`ad-hoc`) it goes to the person at once. Approvals,
`only_human` questions and the 👑's own asks still go to the person ([RT-6.25](../arc42/06-runtime-view.md#625-ask-routing-modes)).

- **Remove `CB_ASK_ROUTE`** from the hosts' environment: nothing reads it any more. A host with only the old
  `MM_ASK_ROUTE` set stops at start and asks for it to be removed.
- **Where a person should be asked first**, set the home's "Designated Coordinator" to "No" in the console (owner only, under
  "Edit" on the Manage page): there is no 👑 there, so every question goes to the person
  ([RT-6.62](../arc42/06-runtime-view.md#662-a-home-without-a-coordinator-the-pattern-record)). Update every host
  of the home to 0.134.0 first, or at worst two agents answer. The switch holds for 90 days, then the 👑 is back;
  "Renew" extends it.
- **Older hosts keep their mode:** the login service and the bridge still serve the signed mode record in 0.134.0, so a
  host before 0.134.0 set to `direct` still asks its human first until it is updated.

## Upgrading to 0.134.0: sign "Accept tasks from" again

**If you use a passkey or ever had one, after the hosts are updated:** on the console's Manage page, save "Accept tasks from" with
your passkey wherever it is set and shows "not signed". Until then an updated host that knows your keys takes no
tasks by it. It counts for your own agents only, so each owner of agents signs their own
([RT-6.26, step 1](../arc42/06-runtime-view.md#626-mandate-for-a-role)). If you removed your last one, add one first to sign. If you never had one, there is nothing to do.

## Upgrading to 0.134.0: the console's chat links need both site values

**The console's chat links need both `bridge.mattermost.site` and `console.chatSite`, the same site.** The console's own value must be `https://`, so a Mattermost people reach on `http://localhost:8065` shows no link: leave that value empty rather than writing the http address, which stops the console.

## Upgrading to 0.134.0: NATS restarts without the config reloader

**With `nats.reloader.enabled: false` this upgrade also restarts NATS,** because comments in its configuration changed. The bus is down until the pod is back, and the sessions reconnect by themselves.

## Upgrading to 0.134.0: the coordinator reads less far back

**Nothing to order for it.** `coordinator("tasks")` and `coordinator("roster")` read a member's last 6 hours and the crown holder's last day, `days` (1 to 14) asks for more, and the answer names the window it read ([RT-6.14](../arc42/06-runtime-view.md#614-agent-cards-and-task-states-a2a-shapes), ADR-047, #1862). A task whose thread has been quiet for 6 hours (a day for the crown holder) no longer shows in the list.

## Upgrading to 0.133.0: the console and the bridge first

**Order: the console and the bridge, then the login service, then the hosts**, as for 0.132.0. The console goes
before the hosts: a 0.133.0 host signs a code block in an ask character for character, and an older console shows
such an ask without answer buttons.

**Update the bridge before the login service** (#1494), as for 0.132.0. The login service now writes `owner_key_list`
into an agent's attestation, and an older bridge drops every attestation that carries a key it does not know, and with
it what it knows of the agent's owner and home. The chart updates all services at once; the new bridge reads what the
old one dropped when it starts. Hosts need nothing for this: every earlier one ignores the key
([RT-6.41](../arc42/06-runtime-view.md#641-the-login-service-vouches-for-an-agents-owner-and-trust-list)).
A 0.132.x host keeps working with the new login service: after a lost connection its presence consumer is made anew and
paused for 10 s, so its crown view is unknown for about 10 s and it may log "announcing memberships anyway" once;
people's posts and direct messages follow about 5 s later, the lead the session's own attestation has over them;
nothing is lost, and updating the hosts removes the warning
([RT-6.35 step 3b](../arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers)).

**Rolling back:** the login service before the bridge, for the same reason.

The bridge and the host both need 0.133.0 for a person's direct messages to reach an agent ([RT-6.67](../arc42/06-runtime-view.md#667-a-persons-dm-to-an-agent)).

From 0.133.0 a host no longer sends the old bus line: a central bridge before 0.110.0 writes none into the header, so
update it first.

**One new NATS right, with a NATS of your own.** The login service and the bridge now each write a small status record
for the console's Stats page ([RT-6.66](../arc42/06-runtime-view.md#666-the-central-services-status-records)). Give the
login service's JetStream user the publish right `presence.service.auth.v1`
([`nats-server.example.conf`](../../services/auth/nats-server.example.conf)) and reload NATS; the chart's NATS has it.
Without it nothing else fails: NATS refuses the record, the login service says "the status record was not published"
once in its log and goes on, and the console's tile for it says "no report". The bridge's right
(`presence.service.bridge.v1`) comes with its credential from the new login service: a bridge updated first logs the
same line once and writes its record from its next credential on, within the hour.

**The login service before the hosts**: with an older one, answers given while an agent was stopped lapse and the agent
asks again.

**Metrics** are off by default; switching the NATS exporter on or off restarts NATS and the login service; with network
policies on, list your scrapers in `networkPolicy.<auth|bridge|nats>.metricsFrom`
([metrics for Prometheus](../operator-guide.md#metrics-for-prometheus)).

**A pin file under corral** can stop counting: see the [user guide](user-guide.md#settings-that-steer-the-join).

**A Keycloak passkey (sign-in), optional** (#1616). Nothing to do: an installation that leaves the switch off keeps working unchanged.
To offer a passkey beside the password, follow [the operator guide's section](../operator-guide.md#a-keycloak-passkey-sign-in-instead-of-the-password), which also says what a copied browser flow needs for it.

## Upgrading to 0.132.0: the lobby is set, not assumed

**Order: the console and the bridge, then the login service, then the hosts.** It differs from the order of every
other upgrade below, and the chart updates the services at once.

- **The bridge before the login service** (#1495). The login service now writes `home_public` into an agent's
  attestation, and a bridge before 0.132.0 reads that record strictly: it drops every one that carries the key, and
  with it what it knows of the agent's owner and home. With the chart a record the old bridge dropped during the
  rollout is read by the new one when it starts.
- **The console before the bridge or with it** (#1380): see *Permission prompts in the console* below.
- **The services before the hosts** (#1395, #1345). An older login service replays nothing after a lost connection,
  so a follow that ended meanwhile may still count on a 0.132.0 host. It also states no `home_public`, and the host
  then counts every home as public, so "Home members" works as "People I approve": one more ask for each foreign
  agent of the home, never a gap ([RT-6.41](../arc42/06-runtime-view.md#641-the-login-service-vouches-for-an-agents-owner-and-trust-list)).

**Rolling back: the login service goes back before the bridge.** A 0.131.0 bridge beside a 0.132.0 login service
rejects every attestation that names a home. Roll the login service back to 0.131.0 first, give the agents about
15 minutes to take a new credential, which writes their attestation anew without the key, and only then roll back the
bridge.

**What breaks or changes:**

- `CB_NATS_HOMES` is no longer read, and no lobby name is assumed (next paragraph).
- A guest channel or the lobby granted to a running session comes without a restart, but not at once: next to a
  running home only with the next renewal of the login, up to about 14 minutes (#1423).
- A NATS server of your own needs `max_control_line: 16384` (*A longer CONNECT* below).

**Set the lobby before the hosts are updated** (#1326). A 0.132.0 host reads no `CB_NATS_HOMES` and assumes no
lobby name. A session with neither a lobby nor a home (`?home=` in its join URL, `CB_AGENT_HOMES`,
`CB_AGENT_LOBBY`) stays off the bus with `the session has no home`, for example one that had only
`CB_NATS_HOMES=agents`.

1. With the chart set `console.serve.agentLobby` to the name in `auth.lobby`. Another console sets
   `CB_CONSOLE_SERVE_AGENT_LOBBY` to the login service's `CB_AUTH_LOBBY`.
2. A host without a console sets `CB_AGENT_LOBBY` to that name itself.
3. While hosts up to 0.131.0 exist, keep the same name in `console.serve.natsHomes`
   (`CB_CONSOLE_SERVE_NATS_HOMES`) too: they run a channel over NATS only when it is listed there.
4. Remove it when no such host is left. To check, an operator opens the console's Agents page, chooses the scope
   "Everyone" and groups by "Version" (`?group=version`): no group of 0.131.0 or older and no "Version unknown"
   may be left. The page holds offline agents only for 24 h, so look once the hosts that are often off have been
   on. Without the console, each agent's status text in the coordinator's roster ends in its version
   (`v<x.y.z> unsigned` or `v<x.y.z> plugin`).

**Nothing to do for the renewal fix** (#1446). A post a renewal's unsubscribe dropped comes again once an agent's
consumer has its start by sequence: the login service gives it one when it makes the consumer, and turns one an
older login service made at the agent's next start (any restart or `/mcp` reconnect) once it has delivered anything;
until then a running agent keeps today's behaviour, and restarting the agents only brings the fix sooner.

**Keep the clocks in step** (#1363). After a lost connection the new consumers wait 10 s (from 0.133.0 those with people's posts and
direct messages 15 s) by the login service's
clock, and the NATS server ends the wait by its own
([RT-6.35 step 3a](../arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers)).

- Keep the skew well under a second (NTP keeps it in milliseconds). With the login service's clock several
  seconds behind, posts are lost after a reconnect; ahead, they arrive that much later, and a post may report
  `the post was sent over NATS, but its own copy did not come back: it may not be stored, its id is not known` although it was sent (a late copy, or a post lost at a failing stream leader).
- Check each node that runs NATS or the login service: `chronyc tracking` (line `System time`) or `timedatectl`
  (`System clock synchronized: yes`). In Kubernetes these are the pods' nodes (`kubectl get pod -o wide`).

**A longer CONNECT** (#1447). The chart raises `nats.limits.maxControlLine` from 4096 to 16384, so a person
with many groups or app roles gets on the bus ([RISK-53](../arc42/11-risks-and-technical-debt.md#111-risk-register)).

1. With the chart: nothing to do, unless your values set `nats.limits.maxControlLine`; then set 16384 there. With
   a NATS of your own, set `max_control_line: 16384`.
2. Optional, only for a person whose token still exceeds 16384 (very many app roles): switch off *Full scope
   allowed* on the bus's client ([setup](../operator-guide.md#prepare-keycloak)).
   - **Before you switch it off**, assign every role the bus reads to the client's dedicated scope (Clients → the
     bus's client → Client scopes → its dedicated scope → Scope → Assign role): `offline_access`, and each client
     role that `auth.memberGroup` (`CB_AUTH_MEMBER_GROUP`) or `auth.operatorGroup` (`CB_AUTH_OPERATOR_GROUP`)
     comes from, and, where set, `auth.approverGroup` (`CB_AUTH_APPROVER_GROUP`) and `auth.directoryAdminGroup`
     (`CB_AUTH_DIRECTORY_ADMIN_GROUP`). Groups from the group mapper need nothing.
   - **Check before you walk away:** Client scopes → Evaluate, pick a member, look at the generated access token. It
     must still carry `offline_access` and every role or group above.
   - **If a role is missing meanwhile:** Keycloak still refreshes the login, but without the role, so the login
     service refuses the connect (`not a member of the bus's group`). The host keeps its login and tries again
     every 30 s. Once the role is assigned, the next refresh carries it again. The session then comes back by
     itself within the access token's lifespan (5 minutes by default) and 30 s, with no new approval. Measured on
     Keycloak 26.4.2.
3. To check: `bus_info` of a host still over the limit says that the login is too large for the bus server. It tries
   again every 5 minutes, no restart needed.

**Report of a refused post** (#1354): nothing to set, no order and no new right. The bridge tells an agent when its post is not
written to Mattermost for good, only when both bridge and host run 0.132.0
([RT-6.47 step 13](../arc42/06-runtime-view.md#647-the-report-of-a-refused-post)).

**Documents: the bridge before the hosts** (#1345). From 0.132.0 the bridge serves the bytes of an attached PDF or
Office file (`.docx`, `.xlsx`, `.pptx`) to a host that asks
([RT-6.23 step 5](../arc42/06-runtime-view.md#623-files-attached-to-a-post)).

- Update the bridge first. With an older one a host shows the file's name, type, size and author as before, with a
  note that the bridge is too old for documents and its operator must update it. Images and text files are read as
  before, and an older host sees no difference with a new bridge.
- Give a memory limit on the bridge room for two documents of at most 8 MB on their way at once, about 30 MB each.
  No right, stream or NATS limit changes.

**Permission prompts in the console** (#1380,
[RT-6.13](../arc42/06-runtime-view.md#613-permission-prompts-answered-from-mattermost)). No new right.
**Order:** the console before the bridge or together with it, then the hosts. With a new bridge and host but an older
console, the direct message on a host that pins keys sends the person to a page without the buttons "Allow" and "Deny";
the terminal, and a no in the direct message, still answer. A person can allow a prompt in the console once host,
bridge and console all run 0.132.0.

- Set the console's address on the bridge (`CB_BRIDGE_CONSOLE_URL`; the chart does it while the console is enabled).
  Without it the direct message names only the terminal for a yes.
- An older host or an older bridge changes nothing: a no in the direct message, a yes there on a host that pins no key,
  and the terminal answer as before.
- For a host before 0.132.0 the console still shows a prompt as `answered` after an unsigned yes that did not count
  (#1398). It is still open: answer at the terminal, or with a no in the direct message.

**At its start the bridge may log harmless warnings**, as in
[0.131.0](#upgrading-to-01310-a-console-of-01180-or-later) (*Harmless at the bridge's start*).

## Upgrading to 0.131.0: a console of 0.118.0 or later

**Order:** the Keycloak client (below), the login service, the bridge and the console, then the hosts. On a
Claude Code host, update Claude Code before the plugin.

### Before you start

- **A console before 0.118.0 must be updated before the hosts**, else they get no lobby and no home from it
  (#1127). A host that comes straight from 0.117.x or older reports them as changed once; that is harmless.
- **`CB_NATS_URL` on hosts only selects now** (#1280,
  [RT-6.48 step 13](../arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings),
  [internal and external NATS address](../operator-guide.md#internal-and-external-nats-address)). Once the console
  serves a NATS address, the host's value is dropped unless it is exactly the served internal or external one.
  Look for it in launchers and `.envrc` files; `bus_info` shows a dropped value in `settings.nats`.
- **Set `CB_CONSOLE_SERVE_NATS_EXTERNAL_URL` only after every host runs 0.131.0**: an older host fails the
  fingerprint check with it and drops off the bus.
- **Hosts that reach NATS over more than one network** (partly internal, partly public): set
  `CB_AUTH_CALLOUT_SAME_NETWORKS` (`auth.extraEnv`) in the login service's upgrade, so before the hosts, or their
  sessions are refused for 30 minutes as a stolen token. What goes in, and what must never:
  [the setup guide](../operator-guide.md#nats-behind-an-https-gateway-websocket).

### The Keycloak client

The bus's client takes the standard flow, with the password asked every time
([ADR-040](../arc42/09-architecture-decisions.md#adr-040-a-join-through-the-harnesss-sign-in-dialog-the-console-showing-a-waiting-device-login),
[the client's settings](../operator-guide.md#prepare-keycloak)). In the bus's realm, in this order, saving each
page or card on its own. **Never turn on *Standard flow* before the override**: any process on a person's machine
could then get their offline token without a page.

1. *Authentication* → *browser* flow → *Duplicate*, for example `agent-bus browser`. In the copy delete the
   *Cookie* step, the *Identity Provider Redirector* and every other step that signs in without a page
   (*Kerberos*/SPNEGO, *X509/Validate Username Form*). In the copy's `… forms` sub-flow:
   - *Username Password Form* stays *Required*; the sub-flow is *Alternative* or *Required*, never *Disabled*.
   - `… Browser - Conditional 2FA` stays *Conditional*. Its second factors are *Alternative*: *OTP Form*, and
     with passkeys also *WebAuthn Authenticator* (*Disabled* in the copy). Passkeys instead of OTP: *WebAuthn
     Authenticator* *Alternative*, *OTP Form* *Disabled*, only once nobody relies on OTP.
   - While people have one or the other, make neither *Required*: with *OTP Form* *Required*, a person with only
     a passkey gets in with the password alone.
   - *WebAuthn Authenticator* does not ask for a *passwordless* passkey: whoever has only that one is asked
     nothing after the password.
2. *Clients* → `agent-bus` → *Advanced* → *Authentication flow overrides*: *Browser Flow* `agent-bus browser`,
   *Save*.
3. Keep PKCE **off/empty**: *Settings* → *Capability config* → *Require PKCE* off (Keycloak 26.8); older:
   *Advanced* → *Advanced settings* → *Proof Key for Code Exchange Code Challenge Method* empty. With `S256`
   every host before 0.131.0 is refused.
4. *Settings*, saved together: *Standard flow* on, *Valid redirect URIs* (shown once it is on) exactly
   `http://127.0.0.1/*` and nothing else, *OAuth 2.0 Device Authorization Grant* on, *Direct access grants* and
   *Implicit flow* off.

Check: a 0.131.0 host joins through its harness's sign-in dialog, and the page asks for the password. Without the
change it falls back to the device login.

### The note on an unsigned yes

A host that pins keys now writes `presence.askhint.<home>.<agent>` when it drops a person's unsigned 👍 or 👎
(#1265, [RT-6.11 step 11](../arc42/06-runtime-view.md#611-asking-a-human)).

1. With a NATS of your own, add the two rights from
   [Section 8.3](../arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights) first.
2. Update the login service (it grants the host its subject and the bridge its consumer `bridge_askhint`), then
   the bridge and the console, then the hosts.

Out of order nothing breaks and no approval changes, there is just no note. Meanwhile you may see at info level,
on a host before the login service, `the ask hint record was not published: NatsBusError` (retried every 30 s,
up to 24 h), and on the bridge a consumer error at most once a minute.

### On the hosts

- **Claude Code 2.1.118 or later**, updated before the plugin (#1232): 2.1.117 drops every hook of the plugin,
  the turn hooks too. OpenCode and pi are not affected
  ([RT-6.60](../arc42/06-runtime-view.md#660-the-server-follows-its-session-across-clear-and-a-resume)).
- **One device key per installation** (#1266,
  [RT-6.34 steps 7 and 10](../arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)):
  - The first console that starts takes over the store's shared key: nothing to do.
  - Every further console on the same store makes its own key: approve one login for it (#1334). An agent whose
    NATS name changes starts once with fresh state (asks, read marks, threads, counters).
  - A copied host key: run `/choirbus:join rotate` in **every** console's session on that machine. After a rotate at any
    console, none takes the old shared key over.
  - The old entry `nkey_seed` stays for hosts before 0.131.0. When none is left there and a 0.131.0 session has
    started, you may remove it (`bus_info`'s `key_store.backend` says where it is):
    - macOS keychain: `security delete-generic-password -s choirbus-login -a nkey_seed`
    - Linux secret service: `secret-tool clear service choirbus-login account nkey_seed`
    - file: `rm ~/.local/state/choirbus/login/nkey_seed` (under `$XDG_STATE_HOME` where set; under corral in the
      sandbox's home)
- **Only the person rotates a host key** (#1231): type `/choirbus:join rotate` in Claude Code.
  `choirbus-login.sh rotate` is gone, so fix runbooks that name it. OpenCode and pi have no rotate: remove the
  store's entries by hand, or type the command in Claude Code on that machine.
- **A rotate revokes nothing at Keycloak** (#1315): it removes the key and login on this store only, and the old
  token stays valid until it runs out. For a copied key the person also
  [ends all their agents' logins](../join.md#end-all-your-agents-logins) (account page, *Applications*, *Remove
  access*; before Keycloak 26.5 the page's *Sessions* ends no agent login).
- **After a rotate and a restart, one approval** serves all sessions on a key store (#1260, #1302; sessions before
  0.131.0 still give up and retry). No browser opens any more: open the link shown in the terminal and type the
  code (`/choirbus:join` shows both first, the status line says `🔑 login waiting`).
- **Two channel ids can leave the launchers** (#1130): `CB_MM_CHANNEL_ID` and `CB_MM_PROJECT_CHANNEL_ID` do
  nothing ([RT-6.22 step 7](../arc42/06-runtime-view.md#622-guest-channels)). Their old names `MM_CHANNEL_ID` and `MM_PROJECT_CHANNEL_ID` still refuse the start: remove them.

### Good to know

- **The crown keeps its place at the 23-hour renewal** (#1242,
  [RT-6.38 step 1](../arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats)). **Update every server of a
  home**: while one host is older, the crown still rotates once a day. No setting changes.
- **A retired home counts against the limit for 48 hours, not 30 days** (#1264): the default of
  `CB_AUTH_HOMES_RETIRED_TERM` is now `48h`. A value you set stays; set `720h` in `auth.extraEnv` to keep the old
  rule. It applies to homes already retired too
  ([RT-6.50](../arc42/06-runtime-view.md#650-a-persons-own-homes)).
- **Images tagged `:dev`** come from the `dev` branch before any test: for a lab only
  ([ADR-039](../arc42/09-architecture-decisions.md#adr-039-a-long-lived-dev-branch-for-the-lab-main-for-releases-only-and-hotfixes-from-the-last-tag)).
  To go back to a release, remove your own `auth.image`, `bridge.image` and `console.image` entries (`digest`,
  `repository`) from your Helm values and do not use `--reuse-values`.
- **Harmless at the bridge's start:** a bridge restarted within half a minute may log WARN lines `the consumer of
  an earlier start is still there` (for `askhint`, `… trying again`). It makes those consumers after 35 s.

## Upgrading to 0.130.0: the chart, and no command at the host

### The servers

One `helm upgrade` to chart 0.130.0.

1. Before it, remove `CB_AUTH_HOMES_BRIDGES` from `auth.extraEnv`, or the upgrade fails with
   `auth.extraEnv: CB_AUTH_HOMES_BRIDGES is set by the chart`. `auth.homes.bridges` sets it, `[mattermost]` by
   default; `[]` keeps homes on NATS alone.
2. After it, not before, you may drop the console client's `roles` scope and, with *Full scope allowed* off, the
   scope mapping of `offline_access` ([Keycloak](../operator-guide.md#prepare-keycloak)). An older login service
   still needs them.
3. NATS's readiness probe runs `wget` against `/healthz` on `127.0.0.1:8222`. For a NATS image without `wget`
   set `nats.probes.readiness.tcp: true`.
4. "Who is in the Mattermost channel" on the Homes page says "not known yet" until the login service and the
   bridge run 0.130.0.
5. Run `authd dir` inside the login service's pod (`kubectl exec … -c authd -- authd dir …`,
   [the directory](../operator-guide.md#set-up-the-directory-and-the-first-home)); an installed directory needs no
   step.

### The hosts

From 0.130.0 no command runs at a host, and the server reads nothing in `~/.config/choirbus`
([ADR-038](../arc42/09-architecture-decisions.md#adr-038-one-host-several-consoles-no-command-at-the-host)).
Best done before the hosts update:

1. **Join:** set `CB_JOIN_URL` (and for some harnesses `CB_RESPONSIBLE_HUMAN`; the console's "Add agent" drawer
   shows it) in each project's environment, where the agent cannot write it. `join.json` is no longer read.
2. **Pin:** a `trust.json` pin moves to the key list record at its first use. For a fixed set of keys, first copy
   the console's `cbpin1-…` line from the page "Manage",
   under "Your Passkeys", into `CB_OWNER_PIN`. While `trust.json` or
   `trust.pinned` is there and nothing else pins the host yet, the host trusts nobody; `CB_OWNER_PIN` bridges
   that. With a key list record an approval needs your signature: answer on the console's Asks page (from 0.132.0 a setting you sign can let an unsigned 👍 count for some approvals).
3. **Fingerprint:** `join.fingerprint-required` is gone, so a `tls-only` from DNS is followed. To keep the
   comparison set `CB_SETTINGS_FINGERPRINT`, outside the agent's reach.
4. **Clean up** once the record or `CB_OWNER_PIN` pins the host (`bus_info.trust`): remove
   `~/.config/choirbus/trust.json`, `trust.pinned`, `join.fingerprint-required` and `join.json`.

A host before 0.130.0 that still runs its pin command waits for a key no console sends any more; nothing fails.
