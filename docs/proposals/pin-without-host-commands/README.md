# The owner's key without host commands

A proposed amendment to
[ADR-024](../../arc42/09-architecture-decisions.md#adr-024-trusted-people-by-invitation-pinned-at-the-agents-host),
written 2026-12-15. **Status: amended into ADR-024 on 2026-12-15 and built for 0.125.0
([RT-6.55](../../arc42/06-runtime-view.md#655-a-persons-passkeys-as-the-login-service-states-them-the-key-list-record)).**
This file stays as the design's record and its threats table (the code's docstring in
`mcp/src/choirbus/ownerkeys.py` and
[RISK-48](../../arc42/11-risks-and-technical-debt.md#111-risk-register) point here). Where the text
below says "proposed", it is the wording of the day; the behaviour is in RT-6.55 and ADR-024. The
owner's decisions below were taken, the first draft's open questions included.

## The goal

A host's agents check what their owner signed with a passkey against the owner's public key: today
the follow record, which decides whose crown they follow in another person's home
([RT-6.54](../../arc42/06-runtime-view.md#654-following-another-persons-crown-the-signed-follow-record)),
later signed approvals
([ADR-022](../../arc42/09-architecture-decisions.md#adr-022-approvals-and-invitations-signed-by-a-key-the-person-holds))
and the mandate
([ADR-025](../../arc42/09-architecture-decisions.md#adr-025-the-mandate-the-standing-rule-and-the-ask-mode-set-by-a-persons-key-the-log-and-four-eyes)).

Today a host knows that key only after `choirbus-trust init` at its terminal (ADR-024 point 3,
[RT-6.52](../../arc42/06-runtime-view.md#652-a-persons-own-key-at-their-agents-hosts-the-signed-objects)
step 9): a code of 16 characters, a passkey gesture on the console's page, a checksum keyed by the
code (an HMAC over the key), and `yes` at the terminal. The command must be installed, run outside
the sandbox, be repeated on every host and renewed each quarter. Hosts that live for minutes cannot do
it at all ([#1056](https://github.com/dembaca/choirbus/issues/1056)).

The goal: the owner's key reaches every host without a command there, and a taken-over console
server still cannot quietly add a key of its own.

## The owner's decisions

The owner (dembaca, the repository's owner) decided on the bus on 2026-12-15, in thread
n1:ai-agent-bus-dev:22600. In summary, not his words except where quoted:

1. **Keycloak counts as trusted.** In his words: "if it were taken over, the local machine is not the
   only problem".
2. **No local commands at the host for persons:** no `choirbus-trust init`, no package, nothing on
   the `PATH`. Anything else is unusable.
3. **The pin becomes optional.**
   - **A fixed pin, for security-minded persons.** The console creates and shows it: the person's
     public keys as a short text to copy, nothing secret. The person stores it as an environment
     variable or a file, like any setting. The MCP server checks against it alone; the server side
     has no say. Copied once while the console is honest, a later compromise of the console server
     cannot change it.
   - **Without a fixed pin**, the MCP server remembers the owner's keys from the server's list at
     first use (the source being the console and the login service, which Keycloak backs) and warns
     when the list changes. The agent can edit that memory, but it protects against tampering on the
     console server's side.
4. **The coordinator's refinements**, to which the owner did not object:
   - **(a)** A key counts only when both the server's current list and the local memory hold it, so
     an agent that edits the memory can only remove keys, never add its own and approve itself.
   - **(b)** A new or changed key from the server is reported. For following it counts at once,
     with a warning.
5. **The four questions of the first draft, decided by the owner on 2026-12-15:**
   - **A new key counts for approvals only with a `key-added` signed by an old key**, as "Add
     another key" does today. No waiting time lets an unsigned key in. When every key is lost, the
     proposed way back is a fixed pin with the new key. Deleting the host's memory file makes a new
     first use, which trusts the server side exactly when it may be the cause of the loss: the
     person does it only after checking that "Your keys" lists their own devices and nothing else.
   - **The fixed pin is set by `CB_OWNER_PIN` or `CB_OWNER_PIN_FILE`**: a `cbpin1-…` line the console
     creates and shows. No command at the host makes or checks it.
   - **`choirbus-trust` goes.** An existing `trust.json` counts as a fixed pin for a few releases.
   - **The server cannot widen a fixed pin; a removal on the server takes a key out of it.** A
     fixed pin counts only for the keys that the current record also lists. The owner decided this
     in ask n1:ai-agent-bus-dev:22713 ("Schnittmenge immer"), which amends his earlier answer in ask
     n1:ai-agent-bus-dev:22669 that a fixed pin ignores removals on the server. An agent that can
     write the pin's variable could otherwise approve for itself; with the intersection a forgery
     needs the agent and the server side together. The accepted price: a taken-over server side can
     take keys away and so block approvals, never add one.

## The trust model

- **Keycloak** says who a person is, by the owner's decision.
- **The login service** states what Keycloak and the directory say. It already decides who owns an
  agent (the attestation record,
  [RT-6.41](../../arc42/06-runtime-view.md#641-the-login-service-vouches-for-an-agents-owner-and-trust-list));
  here it also states which keys a person registered.
- **The console server** is trusted when a person registers a key, since it serves the page that
  makes the passkey and could pass on a key of its own (ADR-024 point 9 names this). Without a fixed
  pin it is also trusted at each host's first use; after that the local memory stands against it.
- **The fixed pin adds:** once copied, nothing on the server side can add or change a key: not the
  console, the login service, NATS's operator or Keycloak. The server side can only take a pinned
  key out of the count, by removing it from the record; a lost key is removed that way on every host
  at once.
- **Unchanged:** an agent outside a sandbox runs as the person and can change any setting, and an
  agent that rewrote its own MCP server can mark anything trusted (RISK-37). The sandbox is the
  boundary, as ADR-024 point 2 says.

## The design

### Where the server's key list comes from

What exists today does not fit. The served settings (`/settings/v1`,
[RT-6.48](../../arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings)) are public and
the same for everyone. The trust carrier (RT-6.52 step 10a) brings what the console published, so the
console server would be the only source. And no server keeps a person's passkeys: the console's page
holds them in the browser's local storage.

**Proposed: a key list record, written by the login service** beside the anchor record it already
publishes per person (`<presence>.anchor.<anchor token>.v1`,
[RT-6.42](../../arc42/06-runtime-view.md#642-peoples-posts-onto-nats) step 3):

- On `<presence>.keys.<anchor token>.v1`: `{"v":1, "anchor", "rp_id", "origin", "keys":[…],
  "removed":[…], "iat", "exp"}`. `keys` holds zero to eight keys, each its credential id, public key,
  algorithm, device label, the time it was added, and, for a key after the first, the `key-added`
  object an older key signed for it (RT-6.52 step 10), when there is one. `removed` holds the
  credential ids the person removed, each with the time of its removal, at most 1024, the oldest
  first to go.
- **A record with no keys** says that the person removed every key. Nothing counts from it, at a
  host with a memory as at a first use. It is not an absent record: a memory stays a memory (below).
- Only the login service publishes there; the auth callout grants the subject to nobody else, as for
  the attestation record (RT-6.41 step 4). It writes the record when a key changes, at each console
  login, at each credential issue for the person's agents, and at the latest once a day. `exp` is a
  week after `iat` and bounds a withheld update; a host warns when the newest record it holds is
  older than two days.
- **Only the newest record counts:** the newest by `iat`, and for the same `iat` by the stream's
  sequence, as the host keeps only the newest attestation record (RT-6.41 steps 5 and 6). An older
  record that arrives later, a replay included, changes nothing. The memory keeps the newest `iat`
  it took, so a restart does not go back to an older record either.
- **No record from the future:** a record whose `iat` is more than five minutes ahead of the host's
  clock, or whose `exp` is more than seven days after its `iat`, is refused, and the memory never
  stores a newest `iat` later than the host's own time. So one record with a far `iat` cannot freeze
  every later one out.
- A record of its own, not a field of the anchor record, because older hosts read that one strictly.
- **Readable by every agent of the bus**, as the anchor and attestation records are. It holds public
  keys, credential ids and device labels: a public key is no secret, and a signature needs the
  device and its user verification. A label is the person's own text; the page says that every agent
  sees it, and suggests a label such as "laptop" over a name or a place.

**How the host authenticates it:** as it does the attestation record. NATS over TLS with the pinned
certificate authority (`CB_NATS_CA_FILE`), a subject no agent may publish on, and only the record
whose anchor, in subject and body, is the owner that this session's attestation record names. **Not
signed by the login service:** a signature would keep out a NATS operator who is not the login
service's, but on a host without a fixed pin that operator can already forge the attestation record,
which decides who the owner is. The `key-added` objects inside are signed by the person's own keys,
and approvals rest on those.

**How keys get into it:** the console's Manage page gets "Your keys" in place of "Your key at a
host". The page makes a passkey and sends its public key, with the new key's assertion over the
request, through the console server to the login service (a new route, `PUT /v1/me/keys`). The login
service takes it only with a token of the console's own client (its `azp`, as the person's routes
check today) from a login of at most 10 minutes, so a host's login, which an agent's server holds,
cannot register a key. A second key carries a `key-added` signed by a key the browser already holds.
The login service checks before it writes: the new key's assertion over the request, and for a
second key the `key-added` with the shared checks (RT-6.52 steps 1 to 5) against a key of the current
record. So a record never carries a `key-added` that does not verify; a host checks it all the same.
A removal needs a fresh login alone: it only takes away, so "Remove a lost key" works also when every
key is lost. The removed credential id goes into `removed`, and the login service never takes that
id in again.

**The passkeys a browser holds today** (in the page's local storage, made for "Your key at a host")
reach the login service at the person's first visit after the upgrade: the page offers to send them,
the first with its own assertion, each further one with a `key-added` the first signs, one passkey
gesture each. A passkey the person does not send is not in the record and counts nowhere.

### The local memory, without a fixed pin

- **Where:** the login's file store, beside the served settings' cache (RT-6.48 step 12; under
  corral in the sandbox's private home): `owner-keys.json`, 0600 in a 0700 directory, written whole
  and moved into place; a link or another user's file is not read.
- **Format:** `{"form":1, "owners":{"<anchor>":{"rp_id", "origin", "first_seen", "first_keys":[…],
  "keys":[{"credential_id", "alg", "public_key", "label", "seen", "approvals_since"}],
  "removed":[{"credential_id", "at"}], "newest_iat"}}}`. `rp_id` and `origin` are fixed at
  first use: a record that names another relying party id or origin counts nothing, with the
  reason. One entry per anchor, at most eight anchors. An entry is never replaced
  and never emptied by the server: a host whose owner changes gets a second entry beside the first.
  A ninth anchor finds no room: nothing counts for it, and `bus_info` says to delete the file.
- **First use, only for a missing file or a missing entry:** the server takes the newest record's
  keys as they are, writes their credential ids into `first_keys`, and says so. A file that is there
  but refused (a link, another user's, does not decode) is no first use: nothing counts, with the
  reason. An entry whose keys all went (a record with no keys, or the agent's edit) stays an entry:
  nothing counts until a key comes in by the rules below, or the person sets a fixed pin or deletes
  the file.
- **The intersection rule:** a key counts only while both the current record and the memory hold
  it. Dropped by the server, it stops counting and leaves the memory; dropped by the agent, it stops
  counting; added by the agent, it counts nothing. No record read yet, or one past `exp`: nothing
  counts, as with the attestation record (RT-6.41 step 6).
- **Removed keys stay removed.** Each credential id the record's `removed` names, or that the record
  drops, goes into the entry's `removed` with the removal's time. The notes are not dropped by age;
  at most 1024 are kept, and only a 1025th pushes out the oldest. A `key-added` with an `iat` no
  later than that time never counts, and a removed id never counts for approvals again, as RT-6.52
  step 10 does today. A replayed older record or a replayed `key-added` cannot bring it back.
- **A removal also cleans the memory:** the removed id leaves `first_keys` and loses its
  `approvals_since`. So a first key never comes back for approvals through a removal note that was
  pushed out.
- **A key new on the server** enters the memory and is reported. For following it counts at once.
  **A removed id the server lists again** enters the memory again for following, like any new key,
  and is reported as one that was removed; it never counts for approvals again.
- **Approvals, judged once per key.** A key counts for approvals when it is one of `first_keys`, or
  when it has an `approvals_since`. The host writes that time when it first sees a `key-added` for
  the key that verifies (with the checks that stay, below) and whose signer, at that moment, counted
  for approvals and was not removed. The key keeps approvals afterwards, also when its signer is
  removed later: removing a lost device takes away that device's key, not the keys it signed in.
  `first_keys` is written once, at first use, and never added to. Both are in the memory, which the
  agent can write; that is no weaker than `first_keys` alone, since a key counts only while the
  record holds it (the threats table says so).
- **The report:** the start's line; `bus_info.trust.keys` (source `memory` or `pin`, the keys that
  count, those new, dropped or waiting for approvals, by label and the start of the credential id);
  and an ask to the owner, posted as the host's login approval ask is
  ([RT-6.34](../../arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)). It names the key and
  what to do if it was not the person: remove it on the console's page and set a fixed pin. Its
  answer changes nothing at the host; it carries the notice to wherever the person reads the bus.
  **At most one such ask is open per host:** a further change while it is open is a reply in its
  thread, and after ten replies the host stops replying until the ask is answered; `bus_info` still
  shows every change.

### The fixed pin

- **Not the console's release pin.** This pin is the owner's keys. It has nothing to do with the
  console's pin of a release version (`CB_CONSOLE_PIN_TAG`, the `pin` field of the served settings,
  RT-6.48).
- **What the console shows:** one line, `cbpin1-` and the base64url of the canonical bytes (ADR-022
  point 3) of `{"v":1, "anchor", "rp_id", "origin", "keys":[{"alg", "pk"}]}`. `origin` is there
  because an assertion's origin must be the pinned one (RT-6.52 step 3). Each key is in its shortest
  form: 33 bytes for ES256, 32 for EdDSA, and for RS256, which stays allowed (some platform
  authenticators make only RS256), the modulus of 2048 to 4096 bits with the exponent 65537 alone.
  Two ES256 keys with a usual anchor and console address make about 370 characters. The largest line:
  eight RS256 keys of 4096 bits (683 characters each in base64url), an anchor of 64 characters and a
  relying party id of 253, makes 6,291 bytes before the base64url and 8,395 characters with
  `cbpin1-`. No credential
  id: the host tries the at most eight keys. "Your keys" shows it with a copy button, anew after each
  change.
- **Where it goes:** `CB_OWNER_PIN`, or a path in `CB_OWNER_PIN_FILE` (both set refuses the start).
  The names follow [the environment names' rules](../../env-names.md).
- **Never served, never joined:** the two names are not among the served settings' known names, so a
  served answer that names one is refused (RT-6.48 step 9), and a join file that names one is refused
  too. RT-6.48 step 14 gets them beside `CB_MM_BOT_TOKEN` as names that are never served. A pin that a
  console could serve would be the console's word again.
- **It protects only out of the agent's reach.** An agent that can write `CB_OWNER_PIN` can put its
  own software ES256 key there and sign its own approvals, and the pin outranks everything else.
  Under corral the harness's settings (the `env` of `.claude/settings.json`, the MCP server
  definitions) and the project's `.corral.yml` lie where the agent can write. The fixed pin protects
  where it sits outside that reach: a file the sandbox mounts read-only, an environment the host sets
  outside the sandbox (a pod's or a cloud environment's start configuration, corral's configuration
  on the host's side).
- **Always the intersection with the record (decided).** A fixed pin counts only for its keys that
  the current record also lists. A pin written by the agent can so only take keys away; its own
  software key counts only if the server side lists it too. No record read yet, or one past `exp`:
  nothing counts, as without a pin.
- **What the server does:** a line that does not parse refuses the start, as a malformed
  `CB_SETTINGS_FINGERPRINT` does. An anchor that is not this session's owner leaves no key counting,
  with the reason in `bus_info`. Otherwise its keys that the record lists count for following and
  approvals, and nothing else does. For approvals they need no `key-added` chain: the pin is the
  owner's own word, and the record only confirms it. The record's other keys are shown, and count
  nothing.
- **No term of its own:** only the person changes the pin. A withheld removal is bounded by the
  record's `exp`, as without a pin. A key the server removes stops counting at this host, by the
  owner's decision, and the person is told to take it out of the pin too.
- **A place the agent could write:** the file must be this user's regular file, not a link, not
  writable by group or others, at most 16 KiB, as `trust.json` is checked (RT-6.52 step 7); under a
  sandbox the server also refuses a file, or a folder around it, that its own process can write. A
  refused file leaves no key counting, never back to the memory. The variable cannot be checked: it
  may come from corral's configuration on the host's side, or from settings the agent wrote; outside
  a sandbox the agent can edit the harness's settings, as it can edit `trust.json` there today, and
  `bus_info` warns.

### What counts, in short

| | Without a fixed pin | With a fixed pin |
|---|---|---|
| Keys for following | in the record and in the memory | in the pin and in the record |
| Keys for approvals | as above, first seen at first use or signed in by a key that counted then | in the pin and in the record, no `key-added` needed |
| A key added on the server | counts for following, reported; for approvals only with a signed `key-added` | reported, counts nothing |
| A key removed on the server | stops counting with the next record, and for approvals never again | reported, counts no longer |

### Existing pins and `choirbus-trust`

- **`trust.json`** is read as a fixed pin (its owner's live keys that the record lists, until the pin's term ends) for a
  transition of a few releases, with a notice at each start that the console's pin line replaces it.
  Which wins: `CB_OWNER_PIN` or `CB_OWNER_PIN_FILE` over `trust.json`, and `trust.json` over the
  memory, which is not used while it counts. As today, either `trust.json` or the mark
  `trust.pinned` beside it makes the host pinned (RT-6.52 step 7).
- **A lapsed `trust.json`:** the term of 90 days can no longer be renewed, as `renew` goes with the
  command. A lapsed one leaves no key counting, never back to the memory, and the start's line and
  `bus_info.trust.problem` say to copy the console's pin line into `CB_OWNER_PIN` and then remove
  `trust.json`.
- **Removing it** means deleting both `trust.json` and the mark `trust.pinned`; with either left,
  the host stays pinned to what is left, and a mark alone pins nobody.
- **`choirbus-trust`** goes, with `init`'s offer after `choirbus join`. So do the `owner-key` object
  with its code-keyed checksum, `confirm_key` and its wait for the terminal's yes, the removal notes
  of `choirbus-trust remove`, and the host's inbox for key objects (RT-6.52 step 10b). `key-added`
  keeps its form and travels in the key list record; a removal is a change of that record.
- **The host checks that stay:** the objects' canonical bytes and schema (RT-6.52 steps 1 and 2),
  the assertion against a known key, origin and relying party id (step 3), the signed times (step 5)
  and the shared vectors (step 6), and from step 10 the rule that a `key-added` is signed by a key
  that already counts and by the new key itself, and that a removed key never returns.
- **Hosts of 0.123.0:** the console stops offering the `owner-key` and `key-added` objects on the
  carrier. A 0.123.0 host with `trust.json` keeps its pin until the pin's term ends; a new key or a
  removal reaches it only by `choirbus-trust` at that host. A 0.123.0 host without a pin runs on
  names as before. Both get the change when they upgrade.
- **The trust carrier stays** for the follow record (RT-6.54 step 2).

### Short-lived hosts

A host built anew for each session has no memory: without a fixed pin each start is a first use and
trusts the server's list as it is. By the owner's first decision that is acceptable for following;
for approvals such a host is only as safe as the server side.

A fixed pin covers it: one more variable in the pod's or cloud environment's start configuration,
whose writer already runs the host. That simplifies
[the proposal for the follow on short-lived hosts (#1078)](https://github.com/dembaca/choirbus/pull/1078):
no `choirbus-trust export`, since the console shows the line; no fingerprint in the join's answer; no
separate kind of provided pin. Its rules carry over: the anchor must be the login's own, and a file
the agent could write is refused.

### Any harness

No dialog, terminal or harness feature is needed. Every harness hands an MCP server environment
variables and files (Claude Code, OpenCode, pi, Cursor). The reports go through `bus_info`, the
start's line and an ask on the bus, read in the chat or on the console's Asks page.

## Threats

| Who or what | Without a fixed pin | With a fixed pin |
|---|---|---|
| **An agent in a sandbox** | Can remove keys from the memory, never add one that counts. Deleting the memory makes the next start a first use, and writing a credential id into `first_keys` or an `approvals_since` makes that key count for approvals: both harm only together with a taken-over server side, since a key counts only while the record holds it. Cannot register a key: only the console's client can. | Cannot change a variable set outside the sandbox; a pin file it could write counts nothing. A variable it can write (the harness's settings, `.corral.yml`) can pin its own key, which counts only while the record lists it: harmful only together with a taken-over server side. |
| **An agent without a sandbox**, or one that rewrote its server (RISK-37) | Nothing holds, as today (ADR-024 point 2); `bus_info` warns. | The same. |
| **The console server taken over** | At a host's first use, its own key counts. Later, a key it adds counts for following, reported on every host; for approvals only with a `key-added` signed by an older key, which it gets only by making the person sign on its page while showing something else (ADR-024 point 9). Removing keys stops approvals and follows. | Can block, never forge: cannot add a key, can take pinned keys out of the count. A wrong line shown at the moment of copying is the remaining risk. |
| **Keycloak taken over** | Logs in as the person and registers keys through the console: as above. Trusted by the owner's decision. | Cannot add a key, can block by removing one; still decides who the host's owner is. |
| **NATS's or the login service's operator** | Can write a key list record: as the console's row. Can withhold a removal until the held record's `exp`. Cannot bring back a removed key, neither by an older record nor by an old `key-added`. Can drop follow records, as today. | Can block, never forge: cannot add a key, can take pinned keys out of the count by a record without them or by withholding the record past `exp`. Can drop or suspend a follow, as today (RT-6.54 step 3). |
| **A lost key** | Removed on the console's page with a fresh login. A passkey needs the device's user verification, so a lost device is not a usable key by itself. | Removed on the console's page, it stops counting on every host; the person updates the pin line at leisure. |
| **How fast a removal arrives** | At once on a connected host, at the next connection otherwise; withheld at most until `exp`. | As without a pin: the record takes the key out of the count. |

Against the pin from the terminal: the fixed pin is as strong against an added key once copied,
and needs the console honest when copied, as `init` needs it honest at the gesture; unlike it, the
server side can take a pinned key out of the count. Without a fixed pin a host trusts the server
side at first use. Both gain a removal that reaches every host at once.

## When built

**The docs.** ADR-024 gets the amendment (point 3, point 2's command, the owner's 90-day term) and
ADR-020's table the console's and login service's rows for hosts without a fixed pin. RT-6.52 is
rewritten around the record, the memory and the pin; RT-6.54 step 3 reads "the keys that count";
RT-6.48 step 14 names the two variables as never served. Registering keys and reading them at a host
get a new scenario, the next free number in section 6 (6.55 today; its id is written only once the scenario exists), referenced from the code, `SKILL.md`
and its tests. The operator guide, the corral adapter and the website's security answers and quick
start follow. `CB_OWNER_PIN` and `CB_OWNER_PIN_FILE` get their rows in the environment names page
(`docs/env-names.md`) and in `mcp/src/choirbus/config.py` in the pull request that makes the server
read them, not before, since the docs check demands that the code reads a name the page lists.

**The login service.**

- A new right: its JetStream user publishes `<presence>.keys.*.v1`, added to the minimal rights in
  `services/auth/README.md` and to `TestTheDocumentedMinimalRightsSuffice`. The auth callout grants
  the subject to no agent and no console login; a test publishes there with each and is refused.
- `PUT /v1/me/keys` and the removal route, with the checks above (the console's client, a login of
  at most 10 minutes, the new key's assertion, a `key-added` that verifies, a removed id refused).
- The record is written on every change, at each console login and each credential issue, and once
  a day.

**The host.**

- **Reading the record:** the record lies in the `PRESENCE` stream, which keeps the last message per
  subject. The agent's presence consumer, which the login service makes (RT-6.35), gets the filter
  `<presence>.keys.*.v1` beside the attestation records, and the server keeps the newest record for
  its owner's anchor by the rule above.
- The memory, the fixed pin, the lapsed `trust.json` and the reports as described.

**Upgrade order.** The login service first, then the console, then the hosts: a host reads a record
only the new login service writes, and a console page that sends keys needs its route. The release's
CHANGELOG entry gets the line `Needs: the login service at x.y.z before the console and the hosts.`,
with the release's own version for `x.y.z`, in the form CLAUDE.md's `Needs:` rule allows.

**Tests** (in `mcp/tests/`, beside the present `test_pinning.py` and `test_trust.py`, and the
login service's `_test.go` files):

- An empty memory entry and a record with no keys leave nothing counting; only a missing file or a
  missing entry is a first use; a second anchor gets its own entry and the first stays.
- A removed key stays removed: an older record and a replayed `key-added` with an `iat` no later
  than the removal leave it out, for approvals for good.
- An older record, by `iat` or by sequence, after a newer one changes nothing, also across a restart.
- A record with an `iat` more than five minutes ahead, or an `exp` more than seven days after its
  `iat`, is refused, and no newest `iat` later than the host's time is stored.
- A key signed in keeps approvals when its signer is removed later; a removed first key leaves
  `first_keys` and stays out after its removal note is pushed out.
- A record with another relying party id or origin than the memory's counts nothing.
- A fixed pin's key that the record does not list counts nothing; a key removed on the server stops
  counting also with a fixed pin; the pin's keys that the record lists count for approvals without
  a `key-added`.
- `CB_OWNER_PIN` and `CB_OWNER_PIN_FILE` in a served answer and in a join file are refused
  (`test_served.py`, `test_hostsettings.py`).
- Approvals derived from the chain: a server-added key without a `key-added` counts for following
  only; a `key-added` from a key outside the chain counts nothing.
- Tests per right, as ADR-020 asks: with an agent's, the console's, NATS's or the login service's
  rights, try to make a key count for approvals on a host with a memory and on one with a fixed pin,
  and fail.
