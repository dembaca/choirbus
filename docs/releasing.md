# Releasing

The repository owner's side of a release: the settings in GitHub and npm that guard the
publishing workflow, and what it builds. An operator needs none of this; how a release reaches
an installation is in the [setup guide](operator-guide.md#update-to-a-new-release). How the
owner tags and signs a release is in the repository's `CLAUDE.md`, *Releasing*.

## The upgrading guide

A release's section stays in the [upgrading guide](guides/upgrading-guide.md) for the two releases after it, then
leaves; a link to the page at a release tag that still holds it takes its place.

## Where a release comes from

From 0.131.0 a release is the merge of the long-lived branch `dev` into `main`, and a hotfix the
merge of a `hotfix/<x.y.z>` branch cut from the last tag; the owner tags that merge commit in
`main`, and `main` is merged back into `dev` afterwards
([the `dev` branch (ADR-039)](arc42/09-architecture-decisions.md#adr-039-a-long-lived-dev-branch-for-the-lab-main-for-releases-only-and-hotfixes-from-the-last-tag);
the rules in `CLAUDE.md`, *The `dev` branch and hotfixes*). Until 0.130.0 a release came from a
branch `release/<version>`. The lab's services run images built from `dev` (tag `dev`
in ghcr.io, `.github/workflows/dev-images.yml`); a release's images come only from its tag, below.

## Publishing the packages (the repository's owner)

From 0.110.0 the OpenCode plugin and the pi extension are published on npm as
`@choirbus/opencode` and `@choirbus/pi` by one workflow, `.github/workflows/publish.yml`,
on a pushed `v*` tag: it verifies the tag (`scripts/verify-release-tag.sh`: the name
`v<x.y.z>`, an annotated tag signed by a release key, `plugin.json` naming the version,
the commit on `main`), packs exactly that commit, and publishes the two tarballs it
hashed through npm's trusted publishing, with provenance and without any npm token.
**From 0.124.0 the same workflow also publishes the three service images and the Helm chart**
(ADR-033 point 9, #811; [the images and the chart](#the-images-and-the-chart), below)
(the addition of 2026-12-03 to the console's decision, its note *Built (0.110.0):
publishing*, in [ADR-015](arc42/09-architecture-decisions.md#adr-015-operator-web-console), now in
[its built reports](adr-records/adr-015-built-reports.md), block 8;
[RT-6.20](arc42/06-runtime-view.md#620-opencode-turn-cycle-through-its-plugin) and
[RT-6.27](arc42/06-runtime-view.md#627-pi-turn-cycle-through-its-extension) step 1). This
is the owner's setup, once, not the operator's: it lives in GitHub's and npm's settings,
never in the tree. Agents never create or push a tag, never publish, never approve the
environment and never change any of these settings.

**Why the settings and not the workflow guard it.** GitHub runs `publish.yml` from the
tagged commit, so whoever can push a `v*` tag can push one whose workflow skips its own
check. The tag check stops a wrong or unsigned tag of an honest push; against a tag
pushed by someone else only the settings below hold: who may push a `v*` tag (the
ruleset), who lets the publish job run (the environment's reviewer), and which workflow
npm takes a publish from (the trusted publisher).

**Order.** The repository will be renamed to `choirbus`, and npm's trusted publisher
names the repository: set the trusted publishers up on the current name
(`dembaca/ai-agent-bus`) now, so 0.110.0 publishes from its tag, and set them up again for
`dembaca/choirbus` right after the rename, before the first tag after it (the owner's
decision of 2026-12-04, bus ask n1:ai-agent-bus-dev:8963); a publisher that names the old
repository fails the first publish after the rename. The rename's pull request
also adds `dembaca/choirbus` to the list of repositories a package may fetch from
(`REPOSITORIES` in `scripts/package-start.py`, the one place; `pack-packages.sh` reads it
there), before the first tag after the rename.

1. **The npm organisation** `choirbus` on npmjs.com, owned by the owner, with
   two-factor authentication.
2. **The release keys** as the repository variable `RELEASE_SIGNERS` (Settings,
   Secrets and variables, Actions, Variables): the owner's public release keys, one per
   line, `<type> <base64> [comment]`, `ssh-ed25519` or a security key's
   `sk-ssh-ed25519`, no principal and no options, the form of the console's
   `CB_CONSOLE_RELEASE_SIGNERS_FILE`. A variable, not a secret: the keys are public,
   and the log may show them. The workflow refuses to publish while it is empty.
3. **The environment `npm-publish`** (Settings, Environments): the owner as required
   reviewer, and deployment limited to selected tags with the pattern `v*`. Leave
   "Prevent self-review" off: the owner pushes the tag and approves the run. The
   publish job waits there until the owner approves it; it is the only job with
   `id-token: write` and `packages: write`, and from 0.124.0 it gates the images and the
   chart as well as the npm packages: one approval for the whole release, and the
   environment's name stays, since npm's trusted publisher names it.
4. **A tag ruleset** for `refs/tags/v*` (Settings, Rules, Rulesets, a tag ruleset,
   active): restrict creations, restrict updates, restrict deletions, block force
   pushes; tags are never moved. Its bypass list holds only what the owner pushes tags
   with and the agents' token does not carry. A fine-grained token acts as the account
   that made it, so a bypass by role or by user (the owner, repository admin) would let
   the agents' token through too if it is the owner's account; a deploy key the owner
   alone holds keeps them apart. That is the one in use: the deploy key
   `~/.ssh/choirbus_tags` (with write access, comment "choirbus tag pushes, owner only"),
   the bypass's only entry. The owner signs the tag with the release key as before and
   pushes it with that key (#649; first so for v0.112.0):
   `GIT_SSH_COMMAND='ssh -i ~/.ssh/choirbus_tags -o IdentitiesOnly=yes' git push git@github.com:dembaca/choirbus.git v<version>`.
   GitHub answers "Bypassed rule violations … creations being restricted", as expected.
5. **The agents' own token** (the owner's answer of 2026-12-04, bus ask
   n1:ai-agent-bus-dev:8367): a fine-grained personal access token for this repository
   only, with the permissions Contents and Pull requests (read and write; Metadata read
   comes with them) and nothing else: no Administration, no Environments, no
   Deployments, no Actions, no Variables. Give it an expiry (90 days, say). The agents'
   `gh` reads it from `GH_TOKEN` in the environment their sessions start with (under
   corral the sandbox's environment, outside it the harness's), never from a file in a
   repository and never from the owner's own `gh` login. Renew it before it expires
   with a new token of the same permissions, set it, and revoke the old one; a leaked
   one is revoked at once. With it the agents cannot change the ruleset, the
   environment, the variable or the trusted publisher, cannot approve the publish job,
   and, outside the ruleset's bypass, cannot push a `v*` tag: the guards above become
   limits. Without the Workflows permission it cannot push a change under
   `.github/workflows/` either; such a branch is then pushed by the owner. Until it is
   in place the agents' `gh` acts with the owner's token, and the ruleset and the
   reviewer are rules the agents keep, not limits
   ([RISK-42](arc42/11-risks-and-technical-debt.md)).
6. **A placeholder `0.0.0` of each package, by hand, once** (the owner's decision of
   2026-12-04, bus ask n1:ai-agent-bus-dev:8490): npm takes a trusted publisher only for a
   package that exists. The owner publishes a tiny package of each name from his own
   machine, with no code in it: a `package.json` (`name` `@choirbus/opencode` or
   `@choirbus/pi`, `version` `0.0.0`, a description that names it a placeholder, the
   license) and a README that points to the project, nothing else:

   ```bash
   npm publish --tag bootstrap --ignore-scripts --access public
   ```

   in each of the two directories. These two placeholders are the one exception to "only
   by the workflow": no code, no provenance. Version 0.110.0 and every later one comes
   only from the workflow, with provenance.
7. **The trusted publisher, per package** (on npmjs.com, the package's settings,
   Trusted publishing, GitHub Actions; or `npm trust github <package> …
   --allow-publish`, to be confirmed against `npm help trust`): the repository
   (`dembaca/ai-agent-bus`, after the rename `dembaca/choirbus`), the workflow file
   `publish.yml`, the environment `npm-publish`, publishing allowed; set up on the
   current name now and again after the rename (*Order* above). Under **Allowed actions**,
   tick **publish**: a trusted publisher made after 2026-09-03 may only stage by default,
   and the publish job then fails with `E403 OIDC permission denied for this action` after
   a valid OIDC login and provenance signature (#649, 0.111.0's run 47699655398). Then, in
   the package's Publishing access, "Require two-factor authentication and disallow
   tokens", so no token publishes beside the workflow.

### The images and the chart

From 0.124.0 the workflow builds, besides the npm tarballs, the three service images and
the chart from exactly the commit the verify job named (never the tag's name again):

- **Build jobs, read-only.** `scripts/build-images.sh` builds the login service, the bridge
  and the console (`linux/amd64`, as the builds on `main`) into OCI layouts, with the
  release version and the commit as build arguments and as the labels
  `org.opencontainers.image.version` and `.revision`; `scripts/pack-chart.sh` writes the
  three digests into the chart in place of the markers `sha256:@@digest-of-<service>@@` of
  `values.yaml`, adds the commit (`annotations`) and the repository (`sources`) to
  `Chart.yaml`, and refuses a marker that is left, a chart whose `version` or `appVersion`
  is not the tag's, and a `values.yaml` that does not name this repository's images. Their
  outputs (the digests, the files' sha256) are what the publish job checks.
- **One publish job, no checkout, no build.** It runs in the environment `npm-publish`
  (above). It checks every downloaded file against its sha256, pushes the images with
  `crane` (a fixed release whose archive's checksum is checked) so the manifests stay
  as built and the registry's digest is the one the chart names, then pushes the chart
  (`helm push`), checks that the registry holds the packed file's layer, attests each of the
  four with GitHub's build provenance (stored in the registry), and last publishes the npm
  packages, so a half-done release never leaves a chart that points at an image that is
  missing.
- **A version is never replaced.** Before a push the job asks the registry for `:<version>`
  of each image and for the chart's version: another digest stops the job, the same digest
  passes and is not pushed again. Re-run only the failed jobs; a full re-run builds again (the
  builds are not reproducible), gets other digests and is refused by that rule.
- **The owner's part, once.** The GHCR packages `choirbus-auth`, `choirbus-bridge` and
  `choirbus-console` exist and take the repository's `GITHUB_TOKEN`; the new package
  `charts/choirbus` starts private and linked to the repository (its source annotation):
  make it public in the package's settings after the first publish, and check that the
  repository has write access on it (Package settings, Manage Actions access). Helm's own
  `.prov` signature needs a PGP key the project does not use, so none comes in.
- **What it does not prove,** as under [*Install with the chart*, step 1](operator-guide.md#install-with-the-chart): the
  attestation names the workflow, not the owner's tag; the chart's revision annotation and
  `git verify-tag` close that gap.
- **A dry run on every pull request** that touches these paths (the `release-dry-run` job of
  `checks.yml`) builds the three images and packs the chart without pushing and runs the
  chart's tests, so the build and pack path does not wait for a tag to be tried. The push
  and the attestations are only tried by a tag.

**Reading the settings back** (read-only; `{owner}/{repo}` is the repository `gh` is in):

```bash
gh api 'repos/{owner}/{repo}/rulesets' --jq '.[] | select(.target == "tag") | {id, name, enforcement}'
gh api 'repos/{owner}/{repo}/rulesets/<id>' \
  --jq '{enforcement, conditions, rules: [.rules[].type], bypass_actors}'
gh api 'repos/{owner}/{repo}/environments/npm-publish' \
  --jq '{protection_rules, deployment_branch_policy}'
gh api 'repos/{owner}/{repo}/environments/npm-publish/deployment-branch-policies' \
  --jq '.branch_policies[] | {name, type}'
gh api 'repos/{owner}/{repo}/actions/variables/RELEASE_SIGNERS' --jq .value
```

The ruleset should show `enforcement: active`, the condition `refs/tags/v*`, the rules
`creation`, `update`, `deletion` and `non_fast_forward`, and no bypass the agents'
token carries; the environment a `required_reviewers` rule naming the owner and one
policy `v*` of type `tag`.

**A release, then.** After the owner pushes the signed tag (the tag itself: *Releasing* in
the repository's `CLAUDE.md`), the workflow's verify and pack jobs run, and
the publish job waits for the owner's approval in the Actions tab. A re-run for a version
npm already has ends at npm's refusal, which the job names as such: a version is
published once and never replaced; a fix is a new version from a new signed tag.
