# Follow on short-lived hosts: how the owner's key gets there

A proposal for issue #1056, written 2026-12-15. **Nothing here is decided or built.** The
owner decides; what is chosen becomes an amendment to
[ADR-030](../../arc42/09-architecture-decisions.md#adr-030-homes-with-agents-of-many-owners-across-the-organisation-patterns)
(its part D, the follow) and to
[ADR-024](../../arc42/09-architecture-decisions.md#adr-024-trusted-people-by-invitation-pinned-at-the-agents-host)
point 3, and a scenario of its own with a test.

## The question

A host's agents take another person's crown as their coordinator only by a `follow` record
their owner signed with a passkey, and each host's server checks that signature against the
owner's key **pinned at that host**
([RT-6.54](../../arc42/06-runtime-view.md#654-following-another-persons-crown-the-signed-follow-record)).
The key gets there by `choirbus-trust init`: a one-time code at the host's terminal, a passkey
gesture in the console, a yes at the terminal (ADR-024 point 3).

A host that lives for minutes, a pod in a cluster or a cloud agent's container, has no
terminal a person sits at and is gone before anyone could answer. It never runs `init`, holds
no pin, and so follows nobody (the owner's decision in bus thread n1:ai-agent-bus-dev:21664;
ADR-030's amendment says so). The Keycloak login binds such a host to a person, but **the pin
must not come from the console or from Keycloak alone**: either could then name a key of its
own as the person's and sign follow records with it.

So: where does a host that is built anew for each session get its owner's public key from,
and what does it check it against?

## What a pin is, and what follows from that

- **It is public.** `trust.json` holds the owner's anchor and name, the passkey's public key
  with its credential id, the console's relying party id and origin, and the term (`until`,
  90 days from the last confirmation). Nothing in it is secret. What must be protected is its
  **integrity**: whoever can write it decides whose signature the host believes.
- **A fresh host can check nothing it did not bring.** Any check of a key that arrives over
  the network needs something to check against. For `init` that is the code the host made
  itself and the person typed. A host without a person at it can only use what its **start
  configuration** gave it: the image, the environment, a mounted file. Every option below
  therefore comes down to that configuration; they differ in how much of the pin it carries
  and in who else takes part.
- **Whoever writes the start configuration already runs the host.** They choose the image
  and so the code that judges signatures. Giving them the pin as well adds no new trusted
  party. ADR-024 point 3 names this already: such a host "takes `trust.json` and its mark
  from its environment's configuration, whose provider is then that host's anchor", named
  there and not designed.
- **A pin is more than the follow.** Once a host pins, the pins are its only trust (ADR-024
  point 1): the signed approvals of ADR-022 and the mandate of ADR-025, once built, are
  checked against the same key. A pin that arrives by a weaker way than `init` should not
  silently carry all of that.

## The options

### Staying as it is

Short-lived hosts follow nobody. Their agents take tasks from their own owner's crown and
from their own owner, and from no other person's crown.

- **Threat:** none added.
- **Cost:** in a home whose crown is another person's, a person's cluster and cloud agents
  stand beside the work. That is the case the follow was made for, and the hosts that live
  shortest are the ones most likely to be sandboxed, which is the follow's own condition.

### The pin in the start configuration

The person exports their pin once at a host that has it (a new `choirbus-trust export`,
which prints the public pin and no secret) and gives it to the short-lived hosts as a file
their process cannot write: baked into the image, or mounted read-only (a Kubernetes
ConfigMap, a cloud environment's file).

- **Who is trusted:** whoever writes the image or the mount, and they run the host anyway.
  Not the console, not Keycloak, not NATS, not the login service.
- **Threats:**
  - *A steered agent rewrites the pin* and then signs its own follow record. Closed only when
    the file is not writable by the agent's process; the host can tell (`trust.load` already
    reports what it could write) and must refuse a provided pin it could write.
  - *A lost key stays pinned.* A `key-removed` object needs a yes at a terminal, which is not
    there. The removal reaches these hosts only when the configuration is changed. A pin
    baked into an image lives as long as the image is used; a mount is changed in one place.
    The pin's term bounds both.
  - *A pin for the wrong person.* The host must check, as `init` does, that the pin's anchor
    is the one its own login runs as, at every start. Then the configuration and the Keycloak
    login must agree, and neither alone makes a host follow.
  - *A stale image* follows nobody once the term has run out: it fails closed.
- **Cost:** one new command, one new way to load a pin, and a person who renews the export
  before its term ends.

### The pin carried by the join, checked against a fingerprint in the start configuration

The console's answer to the join carries the owner's pin. The host takes it only when its
SHA-256 over the canonical bytes equals a fingerprint in the host's start configuration,
handed over by another way than the console, as the settings' fingerprint is
([RT-6.48](../../arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings)).

- **Who is trusted:** the same party as above, whoever writes the start configuration. The
  console only delivers.
- **Threats:** those of the option above, and:
  - *The console withholds or delays the pin:* the host follows nobody. It can do that today
    by other means; it cannot plant a key.
  - *A second thing to rotate.* Every new key, every renewal changes the fingerprint in every
    start configuration; a fingerprint left unchanged is a pin left unchanged.
- **Cost against the first option:** a new field in the join's answer, a new store at the
  console for pins, and a new fingerprint name, to save copying a file of a few hundred
  bytes. It buys no trust the file does not give.

### Ways that do not hold

- **From the console or Keycloak alone**, for example the join's answer without a
  fingerprint, or a key attribute in the person's Keycloak account: ruled out in the issue.
  Either party could sign a follow as any person.
- **The first key seen on the trust carrier** (trust on first use): whoever runs NATS, the
  login service or the console decides what a fresh host sees first, and a host that lives
  minutes sees it first every time.
- **A long-lived host of the same person vouches** for the key over the bus: a host holds no
  key of the person's, so this would make an agent's word count as the person's, which
  ADR-020 forbids.
- **`init` with a longer-lived code** set in the environment: the code is a secret that keeps
  the console's page from being replayed; put into a configuration it is a secret shared with
  every pod, valid for long, and the passkey gesture would still need a person for each start.

## Recommendation

**The pin in the start configuration**, as ADR-024 point 3 already names it, with four rules:

1. **It counts for the follow alone.** A pin that came from the configuration is marked as
   provided. A follow record is judged against it; it trusts no person and approves nothing.
   The follow grants tasks and never approvals, so the weaker way in carries only the weaker
   right. Whether a provided pin may later count for signed approvals (ADR-022) is a decision
   for the time those are built.
2. **Not writable by the agent, or not used.** The host refuses a provided pin whose file or
   folder its own process could write, and says so in `bus_info`.
3. **The anchor must be the login's own**, checked at every start, so configuration and
   Keycloak must agree.
4. **A short term.** An exported pin carries a term of its own, shorter than the 90 days of
   a pin confirmed at a terminal, because a removal does not reach it. A mounted file is
   preferred to an image for the same reason, and the operator guide says so.

The presence flag `pinned` (RT-6.54 step 8) would say which kind of pin a host holds, so the
console's page shows a person where their follow counts by a provided key.

The fingerprint in the join is the same trust for more parts; it can be added later for
installations where copying a file is the obstacle, without changing who is trusted.

**Sessions started through an ACP host**
([ADR-034](../../arc42/09-architecture-decisions.md#adr-034-a-persons-own-agents-steered-by-acp-through-nats),
proposed, not built) fit this: the ACP host of a machine is long-lived and pinned by `init`,
and can hand its pin to the sessions it starts as a file they cannot write. That is the start
service's own decision and only noted here.

## For the owner to decide

1. Which way: stay as it is, the pin in the start configuration (recommended), or the
   fingerprint in the join.
2. Whether a provided pin counts for the follow alone (recommended), or for all a pin does.
3. The longest term of an exported pin. A proposal: 30 days.
4. Whether a host refuses a provided pin it could write (recommended), or only warns.

## Not looked at

How each cloud provider's environment mounts a file read-only, and whether its agent's
process can write there, was not tried. Nothing was run against a cluster.
