# Working in this repo

## Docs move with the code

The behaviour spec lives in [docs/arc42](docs/arc42) (arc42, LEAN depth). A change
is not done until the docs say what the code now does:

- **Which doc?** [docs/doc-map.toml](docs/doc-map.toml) maps code paths to the docs
  they must update. CI fails a PR that changes a mapped path without one of its
  docs; a change that truly needs none gets the `no-doc-change` label. A rule may
  also carry an `exclude` list of globs whose matches it does not claim — the login
  service leaves out its own `*_test.go` and `*/testdata/*` that way, so a
  test-only PR needs no label. The matcher and the shipped map are pinned by
  [tests/hooks/test_doc_map.py](tests/hooks/test_doc_map.py).
- **NATS resources and rights are one list.** [The resource directory and the rights matrix](docs/arc42/08-crosscutting-concepts.md#83-nats-resources-and-rights)
  name every subject, stream, consumer and key-value bucket and what each credential may
  do with it. A PR that adds, removes or changes any of them, or a credential's
  permissions or limits, updates that section in the same PR and keeps it current; other
  docs link to it instead of listing rights.
- **What the console lets whom do is one table.** [Console functions by role](docs/arc42/08-crosscutting-concepts.md#console-functions-by-role)
  says for a member, an operator and an administrator. A PR that adds, removes or gates a
  console function or route updates it in the same PR.
- **Runtime texts are product, not docs.** `SKILL.md`, the MCP `instructions` in
  `mcp/src/…/server.py`, the hook `reason` texts and the `hooks/hooks.json`
  description are read by agents at runtime. Update them with the behaviour.
- **Scenario ids.** Section 6 scenarios are `RT-6.x` (their section number).
  Reference the id from the code that implements a scenario, from `SKILL.md`,
  and from at least one test in `tests/hooks/` (hook behaviour) or `mcp/tests/`
  (MCP server behaviour), or a `_test.go` beside a Go service under `services/`. A new scenario needs a test.
- **The website is product copy too.** [`site/`](site) (published at
  https://dembaca.github.io/ai-agent-bus/) promises features, a
  harness matrix, security answers and a quick start. A PR that adds or changes
  a feature, a harness's support, a security property or an install step
  updates `site/index.html` and its illustrations in the same PR, or says in
  its body why the site needs no change.
- **Describe once, link elsewhere.** README, adapter docs and `docs/protocol.md`
  link to the arc42 section instead of restating behaviour.
- **Version bump → CHANGELOG.md entry** for that version, and the same version in
  `.claude-plugin/plugin.json` (the one doc-check reads), `mcp/pyproject.toml`,
  `mcp/src/…/__init__.py`, `vibe/plugin.json` (the Vibe plugin package, installed per project)
  and `mcp/uv.lock` and `console/server/uv.lock` (it pins the MCP package;
  doc-check compares the first four), and, once the Helm chart exists, `version` and `appVersion`
  in `deploy/helm/choirbus/Chart.yaml` (doc-check compares them too).
- **Which number?** SemVer from 0.72.0. Minor: a new tool, argument or
  command, a noticeably changed behaviour, anything breaking (under
  `### Breaking` in its CHANGELOG entry). Patch: fixes that change no
  behaviour, docs, tests. A hotfix is a patch by definition (*The `dev` branch and
  hotfixes*).

## Releasing

The PR that bumps the version also checks the website against its CHANGELOG
entry: the features, harness matrix, Security Q&A and quick start in `site/`
say what the version does. Fix what is off in that PR, before the owner is
asked to sign.

A version reaches hosts as a release tag (ADR-011); every tag is signed,
since the operator console checks a pinned release tag's SSH signature against
its release keys (`CB_CONSOLE_RELEASE_SIGNERS_FILE`) and serves no pin that
does not verify ([the version pin and its signature check](docs/operator-guide.md#the-version-pin-and-its-signature-check),
step 5 of [the console serves a person's settings (RT-6.48)](docs/arc42/06-runtime-view.md#648-the-console-serves-a-persons-settings)).
The publishing workflow checks the tag too, before it publishes (below); those
two are the only checks: no host verifies a tag, and Claude Code's
marketplace follows the default branch unchecked
([the packages as a second release path (RISK-42)](docs/arc42/11-risks-and-technical-debt.md#111-risk-register)).
A release is the merge of `dev` into `main`, a hotfix the merge of its `hotfix/<x.y.z>`
branch (*The `dev` branch and hotfixes*). After that merge the owner, and only the owner,
creates the annotated SSH-signed tag `v<version>` (the version in `.claude-plugin/plugin.json`)
on the merge commit in `main`, never on a `hotfix/*` head or a commit of `dev`,
and pushes it: `git tag -s v<version> -m v<version> <merge commit>`
(`gpg.format=ssh`, the owner's release key), checks it with
`git verify-tag v<version>` (`gpg.ssh.allowedSignersFile` with the pinned keys),
then pushes it with the deploy key `~/.ssh/choirbus_tags`, the tag ruleset's only
bypass (the agents' token cannot push a `v*` tag):
`GIT_SSH_COMMAND='ssh -i ~/.ssh/choirbus_tags -o IdentitiesOnly=yes' git push git@github.com:dembaca/choirbus.git v<version>`. Never `-f`: a tag is never moved or re-signed
(where a console pins the tag, a moved one fails its pin check, since the pin
names the commit; a host checks no tag). Agents never sign and never create or
push version tags.

Once the owner's signed tag is pushed, `.github/workflows/publish.yml` verifies it
(`scripts/verify-release-tag.sh`) against the repository variable `RELEASE_SIGNERS`,
packs exactly its commit and, after the owner approves the `npm-publish` environment,
publishes the three service images and the Helm chart to ghcr.io (from 0.124.0, with GitHub's
build provenance) and `@choirbus/opencode` and `@choirbus/pi` with npm's provenance
([publishing the packages](docs/releasing.md#publishing-the-packages-the-repositorys-owner)).
Agents never publish and never approve that environment.

With the key on a YubiKey (FIDO2, `sk-ssh-ed25519`), macOS's own `ssh-keygen`
cannot sign ("No FIDO SecurityKeyProvider specified"); Homebrew's can
(`brew install openssh`). The release keys are listed in the console's
`CB_CONSOLE_RELEASE_SIGNERS_FILE` and the bridge's `CB_BRIDGE_RELEASE_SIGNERS_FILE`,
in authorized_keys form without a principal
([rotating the release keys](docs/operator-guide.md#rotating-the-release-keys));
`verify-tag` needs an allowed-signers file with the principal in front:

```bash
echo "cb-release $(cat ~/.ssh/id_ed25519_sk.pub)" > "$TMPDIR/allowed"
git -c gpg.format=ssh -c gpg.ssh.program=/opt/homebrew/bin/ssh-keygen \
    -c user.signingkey="$HOME/.ssh/id_ed25519_sk" \
    tag -s v<version> -m v<version> <merge commit>     # touch the key
git -c gpg.ssh.program=/opt/homebrew/bin/ssh-keygen \
    -c gpg.ssh.allowedSignersFile="$TMPDIR/allowed" \
    verify-tag v<version> &&
  GIT_SSH_COMMAND='ssh -i ~/.ssh/choirbus_tags -o IdentitiesOnly=yes' git push git@github.com:dembaca/choirbus.git v<version>   # the tag ruleset's only bypass
```

What a release needs first goes into its CHANGELOG entry as a line of its own,
`Needs: CB_PROPS_PREFIX alike on every server`: only `CB_*` and `MM_*` names, versions
`x.y.z` and lowercase words of at most 15 letters, each with an optional `,` or `.`, at
most 120 characters, since every agent's notice shows it (RT-6.30). A host before
0.103.0 drops a line with a `CB_*` name, so the `Needs:` lines of 0.103.0 and of the
release that removes the old-name fallbacks name no `CB_*` name: old `MM_*` names,
versions and words only, the new names go into the entry's text
([docs/env-names.md](docs/env-names.md#the-needs-rule)). A release with a known bad predecessor says
`Withdrawn: v<x.y.z>[, v<x.y.z>]`, and the bridge's `CB_BRIDGE_RELEASE_WITHDRAWN`
follows those lines ([withdrawn releases](docs/operator-guide.md#withdrawn-releases)).
doc-check enforces both forms.

For every record the bridge writes and hosts read, the older readers' rows
(`mcp/tests/older_hosts.py`) pass, or the entry's `Needs:` line names the host version
they need.

## The `dev` branch and hotfixes

From 0.131.0 all work goes to one long-lived branch, `dev`, and `main` holds releases only
([the `dev` branch (ADR-039)](docs/arc42/09-architecture-decisions.md#adr-039-a-long-lived-dev-branch-for-the-lab-main-for-releases-only-and-hotfixes-from-the-last-tag),
the owner's decisions of 2026-12-19 and 2026-12-20). It replaces the release branches
`release/<version>` of 0.108.0 to 0.130.0; no new one is cut. The first `dev` was cut from
`main` at 0.130.0's release merge. `main` stays the default branch (Claude Code's marketplace
follows it).

- **PRs target `dev`.** Every fix and feature PR targets `dev` (`gh pr create --base dev`). The
  lab runs `dev`'s head, and its services run the images built from `dev` (tag `dev` in
  ghcr.io, `dev-images.yml`).
  `dev` carries the next version: right after a release merge a PR into `dev` bumps it to the
  next minor version with its CHANGELOG entry.
- **The gate for a merge into `dev`** is the local checks (*Before you push*), the compose smoke
  rows that cover the change, the cross-review (Fable counts) and the merge go of
  ~masterplan's 👑, which names the head; for a PR in login, tokens, rights, NATS permissions,
  hook trust or release and signing too, which keeps the full way. That merge does not wait for
  CI; a go is asked without "once CI is green". Merge commits only.
- **CI on `dev` is deferred, never skipped.** A PR into `dev` runs no CI once the workflows' gates
  test for `dev` (not built yet; until then such a PR runs its CI as a PR into `main`); the `ci`
  label starts a run of its own where one is needed. Once a night, when `dev`'s head moved, a dispatcher on
  `main` (`nightly-dev.yml`) runs the whole suite on `dev` (`checks.yml`, `auth.yml`, `bridge.yml`, `keycloak.yml`,
  `browser.yml`, `testrig.yml` with its 50-stop statistics); the 👑 sends each failure to its PR's author. A
  run by hand covers a branch, not a PR: `checks.yml` that way makes no doc map check (each PR's
  doc-check is in its local checks).
- **A release** is a PR from `dev` into `main`, merged as a merge commit with the owner's go.
  Before it the 👑 starts the whole suite by hand on `dev`'s head (`gh workflow run <file> --ref
  dev`; `testrig.yml` with its input `stops` at 5, about 20 min, at 50, about 90 min, only for a
  change to the crown or presence timers; `coord-run` fails when any stop is not taken over).
  **`dev` merges into `main` only after that run passed completely on the head the release PR
  names**, and the release PR runs the full suite once more. The owner tags the merge commit
  (*Releasing*).
- **A hotfix** starts from the last tag: `hotfix/<x.y.z>` (its own version, the next patch of the
  released line), cut from `main`'s head. It is a patch by definition: a fix with no new tool,
  argument or command and nothing breaking; what needs more waits for the next release. Its PR
  targets `main`, carries the patch bump with its CHANGELOG entry (with `Needs:` and
  `Withdrawn:` lines where they apply), runs its CI as every PR into `main`, and merges as a
  merge commit with the owner's go. The owner tags that merge commit.
- **The back-merge.** After each release and each hotfix a PR merges `main` into `dev` (a merge
  commit), so `dev` holds every tag; a hotfix's lands before the next release. It gets the `ci`
  label, and the 👑 starts the six workflows by hand on its head. Its conflicts are resolved by
  whole sides or by hand (*Conflicts*): the version files take the higher version, the
  CHANGELOG keeps both entries with the newer on top and a struck line struck,
  `scripts/complexity-baseline.json` takes each entry's lower number, `mcp/tests/older_hosts.py`'s
  `PROVEN` the newer proof.
- **Into `main`** come only releases, hotfixes and their CI fixes; every PR into it runs CI as
  before, and the owner gives each go.

## Small changes

A change of at most about 50 lines, in one area, with no new behaviour and nothing
in login, tokens, rights, hook trust, NATS permissions or release and signing, may
skip an ADR and repeated review rounds. Changes in login, tokens, rights, hook trust,
NATS permissions or release and signing always take the full way. It keeps:

- **One review** by a model with the overview of the whole (Opus or Fable, never a
  cheaper one because the diff looks small), which reads the change against its
  callers, the runtime texts and the docs, for corner cases.
- **Green CI for the areas it touches** (`checks.yml` runs each job only for the
  areas a PR changes; a file no area claims runs all of them).
- **The merge go** as usual.

**Basis rule** (the merge approver's call, agreed with the ~chat-next coordinator on
2026-11-28 at the owner's request; for PRs into `main` only, which are now releases and
hotfixes; `dev` has its own gate under *The `dev` branch and hotfixes*). A PR whose CI went green on an older `main` may
merge without a new run when all of these hold:

- the areas `changes`' script sets for `main`'s commits since the PR's base and those it
  sets for the PR (its outputs `py`, `opencode`, `pi`, `site`, `console`, `pkg`, not
  directories: `mcp/` sets four) share none, and neither side touches a path that runs everything
  (`checks.yml`, an unclaimed path, a deletion or a rename);
- `main`'s commits touch none of `docs/doc-map.toml`, `scripts/`, `ruff.toml` and
  `.shellcheckrc`, and the `docs` job's two commands pass on the merged tree
  (`arc42-lint.py docs/arc42 --strict`, `doc-check.py`): doc-check reads all of
  `docs/arc42/`, `docs/env-names.md`, the versions and every tracked file for
  scenario ids and environment names, so a PR and `main` can each pass it alone and
  fail together;
- the PR and those commits do not both touch the paths of another workflow
  (`auth.yml`, `bridge.yml`, `keycloak.yml`, `testrig.yml`);
- `main`'s newest completed run is green and no run of a merge made under this rule
  is still going, so at most one such merge is unproven at a time;
- GitHub says mergeable and clean with no commit since the run, and the PR's
  CHANGELOG lines read clean against `main`.

A request under it names the base, `main`'s head, the areas of both diffs and the
result of the two docs commands on a trial merge, with the two commits it was made
from (the PR's head and `main`'s head; a result for an older `main` does not count).
A trial merge that needs a conflict resolved by hand turns the rule off for that PR:
merge `main` in and rerun. The approver takes both file lists from GitHub and runs
the script's `case` on them.

**Conflicts.** Resolve a conflict in text by taking whole sides or writing it by
hand, never with a character- or word-level merge script (one garbled the CHANGELOG
in #295 and #305), and read a merge's CHANGELOG and doc hunks as text.

## Processes on the machine

Test runs and hand-started servers leave nothing running (#1377).

- A server you start by hand listens on `127.0.0.1` (a `nats-server` without a host listens
  on every interface) and ends in the same command (`trap 'kill "$pid"' EXIT`).
- A run with a timeout ends its whole process group, not only `uv`: `pytest` and its servers
  live on otherwise.
- A worktree is removed only after everything started in it has ended.
- A test or the rig starts a `nats-server` only through `bus_testrig.natsproc.popen`;
  [tests/hooks/test_servers_on_loopback.py](tests/hooks/test_servers_on_loopback.py) checks that.

## Complexity ratchet

Production code gets no new function above cyclomatic complexity 15, and a function already above 15 gets no more complex; today's are in `scripts/complexity-baseline.json`, which may only shrink.
`scripts/complexity.py` checks it and prints the numbers per language; `--update` lowers or drops entries after a refactor, never adds or raises one, and `--base <ref>` fails when the baseline holds more than that branch's: the branch the PR targets (`origin/dev` for a PR into `dev`, `origin/main` for a hotfix or a release). A new function above 15 is split, not baselined; a moved one counts as new: say why in the PR.
No CI job runs it: it is part of "Before you push" and of the reviewer's read.

## Before you push

```bash
python3 scripts/arc42-lint/arc42-lint.py docs/arc42 --strict
python3 scripts/doc-check.py --base origin/dev   # origin/<the branch the PR targets>: main for a hotfix
uv run --no-project --with lizard==1.26.1 scripts/complexity.py --base origin/dev   # the complexity ratchet: the same base
uv run --directory mcp --with pytest-xdist pytest -q -n 8 tests ../tests/hooks   # both suites in one run
git ls-files -z '*.sh' '*.sh.example' | xargs -0 shellcheck -S warning
uvx ruff@0.17.2 check
uv run --directory mcp mypy
npm --prefix site ci && npm --prefix site run typecheck && npm --prefix site run build   # when site/ changed
```

`scripts/arc42-lint/` is vendored from MSiccDev/arc42-toolkit — do not edit it;
own checks go into `scripts/doc-check.py`.

## CodeScene's findings

CodeScene reviews each PR ([docs/codescene.md](docs/codescene.md)) and posts its findings as
annotations on a check run, "CodeScene Code Health Review (<target branch>)" (app `codescene-access`). Before you call a PR done, read them for
its head:

```bash
gh api repos/dembaca/choirbus/commits/<head>/check-runs \
  --jq '.check_runs[] | select(.app.slug | test("codescene"; "i")) | "\(.id) \(.name) \(.conclusion)"'
gh api repos/dembaca/choirbus/check-runs/<id>/annotations \
  --jq '.[] | "\(.path):\(.start_line) \(.annotation_level) \(.title): \(.message)"'
```

Fix the findings your change brings in, or say in one line in the PR why not. The reviewer's
read looks at them too. A finding in code the PR does not touch is not the PR's.
