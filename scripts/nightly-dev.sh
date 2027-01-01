#!/usr/bin/env bash
# The nightly run of the whole suite on `dev` (ADR-039 point 5; the owner's answer to its
# question 1, bus ask n1:ai-agent-bus-dev:27100). Run by .github/workflows/nightly-dev.yml
# on `main`, since GitHub runs a schedule only on the default branch:
#
#   scripts/nightly-dev.sh <stops> <force>
#
# 1. Reads `dev`'s head. A workflow that already has a run by dispatch on `dev` at that
#    head (the last night's, or the 👑's by hand) is not started again; for testrig.yml only
#    a run with <stops> stops counts (its run name says them), so a run by hand with 5
#    does not stand in for the nightly 50. When all six have one and <force> is not
#    `true`, `dev` has not moved: nothing runs, nothing is reported.
# 2. Starts the others with `gh workflow run <file> --ref dev` (testrig.yml with the input
#    `stops`), then waits for all six runs to finish.
# 3. Writes a table of the six runs and testrig's numbers (its artifact full-nats-results)
#    into the step summary.
# 4. A failure opens the issue labelled `nightly-dev`, or comments on the open one, naming
#    the head and the failed runs: the 👑 finds it there and sends each failure to its PR's
#    author. So does a night this script cannot finish (a run that never showed up, a `gh`
#    error). A green night comments on that issue and closes it. Exits non-zero on a failure.
#
# Needs GH_TOKEN (actions: write, issues: write, contents: read) and GH_REPO.
set -euo pipefail

WORKFLOWS=(checks.yml auth.yml bridge.yml keycloak.yml browser.yml testrig.yml)
LABEL=nightly-dev
POLL_SEC=${NIGHTLY_POLL_SEC:-60}
WAIT_MIN=${NIGHTLY_WAIT_MIN:-150}

die() {
  echo "nightly-dev: $*" >&2
  exit 2
}

