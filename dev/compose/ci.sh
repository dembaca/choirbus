#!/usr/bin/env bash
# The compose smoke test's parts, one per GitHub Actions runner (#1810, the last piece): the stack up, the
# part's rows, the stack thrown away again, and the counts into the run's summary. The `compose` job of
# .github/workflows/testrig.yml calls it once per part; what may change stands here, not there.
#
#   ./ci.sh plain-a              # rows 1-12: what a person checks in the lab, first third, no profile
#   ./ci.sh plain-b              # rows 15, 16, 18, 19, 20 and 25: the same, second third
#   ./ci.sh plain-c              # row 17 alone: its own waits run into the quarters of an hour
#   ./ci.sh long                 # rows 22, 23, 24 and 26: the ones that take minutes each
#   ./ci.sh quickstart           # rows 13, 14 and 21: the quick start profile, its own stack
#   ./ci.sh scripted            # the testrig's scripted rows on the stack (#1810: the same lab, real services)
#   ./ci.sh browser-alone        # the browser part of that name: browser/run.sh takes its own stack up and down
#   ./ci.sh browser-quickstart   # the same on the quick start profile
#
# Only on a GitHub Actions runner: it seeds and throws away the default stack of dev/compose, which on a machine
# would be somebody's own. Locally, run ./smoke.sh against the stack you have.
#
# The job log is public, as in browser/run.sh: what the stack, the seed and the rows say goes to a file, and
# browser/logcheck.py prints that file or withholds it; only this script's own lines go to the log directly.
# The summary takes two forms and nothing else, since neither can hold a secret: the counts of a run
# ("N passed, M failed, ...") and a row's "MEASURE <name> <n> of <m>".
set -euo pipefail

if [ "${GITHUB_ACTIONS:-}" != true ]; then
    echo "dev/compose/ci.sh runs only on a GitHub Actions runner (README.md, 'CI'): locally ./smoke.sh instead" >&2
    exit 2
fi

PART=${1:-}
case $PART in
    plain-a | plain-b | plain-c | long | quickstart | scripted | browser-alone | browser-quickstart) ;;
    *)
        echo "ci.sh takes a part: plain-a, plain-b, plain-c, long, quickstart, scripted, browser-alone, browser-quickstart (got '${PART:-}')" >&2
        exit 2
        ;;
esac

cd "$(dirname "$0")"
COMPOSE=$PWD
REPO=$(cd ../.. && pwd)
SERVICES=(keycloak nats authd console loopback bridge gateway mattermost mm-db)
LOGS=$(mktemp -d "${RUNNER_TEMP:-/tmp}/compose-ci.XXXXXX")
SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}
START=$SECONDS

say() { printf '== %s\n' "$*"; }
# show <what> <file> [--tail n]: the file, or that it was withheld; never a reason to stop
show() { python3 "$COMPOSE/browser/logcheck.py" "$COMPOSE" "$@" || true; }
# summary <line>: one line of the run's summary
summary() { printf '%s\n' "$1" >> "$SUMMARY"; }
# measures <log>: a row's measures, only in the shape a row promises - anything else a log carries is dropped
measures() {
    sed -nE 's/^[[:space:]]*(MEASURE [a-z0-9_]+ [0-9]+ of [0-9]+)$/\1/p' "$1" | while read -r measure; do
        summary "  - $measure"
    done
}

# A browser part runs a script that seeds and throws away its own stack, with its own limits and its own log
# checks (browser/run.sh, the parts of tmzu's reorder): nothing of the stack is this script's there.
if [ "$PART" = browser-alone ] || [ "$PART" = browser-quickstart ]; then
    # Until browser/run.sh takes a part - it names the three in its own reorder, tmzu's commit - it knows no
    # argument at all and would run its whole default suite under either name. A part it does not name is
    # skipped with a line, in the log and in the summary, rather than run as something it is not. The name has
    # to stand where a case's label stands (`browser-alone)` or `browser-alone|...`), not in a comment: a mere
    # mention must not make the whole default suite run under a part's name (tmzu, n1:ai-agent-bus-dev:75853).
    if ! grep -qE '^[[:space:]]*[A-Za-z0-9_|-]*[[:space:]]*'"$PART"'[[:space:]]*[|)]' "$COMPOSE/browser/run.sh"; then
        say "browser part $PART: skipped, browser/run.sh names no part yet (its reorder is not in this branch)"
        summary "- **$PART** (browser): skipped, browser/run.sh takes no part yet"
        exit 0
    fi
    say "browser part $PART: browser/run.sh takes its stack up and down"
    # Its output stays live and goes to a file as well, so that the summary can take the measures it prints
    # (`MEASURE browser_tests <passed> of <total>`, tmzu's line) in the same two forms the smoke parts go by.
    rc=0
    "$COMPOSE/browser/run.sh" "$PART" 2>&1 | tee "$LOGS/browser" || rc=$?
    measures "$LOGS/browser"
    summary "- **$PART** (browser): exit $rc, $((SECONDS - START)) s"
    say "browser part $PART: exit $rc, $((SECONDS - START)) s"
    exit "$rc"
