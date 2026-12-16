# CodeScene on the pull requests

CodeScene's free plan for open source reviews this repository's pull requests: project 88637
on codescene.io. Its findings come as annotations on a check run of the PR's head. How authors
and reviewers read them is in [CLAUDE.md](../CLAUDE.md#codescenes-findings).

## What only the repository's owner can do

As of 2026-12, codescene.io's cloud has no REST API: [its FAQ](https://codescene.com/faqs)
says the API is "only available for the On-Prem version". So the setup is done by hand, in
CodeScene's web interface, by the repository's owner. No token or secret goes into this
repository or the chat.

1. **The project points at today's repository.** The project's repository settings name
   `dembaca/choirbus`, the repository's name since its move from the old one.
2. **The pull request integration is on.** It uses the GitHub provider and posts
   annotations in the check run ("Post annotations in the Check Run"). It does not comment on
   every PR. The threshold is 80.
3. **The PRs that matter are not filtered out.** Fix and feature PRs target a release
   branch `release/<version>`, not `main` (see *Release branches* in CLAUDE.md). The release
   PR's source is `release/<version>`. The integration's filters must let both through:
   - "Ignore PR Stacks" off, if it skips PRs whose target is not the default branch;
   - no source branch exclusion `^release/`, if the release PR into `main` is to be reviewed.
4. **The check.** After the next push to any open PR, the first `gh api` command in
   CLAUDE.md lists a check run whose app slug names CodeScene. If none comes, the
   integration does not reach this repository: check steps 1 to 3.

## Not built

- **`cs delta` in `checks.yml`.** CodeScene's command line tool needs a project token
  (`CS_ACCESS_TOKEN`). The free plan's page does not say whether it includes one. The tool
  is added only once the owner confirms it does, as a hint and never as a gate. The token
  would be a repository secret, and no PR from a fork would get it.