[[ $# -eq 2 ]] || die "usage: scripts/nightly-dev.sh <stops> <force>"
stops=$1
force=$2
[[ $stops == 5 || $stops == 50 ]] || die "stops is 5 or 50, not ${stops:0:20}"
[[ -n ${GH_REPO:-} ]] || die "GH_REPO is not set"
summary=${GITHUB_STEP_SUMMARY:-/dev/stdout}
work=${RUNNER_TEMP:-${TMPDIR:-/tmp}}/nightly-dev
mkdir -p "$work"
self="${GITHUB_SERVER_URL:-https://github.com}/$GH_REPO/actions/runs/${GITHUB_RUN_ID:-0}"
head=""

# Open the nightly-dev issue with $1 as its body, or comment on the open one.
report_failure() {
  local issue
  gh label create "$LABEL" --color B60205 \
    --description "The nightly run of the whole suite on dev failed (nightly-dev.yml)" --force >/dev/null
  issue=$(gh issue list --label "$LABEL" --state open --limit 1 --json number --jq '.[0].number // empty')
  if [[ -n $issue ]]; then
    gh issue comment "$issue" --body "$1"
  else
    gh issue create --label "$LABEL" --title "nightly dev: the suite failed on dev" --body "$1"
  fi
}

# A night that stops before its report (die, a gh error under set -e) still reaches the
# issue: the 👑 must not take a silent night for a green one.
reported=false
on_exit() {
  local rc=$?
  [[ $rc -eq 0 || $reported == true ]] && return
  reported=true
  report_failure "The nightly run on \`dev\` stopped before its report (exit $rc, head \`${head:0:7}\`): [the night's run]($self) has the log." || true
}
trap on_exit EXIT

# The newest run by dispatch of $1 on dev at head $2 that was not cancelled, as its id;
# for testrig.yml only one whose run name says $stops stops.
run_at_head() {
  local title=""
  [[ $1 == testrig.yml ]] && title="testrig full run, $stops stops"
  gh run list --workflow "$1" --branch dev --event workflow_dispatch --limit 20 \
    --json databaseId,headSha,conclusion,displayTitle \
    --jq "[.[] | select(.headSha == \"$2\" and .conclusion != \"cancelled\"
                 and (\"$title\" == \"\" or .displayTitle == \"$title\"))][0].databaseId // empty"
}

# The newest run by dispatch of $1 on dev, at any head, as its id (0 if none).
newest_dispatch() {
  gh run list --workflow "$1" --branch dev --event workflow_dispatch --limit 1 \
    --json databaseId --jq '.[0].databaseId // 0'
}

head=$(gh api "repos/$GH_REPO/commits/dev" --jq .sha)
echo "dev is at $head"

declare -A run=()
missing=()
for wf in "${WORKFLOWS[@]}"; do
  id=$(run_at_head "$wf" "$head")
  if [[ -n $id && $force != true ]]; then
    run[$wf]=$id
  else
    missing+=("$wf")
  fi
done

if [[ ${#missing[@]} -eq 0 ]]; then
  echo "every workflow already ran on dev at ${head:0:7}: dev has not moved, nothing to do"
  echo "dev has not moved since its last run (\`${head:0:7}\`): nothing ran." >> "$summary"
  exit 0
fi

# Start the missing ones, each after noting the newest dispatch before it: the run it
# starts is the first newer one. Should dev move in between, that run is at its own
# head, which the report names.
for wf in "${missing[@]}"; do
  before=$(newest_dispatch "$wf")
  args=()
  [[ $wf == testrig.yml ]] && args=(-f "stops=$stops")
  gh workflow run "$wf" --ref dev "${args[@]}"
  echo "started $wf on dev"
  id=0
  for _ in $(seq 1 30); do
    id=$(newest_dispatch "$wf")
    [[ $id -gt $before ]] && break
    sleep 5
  done
  [[ $id -gt $before ]] || die "the run of $wf did not show up"
  run[$wf]=$id
  sha=$(gh run view "$id" --json headSha --jq .headSha)
  [[ $sha == "$head" ]] || echo "$wf runs at ${sha:0:7}: dev moved since ${head:0:7}"
done

# Wait for all six.
deadline=$((SECONDS + WAIT_MIN * 60))
while :; do
  open=0
  for wf in "${WORKFLOWS[@]}"; do
    status=$(gh run view "${run[$wf]}" --json status --jq .status)
    [[ $status == completed ]] || open=$((open + 1))
  done
  [[ $open -eq 0 ]] && break
  ((SECONDS < deadline)) || break
  sleep "$POLL_SEC"
done

failed=()
{
  echo "## The whole suite on dev"
  echo
  echo "| workflow | head | result |"
  echo "|---|---|---|"
} >> "$summary"
for wf in "${WORKFLOWS[@]}"; do
  read -r sha conclusion url < <(gh run view "${run[$wf]}" --json headSha,conclusion,url \
    --jq '"\(.headSha) \(if .conclusion == "" then "unfinished" else .conclusion end) \(.url)"')
  echo "| [$wf]($url) | \`${sha:0:7}\` | $conclusion |" >> "$summary"
  [[ $conclusion == success ]] || failed+=("[$wf]($url) ($conclusion, \`${sha:0:7}\`)")
done

# testrig's numbers: the tables its full run wrote, from its artifact.
if gh run download "${run[testrig.yml]}" --name full-nats-results --dir "$work/testrig" 2>/dev/null; then
  for f in delivery told-gone coord; do
    [[ -f $work/testrig/$f.txt ]] || continue
    { echo; echo "### testrig: $f"; echo '```'; cat "$work/testrig/$f.txt"; echo '```'; } >> "$summary"
  done
else
  echo "testrig's artifact full-nats-results is missing: its run page has what it wrote" >> "$summary"
fi

if [[ ${#failed[@]} -eq 0 ]]; then
  echo "all six green on dev at ${head:0:7}"
  issue=$(gh issue list --label "$LABEL" --state open --limit 1 --json number --jq '.[0].number // empty')
  if [[ -n $issue ]]; then
    gh issue comment "$issue" --body "Green again on \`dev\` at \`${head:0:7}\` ([the night's run]($self))."
    gh issue close "$issue"
  fi
  exit 0
fi

body=$(
  echo "The nightly run of the whole suite on \`dev\` failed at \`${head:0:7}\` ([the night's run]($self)):"
  echo
  printf -- '- %s\n' "${failed[@]}"
  echo
  echo "The coordinator sends each failure to its PR's author (ADR-039 point 5)."
)
reported=true
report_failure "$body"
exit 1