fi

# The rows of each part, and its seed: one place, so a row cannot drift between the parts. Row 6 is not listed -
# gone since 0.118.0, and smoke.py skips it - and rows 13, 14 and 21 are the quick start profile's alone, since a
# stack is seeded under one profile for good (seed.sh).
# A mounted file keeps its owner and mode on Linux: seed.sh writes secrets/ as 0600 of the runner's user, and the
# three services' own user cannot read that - Docker Desktop hides it, so the stack has never failed on a Mac. The
# same file the browser test lays over the stack runs those three as the runner's user (browser/run.sh:26-28);
# opening the files instead is no way, since the bridge refuses a signing key that others can read or own.
export BROWSER_RUN_AS
BROWSER_RUN_AS="$(id -u):$(id -g)"
case $PART in
    quickstart) export COMPOSE_FILE=compose.yml:compose.quickstart.yml:browser/compose.runner.yml ;;
    *) export COMPOSE_FILE=compose.yml:browser/compose.runner.yml ;;
esac
# The job log is public: a failed check keeps its row and its words and drops the detail, which is a tail of the
# server's own log or an object a row was given - the file of the run that a check prints back is what withheld the
# whole rows log of every part (smoke_common._detail).
export CB_SMOKE_NO_DETAIL=1
# The run's own record of its checks: the row, the check's place in it and ok or not, one line each. It is what names
# a red check when the log itself stays withheld, and it holds numbers and a boolean and no text at all.
export CB_SMOKE_RESULTS="$LOGS/results"

case $PART in
    plain-a | plain-b | plain-c)
        # Row 6 is in the list and skips itself (gone since 0.118.0): without it this part's summary says "0 not
        # run" where ./smoke.sh says "1 not run", and the parts' union is then exactly 1 to 26.
        # The rows are in three parts, not one with a higher limit: 30 minutes went by inside row 17 (run
        # 53026140029), and with the record's row lines the split is measured now - plain-a 248 s for rows 1 to 12,
        # rows 15 and 16 in 14 s, and row 17 alone past 20 minutes because it waits up to 16 minutes per grant
        # (GRANT_SEC 300 s, LOSS_SEC 960 s in smoke_rows_console.py).
        case $PART in
            plain-a) ROWS=(1 2 3 4 5 6 7 8 9 10 11 12) ;;
            plain-b) ROWS=(15 16 18 19 20 25) ;;
            plain-c) ROWS=(17) ;;
        esac
        SEED=--up
        ;;
    long)
        ROWS=(22 23 24 26)
        SEED=--up
        ;;
    quickstart)
        ROWS=(13 14 21)
        SEED=--quickstart
        ;;
    scripted)
        ROWS=()  # its rows are the testrig's, run below; the seed is the plain stack
        SEED=--up
        ;;
esac

# The limits are guesses, and stand beside the phase they bound: only a few rows have a measured time (24 about
# 22 min, 26 about 10), a warm seed.sh --up was 39 s and a cold runner adds the first pull and the three builds: a
# seeded stack takes 161 to 220 s on a runner of today. The plain rows are three parts of 20, 20 and 40 minutes, the
# last one row 17 alone, whose waits go into the quarters of an hour by their own numbers.
# Each part's sum stays below the job's 90 minutes (.github/workflows/testrig.yml), so that this script and not
# GitHub ends a run that hangs - only then its logs are shown.
case $PART in
    plain-a) SEED_LIMIT=12 ROWS_LIMIT=20 ;;
    plain-b) SEED_LIMIT=12 ROWS_LIMIT=20 ;;
    plain-c) SEED_LIMIT=12 ROWS_LIMIT=40 ;;
    long) SEED_LIMIT=10 ROWS_LIMIT=60 ;;
    quickstart) SEED_LIMIT=12 ROWS_LIMIT=30 ;;
    scripted) SEED_LIMIT=12 ROWS_LIMIT=30 ;;
