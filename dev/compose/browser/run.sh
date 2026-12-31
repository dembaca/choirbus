#!/usr/bin/env bash
# The browser test of the operator console (#1810), whole: tools, a fresh stack, the test, the stack thrown away.
# .github/workflows/browser.yml calls it and uploads screenshots/*.png; what may change stands here, not there.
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

cd "$(dirname "$0")"
HERE=$PWD
COMPOSE=$(dirname "$HERE")
REPO=$(cd ../../.. && pwd)
SERVICES=(keycloak nats authd console loopback bridge gateway mattermost mm-db)

LOGS=$(mktemp -d "${RUNNER_TEMP:-/tmp}/browser-logs.XXXXXX")
unset DEBUG PWDEBUG        # Playwright's debug log quotes what is typed
export COMPOSE_FILE=compose.yml:browser/compose.runner.yml
BROWSER_RUN_AS="$(id -u):$(id -g)"
export BROWSER_RUN_AS

say() { printf '== %s\n' "$*"; }
# show <what> <file> [--tail n]: the file, or that it was withheld; never a reason to stop
show() { python3 "$HERE/logcheck.py" "$COMPOSE" "$@" || true; }

# TEMPORARY, for one run: row 24 of the smoke test (row24.py) in the place of the browser tests. It takes about 22
# minutes (../README.md), so it gets what is left until ROW_ENDS seconds after this script's start: the job's 30
# minutes less its set-up (20 s), the logs of a failure and "stack down" (11 s so far).
# At 1650 run 52896621359 was stopped in the row's last case, and its job ended after 27:53.
ROW_ENDS=1730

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
        phase "stack down" 2 down "$COMPOSE/seed.sh" --down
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
phase "python environment" 2 install uv sync --locked --directory "$REPO/mcp" ||
    { rc=$?; tail -n 80 "$LOGS/install"; exit "$rc"; }

STACK=1
phase "stack up" 8 seed "$COMPOSE/seed.sh" --up || { rc=$?; show "seed.sh" "$LOGS/seed" --tail 80; exit "$rc"; }

say "memory with the stack up"
free -m
docker stats --no-stream --format '{{.Name}}: {{.MemUsage}}' || true

rc=0
mkdir "$LOGS/agents"
left=$(((ROW_ENDS - SECONDS) / 6))   # in tenths of a minute
phase "row 24" "$((left / 10)).$((left % 10))" row24 \
    "$REPO/mcp/.venv/bin/python" "$HERE/row24.py" "$LOGS/report" "$LOGS/agents" || rc=$?
# The report alone, never the row's own output: it holds no value by the way it is made (row24.py).
if [ -s "$LOGS/report" ]; then printf '%s\n' "$(< "$LOGS/report")"; else say "row 24 left no report"; fi
exit "$rc"
