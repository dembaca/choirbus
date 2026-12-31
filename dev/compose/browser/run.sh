#!/usr/bin/env bash
# The browser test of the operator console (#1810), whole: tools, a fresh stack, the test, the stack thrown away.
# .github/workflows/browser.yml calls it and uploads screenshots/*.png; what may change stands here, not there.
#
#   ./run.sh                    # the tests that share one stack
#   ./run.sh browser-alone      # the ones that need the stack to themselves: the ninth login, the bus's outage
#
# dev/compose/ci.sh calls it by that name, one part per runner; a part brings its own stack up and takes it down. The
# quick start profile's part comes with its test, and until then ci.sh skips it, since this script names no part of
# that name.
#
# Only on a GitHub Actions runner: it seeds and throws away the default stack of dev/compose, and a browser does
# not start in the sandboxes agents run in (README.md).
#
# The job log is public. What a tool says once there are secrets goes to a file, and logcheck.py prints that file
# or withholds it; only this script's own lines go to the log directly.
set -euo pipefail

if [ "${GITHUB_ACTIONS:-}" != true ]; then
    echo "browser/run.sh runs only on a GitHub Actions runner (README.md)" >&2
    exit 2
fi

PART=${1:-}
case $PART in
    "" | browser-alone) ;;
    *)
        echo "browser/run.sh takes no part or browser-alone (got '$PART')" >&2
        exit 2
        ;;
esac

cd "$(dirname "$0")"
HERE=$PWD
COMPOSE=$(dirname "$HERE")
REPO=$(cd ../../.. && pwd)
PLAYWRIGHT=playwright==1.66.1
SERVICES=(keycloak nats authd console loopback bridge gateway mattermost mm-db)

LOGS=$(mktemp -d "${RUNNER_TEMP:-/tmp}/browser-logs.XXXXXX")
unset DEBUG PWDEBUG        # Playwright's debug log quotes what is typed
export COMPOSE_FILE=compose.yml:browser/compose.runner.yml
BROWSER_RUN_AS="$(id -u):$(id -g)"
export BROWSER_RUN_AS

say() { printf '== %s\n' "$*"; }
# show <what> <file> [--tail n]: the file, or that it was withheld; never a reason to stop
show() { python3 "$HERE/logcheck.py" "$COMPOSE" "$@" || true; }
# the MCP package's environment, which smoke_common needs, with Playwright
TOOLS=(uv run --quiet --directory "$REPO/mcp" --locked --with "$PLAYWRIGHT")

# The limits (install 3 + stack up 5 + tests 19 + stack down 1 = 28 minutes) stay below the job's 30, so that the script
# and not GitHub ends a run that hangs: only then its logs are shown. The 2 minutes left are for the checkout and the
# tools before it (20 s), the logs of a failure and the upload. Runs of 2026-12-31: install 5 to 7 s, stack up about 170 to
# 225 s, stack down 10 to 12 s.
# phase <name> <minutes> <log> <command…>: the command within its time, its output in the log file, the time it took
phase() {
    local name=$1 minutes=$2 log=$LOGS/$3 from=$SECONDS rc=0
    shift 3
    say "$name …"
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
    cd "$COMPOSE" || return   # COMPOSE_FILE and .env are read from there
    timeout 10s docker compose ps -a --format '{{.Service}}: {{.State}}, exit code {{.ExitCode}}' 2> /dev/null
    for s in "${SERVICES[@]}"; do
        timeout 10s docker compose logs --no-color --no-log-prefix "$s" > "$LOGS/service-$s" 2>&1 < /dev/null
        # a few fields of its lines and never their free text, whichever service it is
        python3 "$HERE/logfields.py" "$s" "$LOGS/service-$s" "$LOGS/fields-$s" 2> /dev/null &&
            show "log of $s, only time, level and event" "$LOGS/fields-$s" --tail 80 ||
            say "log of $s: withheld, its fields could not be read"
    done
}

STACK=0
finish() {
    local rc=$?
    trap - EXIT
    set +e
    if [ "$STACK" = 1 ]; then
        # the logs before the stack goes: the check needs its secrets/
        [ "$rc" = 0 ] || service_logs
        phase "stack down" 1 down "$COMPOSE/seed.sh" --down
    fi
    rm -rf "$LOGS"
    say "all of it: $SECONDS s, exit $rc"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

rm -rf "$HERE/screenshots"

# Before the stack there is no secret: this log is shown as it is.
phase "browser install" 3 install "$HERE/install.sh" "${TOOLS[@]}" ||
    { rc=$?; tail -n 80 "$LOGS/install"; exit "$rc"; }

STACK=1
phase "stack up" 5 seed "$COMPOSE/seed.sh" --up || { rc=$?; show "seed.sh" "$LOGS/seed" --tail 80; exit "$rc"; }

say "memory with the stack up"
free -m
docker stats --no-stream --format '{{.Name}}: {{.MemUsage}}' || true

# The files of each part, in one place. Without a part, the folder as before, less the files that have their own.
ALONE=("$HERE/browser_ninth_sign_in.py" "$HERE/browser_bus_restart.py")
# The part without a name: conftest.py's budget (ALL_SEC) is measured against this one (test_browser_watch.py).
TESTS_LIMIT=19
case $PART in
    browser-alone)
        SELECT=("${ALONE[@]}")
        TESTS_LIMIT=8
        ;;
    "")
        SELECT=("$HERE")
        for own in "${ALONE[@]}"; do
            SELECT+=("--ignore=$own")
        done
        ;;
esac

rc=0
phase "tests" "$TESTS_LIMIT" tests "${TOOLS[@]}" pytest -c "$HERE/pytest.ini" --rootdir "$HERE" "${SELECT[@]}" || rc=$?
show "pytest" "$LOGS/tests"
# One line of counts for dev/compose/ci.sh's summary, in the shape it takes and with nothing before it, since that
# script reads the line as it stands. It is read here, in the script's own words: no log goes through a tool of its own,
# and only two numbers leave. A run that stopped before its last line says nothing.
python3 - "$LOGS/tests" <<'MEASURED' || true
import re
import sys

try:
    said = open(sys.argv[1], encoding="utf-8", errors="replace").read()
except OSError:
    raise SystemExit(0)
passed = re.findall(r"(\d+) passed", said)
collected = re.findall(r"collected (\d+) item", said)
if passed or collected:
    print(f"MEASURE browser_tests {passed[-1] if passed else 0} of {collected[-1] if collected else 0}")
MEASURED
exit "$rc"