esac
DOWN_LIMIT=3

# phase <name> <minutes> <log> <command…>: the command within its time, its output in the log file, the time it took
phase() {
    local name=$1 minutes=$2 log=$LOGS/$3 from=$SECONDS rc=0
    shift 3
    say "$name ..."
    timeout --kill-after=20s "${minutes}m" "$@" > "$log" 2>&1 < /dev/null || rc=$?
    case $rc in
        0) say "$name: $((SECONDS - from)) s" ;;
        124 | 137) say "$name: STOPPED after its limit of $minutes min" ;;
        *) say "$name: FAILED (exit $rc) after $((SECONDS - from)) s" ;;
    esac
    return "$rc"
}

service_logs() {
    local s
    timeout 10s docker compose ps -a --format '{{.Service}}: {{.State}}, exit code {{.ExitCode}}' 2> /dev/null || true
    for s in "${SERVICES[@]}"; do
        timeout 10s docker compose logs --no-color --no-log-prefix "$s" > "$LOGS/service-$s" 2>&1 < /dev/null || true
        # a few fields of its lines and never their free text, whichever service it is
        python3 "$COMPOSE/browser/logfields.py" "$s" "$LOGS/service-$s" "$LOGS/fields-$s" 2> /dev/null &&
            show "log of $s, only time, level and event" "$LOGS/fields-$s" --tail 80 ||
            say "log of $s: withheld, its fields could not be read"
    done
}

# seedlines <log>: the seed's own steps on a failure - it marks them with "== ", and a build's words, which are
# full of digests, are left out: logcheck.py withholds a whole file that carries one, so the step that stopped
# would vanish with them. The steps alone still go through logcheck.py, which fails closed as ever.
seedlines() {
    grep -E '^== ' "$1" | tail -n 40 > "$LOGS/seed-steps"
    show "seed.sh, its own steps" "$LOGS/seed-steps" --tail 40
}

# The counts of a smoke run and the measures its rows printed, from the raw log - only these two forms, which
# hold no secret. A run that stopped before its last line shows no counts, and that is that.
# scriptedcounts <log>: a pytest run's own counts in the summary's counts line. pytest prints what it ran last,
# and only numbers go in - the line holds no text of a row's.
scriptedcounts() {
    local log=$1
    n() { grep -Eo "[0-9]+ $1" "$log" | tail -n 1 | grep -Eo '[0-9]+' || true; }
    summary "- **scripted**: $(n passed | sed 's/^$/0/') passed, $(n failed | sed 's/^$/0/') failed, 0 known failures, $(n skipped | sed 's/^$/0/') not run"
}

counts() {
    local log=$1 line
    line=$(grep -Eo '[0-9]+ passed, [0-9]+ failed, [0-9]+ known failures, [0-9]+ not run' "$log" | tail -n 1 || true)
    if [ -n "$line" ]; then
        summary "- **$PART**: $line"
    else
        summary "- **$PART**: no counts, the run did not reach its last line"
    fi
    measures "$log"
}

# results <file>: the run's own record of its checks, printed whatever the log holds. Each line is read as JSON and
# kept only when its row and place are whole numbers and its verdict is true or false: of a line that is anything
# else, nothing is printed, so no text of a row can reach the job log through this file.
results() {
    python3 - "$1" <<'PY' 2> /dev/null || true
import json
import sys

try:
    lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
except OSError:
    sys.exit(0)
checks = reds = 0
for line in lines:
    try:
        one = json.loads(line)
    except ValueError:
        continue
    if not isinstance(one, dict):
        continue
    row = one.get("row")
    if not isinstance(row, int):
        continue
    if isinstance(one.get("check"), int) and isinstance(one.get("ok"), bool):
        checks += 1
        reds += not one["ok"]
        print(f"   {'ok' if one['ok'] else 'RED'} row {row} check {one['check']}")
    elif isinstance(one.get("at"), int) and isinstance(one.get("start"), bool):
        print(f"   {'start' if one['start'] else 'end'} row {row} at {one['at']} s")
print(f"== checks: {checks} recorded, {reds} red")
PY
}

