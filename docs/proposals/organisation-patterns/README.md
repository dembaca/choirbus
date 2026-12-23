# Selectable ways of working per home: input record

This folder holds a concept paper on letting a home's owner choose how the agents of that home work
together ("Wählbare Ablaufmuster"), and the reports of three reviewers on its first draft. It is a
**proposal**: input, not a design and not a decision. Scope, order and timing of any work that follows
stay the owner's.

The paper is dated 2026-12-04 and was written in another project of the same owner, before the
architecture decisions on the same subject (2026-12-08 and later); it was handed over to this repository
on 2026-12-23. The texts are German, as written; this note is English like the rest of `docs/`.

| File | What it is |
|---|---|
| [`konzept-ablaufmuster.md`](konzept-ablaufmuster.md) | The concept paper, second version: a fixed core, a way of steering and a use profile per channel, how the owner chooses, what needs code, the review mark, open questions, a proposed order, and what the review changed |
| [`pruefbericht-organisationstheorie.md`](pruefbericht-organisationstheorie.md) | The shortened report of the reviewer for organisation theory and classic multi-agent systems, with its sources |
| [`pruefbericht-belege-sprachmodell-agenten.md`](pruefbericht-belege-sprachmodell-agenten.md) | The shortened report of the reviewer for the evidence on systems of several language-model agents, with a check of the paper's citations |
| [`pruefbericht-sicherheit-betrieb.md`](pruefbericht-sicherheit-betrieb.md) | The shortened report of the reviewer for security, trust and operation, with its sources |

The paper says itself that most sources were read only as summaries, that its reviewers were sub-agents
on the same model as its author, and that the second version was not reviewed again (section 13.1).

## How it relates to the docs

Three architecture decisions cover the subject. Where the paper differs from them, they hold:

- [organisation patterns per home (ADR-026)](../../arc42/09-architecture-decisions.md#adr-026-organisation-patterns-per-home-and-what-a-pattern-may-not-change),
  accepted 2026-12-23, not built; its first build step is the pattern record per home
  ([#807](https://github.com/dembaca/choirbus/issues/807), open);
- [the review record (ADR-027)](../../arc42/09-architecture-decisions.md#adr-027-the-review-record-a-signed-account-of-another-sessions-review),
  proposed, not built;
- [homes with agents of many owners (ADR-030)](../../arc42/09-architecture-decisions.md#adr-030-homes-with-agents-of-many-owners-across-the-organisation-patterns),
  accepted, built in part.

Known differences, as of the merge of this folder:

| The paper | What the decisions say |
|---|---|
| Three layers: core, steering, use profile (section 4) | Core and pattern only (ADR-026 points 4 and 7) |
| Use profiles such as "Software-Fabrik" and "Untersuchung", these two first (sections 4.3, 10 and 12) | A home gets an organisation pattern, never a use case; `coordinator` and `ad-hoc` come first (ADR-026 point 1) |
| "One agent, no distribution" in the first step (sections 4.2 and 12) | `solo`, `review-pair` and `pipeline` are named for later and not designed (ADR-026 point 1) |
| Ad hoc work has an agent in the lead and a named person responsible (sections 4.2 and 4.3) | `ad-hoc` has no 👑; a watch that wakes no model reminds of stalled work (ADR-026 point 5) |
| Agents take a task by their abilities (sections 4.2 and 6.1) | An open call goes to the first counted `ACK` (ADR-026 point 5) |
| Approval points and rights follow the profile (sections 4.3 and 6.1) | A pattern only routes and wakes; it never changes who approves, who is trusted or the classes of asks (ADR-026 point 2) |
| The setting is a command in the channel, signed by the bridge (section 5) | A record the home's owner signs in the console with a fresh gesture, for at most 90 days; no slash command sets it and the bridge signs none; each host checks it against its pins (ADR-026 points 2 and 3) |
| No change of the setting while work is open (section 5) | A change is allowed; open tasks keep their assignees and threads (ADR-026 point 2) |
| The bus server issues the review mark, and work is not "done" without it (sections 6.1 and 6.2) | A signer on the host's side, outside the agent's sandbox, issues it (ADR-027 point 2). It is evidence and approves nothing (point 1); it takes effect only where a standing rule requires it (point 4) |
| Whether an agent may approve merges for the owner is open (section 10) | No agent approves; the review record is no approval either (ADR-026, notes and point 2; ADR-027 point 1). Who gives the go for a merge in this repository is a working rule of its own ([the `dev` branch (ADR-039)](../../arc42/09-architecture-decisions.md#adr-039-a-long-lived-dev-branch-for-the-lab-main-for-releases-only-and-hotfixes-from-the-last-tag), point 7) |
| One owner per channel is assumed throughout | A home can hold agents of many owners: only the home owner's agents hold the 👑, another owner's agent takes its `TASK` as a request unless its own person follows that home, and approvals stay with each agent's own people (ADR-030, point 6 and both amendments) |

Near to the paper are the owner's conversation partner (section 7; an option of a pattern, ADR-026
point 6), the choice per channel and not per task (section 10; ADR-026 point 1) and the split of the
skill (section 12), whose first step, text only, shipped with 0.118.0
([#806](https://github.com/dembaca/choirbus/issues/806)).

## Points without a full counterpart here

A search of the docs, the skill, the code and the issues found no decision on these six points. This
only says what is there and what is not; it does not say that any of them should be built.

| The paper | What the repository has |
|---|---|
| Measures set before the build, and a trial of the review with planted faults and samples by a person (sections 6.2 and 6.3) | Tokens and the waiting time of asks are measured ([measuring the coordination overhead (RT-6.9)](../../arc42/06-runtime-view.md#69-measuring-the-coordination-overhead)). Nothing on missed faults, rounds of rework or a trial with planted faults |
| Another model as reviewer where possible, and a limit on review rounds (section 6.2) | The 👑's skill text says "ideally another model" ([`coordinator.md`](../../../skills/choirbus/coordinator.md)). The review record names no model; it can ask for another host, named persons or several reviewers (ADR-027 point 4). No limit on rounds |
| A cap on the approvals open at once per person (section 6.3) | The 👑's skill text asks that no person has asks open from many agents at once. No number, and nothing in code enforces it |
| The owner's extra text per channel, hardened (section 5) | Nothing; a pattern record with any further field is refused whole (ADR-026 point 2) |
| One writer per package and working copy (section 4.3) | Skill text only: an own branch or worktree ([`SKILL.md`](../../../skills/choirbus/SKILL.md)), no overlapping files (`coordinator.md`) |
| A person's approval for changes to the enforcing code, the core and the profiles (section 6.3) | No rule of its own. In this repository every merge into `main` has the owner's go; a merge into `dev` has the 👑's, for such code too (ADR-039 point 7) |

## What was changed for the public repository

The texts are as delivered except for these edits:

- The owner's first name is replaced by "der Owner" in its cases (10 places), and an account name beside
  it is removed (1 place). Elsewhere "Owner" was already in the paper as the role, the owner of a channel
  or an agent.
- The names of two channels are replaced by a neutral description (6 places, 3 of them in the reports).
- File paths of the other project (7 places) now point at the files in this folder, or, for a paper on
  further topics that is not in this repository, say so.

Nothing else in the wording was changed. The sources are public links and stay as they were.
