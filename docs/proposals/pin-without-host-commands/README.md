# The owner's key without host commands

A proposed amendment to
[ADR-024](../../arc42/09-architecture-decisions.md#adr-024-trusted-people-by-invitation-pinned-at-the-agents-host),
written 2026-12-15. **Nothing here is built, and the ADR itself is not changed yet.** The owner's
decisions below are taken; the design is proposed, and the questions at the end are his.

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
   - **(b)** A new or changed key from the server is reported. Whether it counts at once is open:
     for following yes, with a warning; for approvals, proposed only after a confirmation signed in
     the console with an older key (as "Add another key" does today), else a taken-over console
     server would get through with a warning.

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
  console, the login service, NATS's operator or Keycloak. Its cost: a lost key is removed by
  editing the pin on each host.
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

- On `<presence>.keys.<anchor token>.v1`: `{"v":1, "anchor", "rp_id", "origin", "keys":[…], "iat",
  "exp"}`, one to eight keys, each its credential id, public key, algorithm, device label, the time
  it was added, and, for a key after the first, the `key-added` object an older key signed for it
  (RT-6.52 step 10), when there is one.
- Only the login service publishes there; the auth callout grants the subject to nobody else, as for
  the attestation record (RT-6.41 step 4). It writes the record when a key changes, at each console
  login and at each credential issue for the person's agents. `exp` bounds a withheld update: a week
  is proposed.
- A record of its own, not a field of the anchor record, because older hosts read that one strictly.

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
A removal needs a fresh login alone: it only takes away, so "Remove a lost key" works also when every
key is lost.

### The local memory, without a fixed pin

- **Where:** the login's file store, beside the served settings' cache (RT-6.48 step 12; under
  corral in the sandbox's private home): `owner-keys.json`, 0600 in a 0700 directory, written whole
  and moved into place; a link or another user's file is not read.
- **Format:** `{"form":1, "anchor", "rp_id", "origin", "first_seen", "keys":[{"credential_id",
  "alg", "public_key", "label", "seen", "approvals"}]}`.
- **First use:** with no memory for its owner's anchor, the server takes the record's keys as they
  are, each with `approvals` true, and says so. A memory for another anchor is replaced alike.
- **The intersection rule:** a key counts only while both the current record and the memory hold
  it. Dropped by the server, it stops counting and leaves the memory; dropped by the agent, it stops
  counting; added by the agent, it counts nothing. No record read yet, or one past `exp`: nothing
  counts, as with the attestation record (RT-6.41 step 6).
- **A key new on the server** enters the memory and is reported. For following it counts at once.
  For approvals it gets `approvals` true only when the record carries a `key-added` for it that
  verifies against a remembered key with `approvals` true, checked by the host's present rules.
- **The report:** the start's line; `bus_info.trust.keys` (source `memory` or `pin`, the keys that
  count, those new, dropped or waiting for approvals, by label and the start of the credential id);
  and one ask to the owner per change, posted as the host's login approval ask is
  ([RT-6.34](../../arc42/06-runtime-view.md#634-a-host-logs-in-to-keycloak)). It names the key and
  what to do if it was not the person: remove it on the console's page and set a fixed pin. Its
  answer changes nothing at the host; it carries the notice to wherever the person reads the bus.

### The fixed pin

- **What the console shows:** one line, `cbpin1-` and the base64url of the canonical bytes (ADR-022
  point 3) of `{"v":1, "anchor", "rp_id", "keys":[{"alg", "pk"}]}`, each key in its shortest form
  (33 bytes for ES256, 32 for EdDSA). Two ES256 keys make about 300 characters. No credential id: the
  host tries the at most eight keys. "Your keys" shows it with a copy button, anew after each change.
- **Where it goes:** `CB_OWNER_PIN`, or a path in `CB_OWNER_PIN_FILE` (both set refuses the start).
  The names follow [the environment names' rules](../../env-names.md) and are proposed (question 2).
- **What the server does:** a line that does not parse refuses the start, as a malformed
  `CB_SETTINGS_FINGERPRINT` does. An anchor that is not this session's owner leaves no key counting,
  with the reason in `bus_info`. Otherwise its keys count for following and approvals, and nothing
  else does. The key list record is still read and its differences shown, for information only.
- **No term:** only the person changes it, so there is no withheld removal to bound.
- **A place the agent could write:** the file must be this user's regular file, not a link, not
  writable by group or others, at most 4 KiB, as `trust.json` is checked (RT-6.52 step 7); under a
  sandbox the server also refuses a file, or a folder around it, that its own process can write. A
  refused file leaves no key counting, never back to the memory. The variable cannot be checked:
  under corral it comes from corral's configuration on the host's side; outside a sandbox the agent
  can edit the harness's settings, as it can edit `trust.json` there today, and `bus_info` warns.

### What counts, in short

| | Without a fixed pin | With a fixed pin |
|---|---|---|
| Keys for following | in the record and in the memory | the pin's |
| Keys for approvals | as above, first seen at first use or signed in by such a key | the pin's |
| A key added on the server | counts for following, reported; for approvals only with a signed `key-added` | reported, counts nothing |
| A key removed on the server | stops counting with the next record | reported, still counts (question 4) |

### Existing pins and `choirbus-trust`

- **`trust.json`** is read as a fixed pin (its owner's live keys, until the pin's term ends) for a
  transition of a few releases, with a notice at each start that the console's pin line replaces it.
  `CB_OWNER_PIN` beside it wins. Removing it is deleting a file.
- **`choirbus-trust`** goes, with `init`'s offer after `choirbus join` (question 3). So do the
  `owner-key` object with its code-keyed checksum and the host's inbox for key objects (RT-6.52
  step 10b). `key-added` keeps its form and travels in the key list record; a removal is a change of
  that record.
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
| **An agent in a sandbox** | Can remove keys from the memory, never add one. Deleting the memory makes the next start a first use, harmful only with the server side taken over too. Cannot register a key: only the console's client can. | Cannot change a variable set outside the sandbox; a pin file it could write counts nothing. |
| **An agent without a sandbox**, or one that rewrote its server (RISK-37) | Nothing holds, as today (ADR-024 point 2); `bus_info` warns. | The same. |
| **The console server taken over** | At a host's first use, its own key counts. Later, a key it adds counts for following, reported on every host; for approvals only with a `key-added` signed by an older key, which it gets only by making the person sign on its page while showing something else (ADR-024 point 9). Removing keys stops approvals and follows. | Cannot add or change a key. A wrong line shown at the moment of copying is the remaining risk. |
| **Keycloak taken over** | Logs in as the person and registers keys through the console: as above. Trusted by the owner's decision. | Cannot add a key; still decides who the host's owner is. |
| **NATS's or the login service's operator** | Can write a key list record: as the console's row. Can withhold a removal until the held record's `exp`. Can drop follow records, as today. | Cannot add a key. Can drop or suspend a follow, as today (RT-6.54 step 3). |
| **A lost key** | Removed on the console's page with a fresh login. A passkey needs the device's user verification, so a lost device is not a usable key by itself. | The person writes the new line on each host; until then the lost key counts there. |
| **How fast a removal arrives** | At once on a connected host, at the next connection otherwise; withheld at most until `exp`. | Only by the person's edit, host by host (question 4). |

Against the pin from the terminal: the fixed pin is as strong once copied, and needs the console
honest when copied, as `init` needs it honest at the gesture. Without a fixed pin a host trusts the
server side at first use, and gains a removal that reaches every host at once.

## When built

ADR-024 gets the amendment (point 3, point 2's command, the owner's 90-day term) and ADR-020's table
the console's and login service's rows for hosts without a fixed pin. RT-6.52 is rewritten around the
record, the memory and the pin; RT-6.54 step 3 reads "the keys that count"; registering keys gets a
scenario. The operator guide, the corral adapter, the environment names page and the website's
security answers and quick start follow. Tests per right, as ADR-020 asks: with an agent's, the
console's, NATS's or the login service's rights, try to make a key count for approvals on a host
with a memory and on one with a fixed pin, and fail.

## For the owner to decide

1. **A key new on the server, for approvals** (refinement 4b). Proposed: it counts for following at
   once with a report, for approvals only with a `key-added` signed by a remembered key. When every
   key is lost, none can sign: proposed, the person sets a fixed pin with the new key, or deletes the
   host's memory file (or starts a fresh sandbox home) for a new first use. The other way: a waiting
   time, say seven days of reports, after which a new key counts for approvals unsigned.
2. **The setting's names:** `CB_OWNER_PIN` and `CB_OWNER_PIN_FILE` proposed. `CB_OWNER_KEYS` says
   what it holds but reads close to `CB_OWNER`, the owner's name.
3. **Whether `choirbus-trust` stays for anything.** Proposed: it goes, and `trust.json` is read as a
   fixed pin for a few releases. Kept, it would serve only operators who want the code at the
   terminal.
4. **Whether a fixed pin honours a removal from the server.** The owner said the server has no say,
   so proposed: no. The other way removes a lost key in one place, at the cost that a taken-over
   server side could switch off a person's approvals everywhere; it could never add a key.
