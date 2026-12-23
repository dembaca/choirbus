# Upgrade notes

Steps a release needs beyond [updating with the chart](../operator-guide.md#update-to-a-new-release),
newest first. Each release's `Needs:` lines in the [CHANGELOG](../../CHANGELOG.md) are the short
form; this page is the long one. Releases before 0.118.0 are not listed: their steps are in their
CHANGELOG entries, and no host before 0.118.0 still runs since 0.122.0.

The rights named here go into the NATS user the login service connects as. Where you run the
bundled NATS, the chart's configuration already holds them; with a NATS of your own, compare it
with [`services/auth/nats-server.example.conf`](../../services/auth/nats-server.example.conf).
Every right is listed in [Section 8.3](../arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights).

## Upgrading to 0.132.0: the lobby is set, not assumed

A host of 0.132.0 reads no `CB_NATS_HOMES` and assumes no lobby name (#1326). Without a served or
set lobby a session runs without one, and a session that has no home either (no `?home=` in its
join URL, no `CB_AGENT_HOMES`, no `CB_AGENT_LOBBY`) does not get on the bus: `the session has no
home`. A host that had only `CB_NATS_HOMES=agents` is such a session.

**Before the hosts are updated:**

- With the chart, set `console.serve.agentLobby` to the name in `auth.lobby`. Another console sets
  `CB_CONSOLE_SERVE_AGENT_LOBBY` to the login service's `CB_AUTH_LOBBY`.
- While hosts up to 0.131.0 exist, keep the same name in `console.serve.natsHomes`
  (`CB_CONSOLE_SERVE_NATS_HOMES`) too: they run a channel over NATS only when it is listed there.
  Remove it once no host of 0.131.0 or older is left. The console's Agents page shows that to an
  operator: choose the scope "Everyone" and group by "Version" (`?group=version`). There is one
  group per version an agent's presence states, oldest first, with "Version unknown" on top for
  those that state none; where the console pins a verified release, an older group says "older
  than v<x.y.z>". When no group of 0.131.0 or older and no "Version unknown" is left, no host needs
  the name there. The page holds offline agents only while the presence stream keeps them (24 h),
  so look once the hosts that are often off have been on. Without the console, each agent's status
  text ends in its version (`v<x.y.z> unsigned` or `v<x.y.z> plugin`), which the coordinator's
  roster lists.
- A host without a console sets `CB_AGENT_LOBBY` to that name itself.

**The login service before the hosts** (#1395). From 0.132.0, a host that reconnects after a lost
connection reads its follows, goals and key lists again, which the login service of 0.132.0 replays
at that login. Until the replay is in, the host counts no follow record it had kept. Against an
older login service, which replays nothing, the host keeps counting the record it had, so a follow
that ended while the connection was down may still count. That grants nothing beyond the follow
that was once given. Still, update the login service first, then the hosts.

**Keep the clocks in step.** After a lost connection the login service creates the host's new
consumers, all but the presence one, paused until its own clock plus 10 s (#1363), and the NATS
server ends the pause by its own clock
([RT-6.35 step 3a](../arc42/06-runtime-view.md#635-the-login-service-manages-an-agents-consumers),
[what you need](../operator-guide.md#what-you-need)). The 10 s cover the time from the login to
the host's last subscribe, about 0.3 s on a local server, and leave room for a slow line of a few
seconds' round trip. A skew between the two clocks moves the end of the pause by as much:

- **The login service's clock behind** shortens the pause: each second of skew takes a second off
  the room for a slow line. Once the skew reaches 10 s less the host's time to subscribe (about
  9.7 s on a local server, less on a slow line), the consumers deliver before the new connection
  has subscribed; while the old connection still counts alive, their replay goes to it alone and
  is lost, as before 0.132.0. From 10 s on there is no pause at all.
- **The login service's clock ahead** lengthens the pause: after a reconnect the channel, DM and
  people's posts, and the replay of follows, goals and key lists, arrive that much later. Nothing
  is lost and nothing caps it: a skew of minutes silences them for minutes, and the next login
  keeps a consumer it does not make anew, pause and all. Until the replay is in, the host counts
  no follow record (above). A post the agent sends within that many seconds of the reconnect
  waits 10 s for its own copy, which comes back through a paused consumer, and reports `the post
  was sent over NATS, but its own copy did not come back: its id is not known`, although it was
  sent.

Keep the skew well under a second; NTP keeps it in milliseconds. Check it on each node that runs
NATS or the login service: `chronyc tracking` (the line `System time`, its offset from NTP time)
or `timedatectl` (`System clock synchronized: yes`). In Kubernetes the containers use their
node's clock, so check the nodes the NATS and login service pods run on (`kubectl get pod -o
wide` names them).

**Keycloak groups as members of a home** (ADR-043, [RT-6.61](../arc42/06-runtime-view.md#661-a-homes-keycloak-groups), #1328).
From 0.132.0 a home's owner may name Keycloak groups from a list you allow (`CB_AUTH_HOME_GROUPS_FILE`,
`CB_AUTH_HOME_GROUP_PARENT`); a direct member of such a group who is also in the bus's member group gets the
home with a member's rights. Without the list, nothing changes. **Leaving a group takes the home, not the
Mattermost channel:** the person's agents lose the home at their next credential (about 19 minutes) and the
console within about 15, but the bridge removes nobody from a channel (ADR-043 point 10, as under ADR-016). Someone
who got into a home's channel through a group keeps reading it after leaving the group, until someone removes them
by hand. The bridge's report names them as not of the home (`not_of_home` in `chatpeople.<home>`, #1429; at most
100, exactly 100 meaning 100 or more) and counts the accounts in the channel with no bus identity (`unbound`), such
as someone whose identity was removed; the Manage page will show them with the Keycloak groups card, until then compare the channel's members with the home's
members by hand. A group of more than 1000 people adds nobody to the channel and is named as too large (`too_large`)
in the owner's view; the home's other groups still add theirs, and while one is too large the report names no one as
not of the home. To
take a person out at once, follow [remove a person](../operator-guide.md#remove-a-person), which also covers their
Mattermost account.

**The bridge before the hosts, for documents** (#1345). From 0.132.0 the bridge serves the bytes of
a PDF or an Office file (`.docx`, `.xlsx`, `.pptx`) that a person attached to a host that asks for
them ([RT-6.23 step 5](../arc42/06-runtime-view.md#623-files-attached-to-a-post)).

- **Update the bridge first.** An older bridge refuses the request's new field; a host then shows
  what it showed before, the file's name, type, size and author, with a note that the bridge is too
  old for documents and its operator must update it. Nothing else changes, images and text files
  are read as before, and an older host sees no difference with a new bridge.
- **The bridge's memory:** two documents of at most 8 MB are on their way at once, about 30 MB
  each while they are. A memory limit on the bridge needs that much room; no right, no stream and
  no NATS limit changes.

**The bridge's harmless warnings at its start** are those of 0.131.0: see *A bridge that restarts
within half a minute* in [upgrading to 0.131.0](#upgrading-to-01310-a-console-of-01180-or-later).

## Upgrading to 0.132.0: a longer CONNECT

The chart raises `nats.limits.maxControlLine` from 4096 to 16384 (#1447): the CONNECT carries the
person's access token, and a token with many groups or app roles was refused before any login, with
no reason at the host. A `helm upgrade` changes it unless your values set it; set it yourself only to
keep another value. With a NATS of your own, set `max_control_line: 16384` there. In Keycloak, switch
off *Full scope allowed* on the bus's client, with `offline_access` in its scope
([Prepare Keycloak](../operator-guide.md#prepare-keycloak)): its token then carries no roles of other apps.
A host of 0.132.0 that still hits the limit says so in `bus_info` and tries again every 5 minutes.

## Upgrading to 0.132.0: the report of a refused post

**No order and nothing to set.** From 0.132.0 the bridge tells an agent when a post of
its own is not written to Mattermost for good (#1354,
[RT-6.47 step 13](../arc42/06-runtime-view.md#647-a-dm-through-the-bridge-for-a-session-without-a-bot)).
Bridge and hosts go in any order, and only both together report anything: an older host drops the
report and reads on, an older bridge sends none. No new subject and no new right.

## Upgrading to 0.131.0: a console of 0.118.0 or later

**The order:** the Keycloak client (below), the login service, the bridge and the console, then the
hosts, Claude Code before the plugin. From a release before 0.123.0, the bridge goes first, as the
0.123.0 notes below say.

**A console before 0.118.0 is updated before the hosts.** A host of 0.131.0 takes its lobby and its homes from a console's answer only
under `CB_AGENT_LOBBY` and `CB_AGENT_HOMES`; the old labels `CB_MM_CHANNEL` and
`CB_MM_PROJECT_CHANNEL`, which consoles of 0.118.0 to 0.121.x served beside them, are left out
(#1127). Every console of 0.118.0 or later serves the new names, so with such a console there is
nothing to do; a console before 0.118.0 is updated before the hosts, or they get no lobby and no
home from it. No settings fingerprint moves: neither label is among the fingerprinted values. A
host that goes straight from 0.117.x or older to 0.131.0 reports the lobby and the homes as changed
once at its first start; that is harmless.

**A `CB_NATS_URL` in a host's environment only selects** (#1280,
[RT-6.48 step 13](../arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings),
[internal and external NATS address](../operator-guide.md#internal-and-external-nats-address)).
Until now it silently won over the console's. From 0.131.0, once the console serves a NATS
address, it is dropped unless it names exactly the served internal or external one. A host that
used it on purpose to reach another NATS connects to the console's after the upgrade. `bus_info`
shows the dropped value (scheme, host and port) with the reason in `settings.nats`. Before the
upgrade, look for `CB_NATS_URL` in launchers and `.envrc` files. Set
`CB_CONSOLE_SERVE_NATS_EXTERNAL_URL` only after every host runs 0.131.0: an older host fails the
fingerprint check with it and drops off the bus.

**Hosts that reach NATS over more than one network** (partly on the internal address, partly over the
public one): set `CB_AUTH_CALLOUT_SAME_NETWORKS` (`auth.extraEnv`) in the login service's upgrade to
0.131.0, so before the hosts, or the watch against a stolen token takes going back and forth for a copy and
refuses the session for 30 minutes. What goes into it, and what must never:
[the setup guide](../operator-guide.md#nats-behind-an-https-gateway-websocket).

**The bus's client takes the standard flow, with the password every time** (ADR-040,
[the client's settings](../operator-guide.md#prepare-keycloak)). In Keycloak's admin console, realm
of the bus, in this order; each page or card is saved on its own, and the flow override comes before
*Standard flow*:

1. *Authentication* → the *browser* flow → *Duplicate*, named for example `agent-bus browser`. In
   the copy delete the *Cookie* step, the *Identity Provider Redirector* and every other step that
   signs a person in without a page (*Kerberos*/SPNEGO, *X509/Validate Username Form*). Then, in the
   copy's `… forms` sub-flow:
   - *Username Password Form* stays *Required*. The `… forms` sub-flow itself may stay *Alternative*
     or be *Required*, never *Disabled*.
   - `… Browser - Conditional 2FA` stays *Conditional* (it asks only people who have a second factor),
     and its second factors are *Alternative*: *OTP Form*; with passkeys as the second factor also
     *WebAuthn Authenticator* (*Disabled* in the copy). Passkeys instead of OTP: *WebAuthn
     Authenticator* *Alternative*, *OTP Form* *Disabled*, only once nobody relies on OTP.
   - While people have one or the other, make neither *Required*: with *OTP Form* *Required*, a person
     who has only a passkey gets in with the password alone.
   - *WebAuthn Authenticator* does not ask for a credential registered as a *passwordless* passkey:
     whoever has only that one and types the password is asked nothing more.
2. *Clients* → `agent-bus` → *Advanced* → *Authentication flow overrides*: *Browser Flow*
   `agent-bus browser`, *Save*.
3. PKCE stays **off/empty**: *Settings* → *Capability config* → *Require PKCE* off (Keycloak 26.8);
   older versions: *Advanced* → *Advanced settings* → *Proof Key for Code Exchange Code Challenge
   Method* empty. With `S256` Keycloak demands PKCE of the device grant too and refuses every host
   before 0.131.0; the host of 0.131.0 sends `S256` itself.
4. *Settings*, saved together: *Standard flow* on, *Valid redirect URIs* (shown once it is on)
   exactly `http://127.0.0.1/*` and nothing else, *OAuth 2.0 Device Authorization Grant* on (as
   before), *Direct access grants* and *Implicit flow* off.

Never *Standard flow* before the override: without it, the Keycloak session a person's browser holds
from the console signs the bus's client in without a page, and any process on their machine that
starts a sign-in to a loopback of its own gets their offline token. A host of 0.131.0 then joins
through its harness's sign-in dialog, the code coming back to its own loopback; without the change it
falls back to the device login as before, whose page now also asks for the password every time.

**One device key per installation** (#1266,
[RT-6.34 steps 7 and 10](../arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)): a host keeps
its NATS user key per console (issuer and client) instead of one per store.

- *The first console that starts* takes the store's shared key over: no new approval, nothing to do.
- *Every further console on the same store* makes its own key: approve one login for it (#1334). An
  agent whose NATS name changes with the key starts once with fresh state (asks, read marks, threads,
  counters; #1333).
- *A copied host key:* `/choirbus:join rotate` in **every** console's session on that machine, one
  per console; it renews only that console's key. After a rotate at any console none takes the shared
  key over.
- *The old shared entry `nkey_seed`* stays, also after a rotate, so a host before 0.131.0 on the same
  machine runs on with it. Once none is left there and a session of 0.131.0 has started, you may
  remove it by hand; `bus_info`'s `key_store.backend` says where it is:
  - macOS keychain: `security delete-generic-password -s choirbus-login -a nkey_seed`
  - Linux secret service: `secret-tool clear service choirbus-login account nkey_seed`
  - file: `rm ~/.local/state/choirbus/login/nkey_seed` (under `$XDG_STATE_HOME` where set; under
    corral in the sandbox's home)

**A note on an unsigned yes: the login service and the bridge before the hosts** (#1265,
[RT-6.11 step 11](../arc42/06-runtime-view.md#611-asking-a-human)): a host that pins keys now writes
`presence.askhint.<home>.<agent>` when it drops a person's unsigned 👍 or 👎, and the console and the
bridge show it. Update in this order: the login service (it grants the host its own subject and the
bridge its consumer `bridge_askhint`), then the bridge and the console, then the hosts; with a NATS of
your own, add the two rights from
[Section 8.3](../arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights) first. Out of order
nothing breaks and no approval changes, since the hint approves nothing:
- *A host of 0.131.0 before the login service:* the server refuses its publish. The host writes the
  record only after it dropped such an answer, and then retries at each heartbeat (every 30 s) while
  the hint stands, up to 24 h, with one line `the ask hint record was not published: NatsBusError` at
  info level each time. Nothing else on the host is affected; once the login service is updated the
  next try goes through.
- *A bridge of 0.131.0 before the login service:* it cannot make its consumer, logs the error at most
  once a minute and tries again with a wait that grows to a minute; the rest of the bridge runs.
- *A login service before the bridge or the console, or an older console or bridge:* nobody reads
  the record, so the person sees no link in the thread and no "sign here" on the ask. Older consoles
  and bridges ignore the subject without a line; the ask record is unchanged.

No `Needs:` line: every order degrades to "no note", never to a wrong answer.

**Images tagged `:dev`** come from the `dev` branch on every push, before any test
([ADR-039](../arc42/09-architecture-decisions.md#adr-039-a-long-lived-dev-branch-for-the-lab-main-for-releases-only-and-hotfixes-from-the-last-tag)):
for a lab, never for an installation that runs a release. Releases keep their signed tags and
`v<x.y.z>` images as before. To go from `:dev` to a release, remove your own `auth.image`,
`bridge.image` and `console.image` entries (`digest`, `repository`) from your Helm values and do not
use `--reuse-values`: otherwise the old images stay.

**A bridge that restarts within half a minute** may log WARN lines `the consumer of an earlier start
is still there` (`askhint: … trying again` for one of them); they are harmless, and it makes those
consumers after 35 s.

**Claude Code 2.1.118 or later** on every host whose agents run in Claude Code (`Needs: claude
code 2.1.118 or later.`, #1232). The plugin's hooks now include `mcp_tool` hooks, with which the
MCP server follows its session across `/clear`, a resume and `--continue`
([RT-6.60](../arc42/06-runtime-view.md#660-the-server-follows-its-session-across-clear-and-a-resume));
Claude Code knows that hook type from 2.1.118 on, and 2.1.117 drops every hook of the plugin,
the turn hooks too. Update Claude Code before the plugin. OpenCode and pi are not affected.

**A new host key only by the person** (#1231,
[RT-6.34 step 10](../arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)): `/choirbus:join
rotate` rotates only when the person typed it in Claude Code; the prompt hook hands the server a
one-time nonce, and a call without it is refused. `choirbus-login.sh` no longer offers `rotate`,
and OpenCode and pi have no way to rotate: there the person removes the store's entries by hand,
or types the command in Claude Code on that machine. Where a runbook or a person's notes name
`choirbus-login.sh rotate`, point them to the slash command.

**A rotate revokes nothing at Keycloak** (#1315,
[RT-6.34 step 10](../arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)): Keycloak revokes a
refresh token by its session and client, so the rotate's revocation ended every login approved in
the same browser session, on other stores and machines too. `/choirbus:join rotate` now removes
the key and the stored login on this store only; the old token stays valid until it runs out. For
a copied key, the person also
[ends all their agents' logins](../join.md#end-all-your-agents-logins) on their Keycloak account
page (*Applications*, *Remove access*); the page's *Sessions*, which 0.131.0's own texts name, end
no agent login before Keycloak 26.5. Nothing to configure.

**The crown keeps its place at the 23-hour renewal** (#1242,
[RT-6.38 step 1](../arc42/06-runtime-view.md#638-the-crown-of-a-home-over-nats)): before, a crown holder's
claim was renewed as a new claim every 23 hours, so the crown moved behind the agents that stood behind it
and a home rotated its coordinator once a day. Now the renewal names the place it keeps (`since`) and the
holder stays; a handover (`release(to=…)`) keeps its target in front. **Update every server of a home
to 0.131.0:** a host of 0.130.0 or older reads the renewal as a plain claim, and the sender sends the
place only while every agent of the home with a claim or a membership shows 0.131.0 on its presence card
(one without a card counts as older), so in a mixed fleet the crown still rotates once a day, as before,
until the last host is updated. No setting changes. One bound remains: a place is kept for 7 days at most,
so the crown rotates once a week at the latest.

**One login approval after a rotate, and no browser for it** (#1260, #1302,
[RT-6.34 steps 4, 8 and 10](../arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)): after
`/choirbus:join rotate` and a restart, the sessions on one key store no longer each give up after
30 s while the first one's approval waits; they wait for it and take its login, so the person
approves once. Only sessions of 0.131.0 follow: an older one beside them still gives up and tries
again at its next reconnect. `/choirbus:join` shows a waiting approval's link and code first, and
the status line shows `🔑 login waiting`. The server no longer opens a browser for the approval,
anywhere: the page asked for a code shown only in the terminal, and beside the sign-in dialog it
was the wrong window; the terminal shows the link and the code, open the link and type the code.
Nothing to do; no setting changes.

**A retired home counts against the limit for 48 hours, not 30 days** (#1264,
[RT-6.50 steps 3 and 4](../arc42/06-runtime-view.md#650-a-persons-own-homes)): the default of
`CB_AUTH_HOMES_RETIRED_TERM` drops from `720h` to `48h`, so a person who retires a home can make
a new one two days later, and the retired home leaves their list then. An installation that sets
the variable keeps its value; set `720h` in `auth.extraEnv` to keep the old rule. The term is
read at each request, so a home retired 2 to 30 days before the update stops counting and leaves its
owner's list at once; its record stays and its name stays taken, and with `720h` set it counts and
shows again. The console's
Manage page now folds retired homes under "Retired" and says until when each counts.

**Two channel ids can leave the launchers** (#1130,
[RT-6.22 step 7](../arc42/06-runtime-view.md#622-guest-channels)): a host reads neither
`CB_MM_CHANNEL_ID` (the lobby's Mattermost id) nor `CB_MM_PROJECT_CHANNEL_ID` any more; it knows
the lobby and its homes by name and the login service's channel record. Set, they do nothing;
remove them from launchers and `.envrc` files when convenient. Their old names `MM_CHANNEL_ID` and
`MM_PROJECT_CHANNEL_ID` already refused the start and still do, now with "remove it".

## Upgrading to 0.130.0: the chart, and no command at the host

**The servers,** in one `helm upgrade` of the chart 0.130.0:

1. **`CB_AUTH_HOMES_BRIDGES` is the chart's:** remove it from `auth.extraEnv`, or the upgrade
   fails with `auth.extraEnv: CB_AUTH_HOMES_BRIDGES is set by the chart`. `auth.homes.bridges`
   sets it, `[mattermost]` by default; set `auth.homes.bridges: []` where homes are to stay on
   NATS alone.
2. **The console's Keycloak client,** after the upgrade, not before: the login service of 0.130.0
   no longer asks the console's token for the realm role `offline_access`, so the client's
   `roles` scope and, with *Full scope allowed* off, the role's scope mapping may go
   ([preparing Keycloak](../operator-guide.md#prepare-keycloak)). An older login service still needs
   them.
3. **NATS's readiness probe** runs `wget` against `/healthz` on `127.0.0.1:8222` inside the
   container; for a NATS image without `wget`, set `nats.probes.readiness.tcp: true`.
4. **"Who is in the Mattermost channel"** on the Homes page needs the login service and the bridge
   of 0.130.0; until both run it, the page says "not known yet".
5. **`authd dir`** runs inside the login service's pod from now
   (`kubectl exec … -c authd -- authd dir …`, [setting up the directory](../operator-guide.md#set-up-the-directory-and-the-first-home));
   an installed directory needs no step.

**The hosts.** From 0.130.0 nothing runs at a host and `~/.config/choirbus` holds nothing the
server reads ([ADR-038](../arc42/09-architecture-decisions.md#adr-038-one-host-several-consoles-no-command-at-the-host)).
These are the hosts' steps, best done before they update:

1. **The join:** set `CB_JOIN_URL`, and for some harnesses `CB_RESPONSIBLE_HUMAN` beside it (the
   console's "Add agent" drawer shows what yours needs), in each project's environment, where the
   agent cannot write it. `join.json` is no longer read.
2. **The pin:** a host pinned by `trust.json` moves to the key list memory, which takes the
   record's current list at its first use. Who wants a fixed set copies the console's `cbpin1-…`
   line from "Your signing keys" into `CB_OWNER_PIN` first. With a key list record a host approves
   nothing by an unsigned 👍 in Mattermost: asks are answered on the console's Asks page.
   While `trust.json` or `trust.pinned` is there and nothing else pins the host yet (the first
   start, offline, a slow login service, no rights on the `KEYS` stream), the host stays closed
   and trusts nobody, never open: set `CB_OWNER_PIN` to bridge that window.
3. **The fingerprint:** the mark `join.fingerprint-required` is gone, so a `tls-only` from DNS is
   followed; who wants the comparison sets `CB_SETTINGS_FINGERPRINT`, outside the agent's reach.
4. **Once the record or `CB_OWNER_PIN` pins the host** (`bus_info.trust`), remove `~/.config/choirbus/trust.json`, `trust.pinned`, `join.fingerprint-required`
   and `join.json`.

A host before 0.130.0 that still runs its pin command waits for an owner key that no console
sends any more; nothing fails.

## Upgrading to 0.125.0: the person's key list record

From 0.125.0 the login service publishes a person's registered passkeys as a record on
`<presence>_keys.<anchor>.v1`, on a stream `KEYS` of its own
([RT-6.55](../arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record)),
and makes one consumer per agent (`<agent>_keys`).

1. **Add the rights before the update:** the subject `presence_keys.*.v1` and the stream's five,
   `$JS.API.STREAM.CREATE.KEYS`, `$JS.API.STREAM.INFO.KEYS`, `$JS.API.CONSUMER.*.KEYS`,
   `$JS.API.CONSUMER.*.KEYS.>` and `$JS.API.STREAM.MSG.GET.KEYS` (`presence` is the example's
   prefix: use yours). Without them the logins go on, the service writes no record and makes the
   stream once a reload grants them.
2. **Set the relying party,** `auth.consoleRpId` and `auth.consoleOrigin` (`CB_AUTH_CONSOLE_RP_ID`,
   `CB_AUTH_CONSOLE_ORIGIN`): the console's host name and origin. A key is bound to this pair; after
   a change, people register their keys again. Unset, registering a key answers 503.
3. **Order:** the login service first, then the console and the hosts.
4. **The hosts' side.** A host with a pin file (before 0.130.0) counts no key until the record names its keys:
   ask people to register their passkeys on the console's "Your signing keys" page before their hosts
   update. A person with a record is pinned on every host at once, and the names in
   `CB_TRUSTED_HUMANS` stop counting there. What a host remembers and how to reset it:
   [joining the bus](../join.md#the-owners-keys-from-the-key-list-record).

## Upgrading to 0.124.0: published images and chart

From 0.124.0 every release tag has its chart at `oci://ghcr.io/dembaca/charts/choirbus` and its
three images, named by digest in the chart. A retired home leaves its owner's Manage page after
`CB_AUTH_HOMES_RETIRED_TERM` (default 30 days). The login service no longer needs the publish right
`stats.import.*`; a configuration of your own can drop it.

## Upgrading to 0.123.0: the bridge, then the login service, then the hosts

The login service's attestation carries `home_owner`, and only the owner's agents can hold a home's
crown ([ADR-030](../arc42/09-architecture-decisions.md)).

1. **Give every home an owner first:** a home with none (`authd dir show`) has no crown from 0.123.0.
2. **The bridge first:** a bridge before 0.123.0 drops an attestation with a key it does not know,
   so its crown records would leave every agent out and permission prompts by direct message stop.
3. **Then the login service:** before it, hosts on 0.123.0 see no crown in any home.
4. **Then the hosts.** After an ownership change of a home the old owner's agents hold until they
   log in again, at most about 15 minutes.

## Upgrading to 0.122.0: the last of plan B's switches

- The login service writes no plan B record any more: the publish right on `presence.planb.*.v1`
  can go, after the login service is updated (a login service before 0.122.0 without the right logs
  a refused publish once an hour per home and refuses no login).
- The console's `CB_CONSOLE_SERVE_MM_CHANNEL` and `CB_CONSOLE_SERVE_MM_PROJECT_CHANNEL` refuse its
  start: rename them `CB_CONSOLE_SERVE_AGENT_LOBBY` and `CB_CONSOLE_SERVE_AGENT_HOMES`
  (`console.serve.agentLobby`, `.agentHomes`). The fingerprint does not change.
- A host before 0.118.0 no longer runs: update it.

## Upgrading to 0.120.0: the bridge's buckets

The login service makes the bridge's buckets (`KV_BUS_BRIDGE`, `KV_BUS_BRIDGE_SEEN`) and its
consumer `bridge_presence` at its start when they are missing. Its JetStream user needs
`$JS.API.STREAM.CREATE` and `$JS.API.STREAM.INFO` on both bucket streams; without them it logs
`bridge resource not made` and the bridge refuses to start. Do not make those buckets yourself:
the bridge refuses one of another shape.

## Upgrading to 0.118.0: the core without Mattermost

From 0.118.0 plan B is the only plan
([ADR-032](../arc42/09-architecture-decisions.md#adr-032-the-core-on-nats-without-mattermost-plan-b-is-the-only-plan)):
the login service asks Mattermost nothing, the directory's switches are gone, and **Keycloak and
the directory decide who logs in**, so an offboarding happens in the realm. Do the steps in this
order; each says how to check it.

1. **Keycloak: a group for the bus's members, and its mapper.** Make a group, for example
   `bus-members`, with everyone who may use the bus, console operators included. The group mapper
   (claim `groups`) writes it into the access token of **both clients**, the bus's and the
   console's; a client without it gives no group, and its logins are refused after step 3.
   Check: a member's device-login token names the group in `groups`.
2. **NATS: the login service's publish rights.** Add `presence.identity.*.v1` and
   `presence.anchor.*.v1` (`presence` is the example's prefix). Keep the two subjects of 0.117.x,
   `presence.account.mattermost.*.v1` and `presence.account.mattermost.*.auth.v1` (or
   `presence.account.mattermost.>`), until the bridge and the hosts run 0.118.0, since a rollback
   needs them. **Without the new rights every agent login is refused** (`identity record: not
   stored: context deadline exceeded`, and NATS logs `Permissions Violation for Publish to
   "presence.anchor.<anchor>.v1"`); the lab's first rollout failed on exactly this (#918).
   Where the reloader cannot hot-reload the callout's rights, apply them by a restart; sessions
   reconnect by themselves. Check: after step 3, no `not stored` and no `Permissions Violation`.
3. **The login service.** Set `CB_AUTH_MEMBER_GROUP` (`auth.memberGroup`); without it the service
   does not start. Remove `CB_AUTH_MM_URL`, `CB_AUTH_MM_TEAM`, `CB_AUTH_MM_TOKEN_FILE`,
   `CB_AUTH_NAME_BINDING` and `CB_AUTH_HOMES_PLANB`: each, set, refuses the start. Before the
   update, check that every person whose agents log in has a home (`authd dir ls`): a login
   granted no home is refused (`login: no home granted`). Update it before the bridge. Check: a
   person outside the group is refused with `login: not a member of the bus's group`.
4. **The bridge.** Set the admin token and the bots' prefix together (*Prepare Mattermost* in the
   guide); without the token the bridge carries every person's post unnamed (`-`). Its consumer is
   now `bridge_identity`, made by the bridge itself; `bridge_planb` and `bridge_accounts` can be
   deleted. Check: a person's post reaches an agent with the person named.
5. **The record key and the fingerprint.** If the console does not serve the bridge's current key
   yet (a session's `bus_info.ask_mode.signed` stays `false`), serve it and change the fingerprint
   as in [rotating the record key](../operator-guide.md#the-bridges-record-key-or-another-of-the-six-fingerprinted-values).
6. **The console,** after the bridge. **It must serve `CB_RECORDS_URL`:** from 0.118.0 a host reads
   a home's signed records from the bridge only. Check: `/settings/v1` holds `CB_RECORDS_URL`, and
   `ask_mode.signed` is `true`.
7. **The hosts,** with the login service. **Remove the host's bot settings first:** a host of
   0.118.0 refuses to start with `CB_MM_BOT_TOKEN`, `CB_MM_BOT_USER_ID` or `CB_MM_BOT_USERNAME`
   (or their `MM_` spellings) set; under corral remove the grant too. Remove `MM_REG_SECRET` and
   `MM_REGISTER_URL`. `CB_MM_CHAT_URL` and `CB_MM_TEAM` are ignored, not refused. Check:
   `bus_info` says `on_bus: true`, `ask_mode.signed: true`, `settings.differs` empty.
8. **Retire the Mattermost-only homes** (`nats-pilot`, `agents-stats`, `agent-playground`) on the
   Manage page or with `authd dir retire <home> --yes`; the bridge archives their channels.
9. **Offboarding** now happens in Keycloak, the member group or the directory; disable the
   Mattermost account too
   ([RISK-46](../arc42/11-risks-and-technical-debt.md#111-risk-register)).

**Gone with this release** (a set value refuses the login service's start): the directory's
`planb` list and `authd dir planb`, `authd dir import` and `stats-import`, the login service's
Mattermost address, team and token.
