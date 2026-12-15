# ACP over NATS: input record

This folder holds the input for
[ADR-034, steering a person's own agents by the Agent Client Protocol through NATS](../../arc42/09-architecture-decisions.md#adr-034-a-persons-own-agents-steered-by-acp-through-nats).
It is the **record of an experiment**, not a design and not a decision. What the repository's
owner decided is that the ADR is written down (2026-12-15, "passt für mich. ADR anlegen" in the
thread of bus post n1:masterplan:22096); whether and when anything of it is built stays the
owner's.

The text was written in another project of the same owner and handed over to this repository on
2026-12-15. It is German, as written; this note is English like the rest of `docs/`.

| File | What it is |
|---|---|
| [`acp-poc-ergebnis.md`](acp-poc-ergebnis.md) | The result of the experiment in the owner's lab on 2026-12-15: six questions (login with a person's subscription by a link in a pod, the login surviving a pod's restart, prompt, stream, history and cancel through NATS, the login terminal through NATS, a laptop under corral, a host outside corral that starts tmux windows), each answered yes, with the measurements, the surprises, the limits and what was not tested |

## How it relates to the docs

- **The ADR is the current text.** Where the record's last section ("Entwurf für ein
  Choirbus-ADR") and ADR-034 differ, the ADR is right: it was checked against the Agent Client
  Protocol's specification and against ADR-020 to ADR-025.
- **The experiment ran on a NATS server of its own, without login and without rights.** Nothing
  in it shows how the tunnel behaves on a bus's NATS with the login service's credentials; the
  ADR names the rights that are missing.
- **Nothing of the experiment's code is in this repository.** The record describes it (a bridge
  and a start wrapper in Node, a client in a pod); the ADR designs no code either.
- **Changed against the text as handed over:** the lab's cluster name and the laptop's host name
  are replaced by a description ("dem Cluster des Labs", `<laptop>`), since this repository is
  public. Nothing else is changed: the heading "Ergebnis in vier Antworten" stands above six
  rows, as handed over (questions 5 and 6 were added to the experiment later).
- The record names "weitere Themen" of a concept paper; those sections are not in this
  repository. The start service they describe (quota, a signed start command, a login's
  confirmation when a coordinator asks for a start) is a later ADR of its own.