# secretshape: what stands in secrets/, by name, size and mode - never a byte of a value. A withheld log names the
# file its match came from; when that file is not the one to blame, this shows the rest of the folder. Two levels:
# the run's own homes live under the temporary directory, not here.
secretshape() {
    say "secrets/: name, size, mode (never a value)"
    find "$COMPOSE/secrets" -maxdepth 2 -type f -printf '%P %s %m\n' 2>/dev/null | sort |
        while read -r name size mode; do
            say "  $name $size $mode"
        done
}

STACK=0
finish() {
    local rc=$?
    trap - EXIT
    set +e
    if [ "$STACK" = 1 ]; then
        # the logs before the stack goes: the check needs its secrets/
        if [ "$rc" != 0 ]; then
            service_logs
            secretshape
        fi
        phase "stack down" "$DOWN_LIMIT" down "$COMPOSE/seed.sh" --down
    fi
    rm -rf "$LOGS"
    summary "- **$PART**: exit $rc, $((SECONDS - START)) s"
    say "part $PART: exit $rc, $((SECONDS - START)) s"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# seed.sh builds nk and authd, and needs uv for the MCP server's environment (the job installs both).
STACK=1
phase "stack up ($PART)" "$SEED_LIMIT" seed "$COMPOSE/seed.sh" "$SEED" ||
    { rc=$?; seedlines "$LOGS/seed"; show "seed.sh" "$LOGS/seed" --tail 80; exit "$rc"; }

say "memory with the stack up"
free -m || true
docker stats --no-stream --format '{{.Name}}: {{.MemUsage}}' || true

if [ "$PART" = scripted ]; then
    # The testrig's rows, not smoke.sh's: they take the stack as their lab (CB_STACK_LAB=1, dev/compose/stack_lab.py)
    # and bring their own nats-server only when it is no stack. Their results go through logcheck.py as the rows do.
    rc=0
    # The interpreter is the MCP server's own environment, as it is for the smoke rows (smoke.sh:13-16):
    # smoke_common imports the mcp SDK and approve.py beside it, and each agent is mcp/.venv/bin/choirbus-mcp,
    # which this sync makes. The testrig's own environment has neither (testrig/pyproject.toml) and serves the
    # rows on a laptop, where CB_STACK_LAB is not set. Its src goes on the path for bus_testrig, dev/compose for
    # smoke_common and approve.
    phase "mcp env" 6 mcpenv uv sync --locked --directory "$REPO/mcp" || {
        rc=$?
        show "uv sync, the MCP server's environment" "$LOGS/mcpenv" --tail 40
        exit "$rc"
    }
    # Only the rows that take their lab as an argument run here: the others bring a lab of their own.
    # `--tb=short`: a long traceback prints a frame's arguments, and `approve()` hands the login's link and
    # code to `subprocess.run` as arguments (jm53, n1:ai-agent-bus-dev:76399). `--assert=plain`: a rewritten
    # assertion prints the values it compared, and this log is public (7dw7, n1:ai-agent-bus-dev:76412).
    # `-s`: the row's `STEP` lines are its measures, and pytest would show them only with a failure - the
    # question "why ten seconds" is asked of a run that passes (7dw7, n1:ai-agent-bus-dev:77038).
    phase "rows scripted" "$ROWS_LIMIT" rows \
        env CB_STACK_LAB=1 PYTHONPATH="$COMPOSE:$REPO/testrig/src" \
        uv run --directory "$REPO/mcp" --no-sync python -m pytest -q -s --tb=short --assert=plain \
        "$REPO/testrig/tests/test_scripted_agent.py" -k first_seconds || rc=$?
    scriptedcounts "$LOGS/rows"
    show "scripted rows, part $PART" "$LOGS/rows" --tail 120
    exit "$rc"
fi

rc=0
phase "rows $PART" "$ROWS_LIMIT" rows "$COMPOSE/smoke.sh" "${ROWS[@]}" || rc=$?
counts "$LOGS/rows"
results "$CB_SMOKE_RESULTS"
show "smoke, part $PART" "$LOGS/rows"
exit "$rc"
