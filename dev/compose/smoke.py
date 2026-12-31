"""The smoke test's rows (docs/smoke-test.md, "Over NATS") against the local stack.

    ./smoke.sh            # every row
    ./smoke.sh 1 3        # only these rows

Real MCP servers of this checkout run as sessions do, over stdio, each with a
home directory of its own in a folder of the run under the temporary directory,
and a clean environment: nothing of the calling session's settings or state
reaches them. Their device login is
answered as alice by approve.py; people post through Mattermost's API.

Run by smoke.sh with mcp/.venv's Python (the MCP SDK). Each row prints PASS,
FAIL, KNOWN FAILURE (a check that ran and failed, whose issue is filed: counted apart, the
run stays green) or NOT RUN with the reason; any FAIL exits non-zero.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from smoke_common import HERE, RUN, SERVER, bad, crash, progress, results, say
from smoke_rows_login import row1, row2, row3, row5, row6, row11, row12
from smoke_rows_persondm import row26
from smoke_rows_posts import row4, row7, row8, row9, row18, row20
from smoke_rows_console import row10, row15, row16, row17
from smoke_rows_quickstart import row13, row14, row21
from smoke_rows_signed import row19, row22, row23
from smoke_rows_foreign import row24
from smoke_rows_wake import row25

ROWS: dict[str, Callable[[], Awaitable[None]]] = {
    "1": row1, "2": row2, "3": row3, "4": row4, "5": row5, "6": row6, "7": row7, "8": row8, "9": row9,
    "10": row10, "11": row11, "12": row12, "13": row13, "14": row14, "15": row15, "16": row16, "17": row17,
    "18": row18, "19": row19, "20": row20, "21": row21, "22": row22, "23": row23,
    "24": row24, "25": row25, "26": row26}


# The bridge waits up to 35 s after each start for the consumers of its earlier start to go
# (plan B, attestations, memberships, accounts), and carries no person's post onto NATS before:
# a row that starts sooner loses its first mention.
BRIDGE_SETTLE_SEC = 45


def bridge_age() -> float | None:
    """Seconds since the bridge container started, None when it is not found."""
    ids = subprocess.run(["docker", "compose", "ps", "-q", "bridge"], cwd=HERE, capture_output=True,
                         text=True, check=False).stdout.split()
    if not ids:
        return None
    started = subprocess.run(["docker", "inspect", "-f", "{{.State.StartedAt}}", ids[0]],
                             capture_output=True, text=True, check=False).stdout.strip()
    try:
        then = datetime.fromisoformat(re.sub(r"(\.\d{6})\d*Z$", r"\1+00:00", started))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - then).total_seconds()


async def settle_bridge() -> None:
    age = bridge_age()
    if age is not None and age < BRIDGE_SETTLE_SEC:
        say(f"the bridge started {age:.0f} s ago and takes people's posts onto NATS after about 35 s: "
            f"waiting {BRIDGE_SETTLE_SEC - age:.0f} s")
        await asyncio.sleep(BRIDGE_SETTLE_SEC - age)


async def main(which: list[str]) -> int:
    await settle_bridge()
    if not SERVER.exists():
        say(f"no MCP server at {SERVER}: run `uv sync --locked --directory mcp` first")
        return 2
    RUN.mkdir(parents=True, exist_ok=True)
    for key in which or list(ROWS):
        # on a public runner the row says when it starts and how long it took: a part that is stopped at its limit
        # then names the row it died in, which no check has printed yet
        progress(key, "start")
        from_ = time.monotonic()
        try:
            await ROWS[key]()
        except Exception as exc:  # noqa: BLE001 - a row's crash is that row's failure
            bad(key, crash(exc))
        finally:
            progress(key, f"{time.monotonic() - from_:.0f} s")
    passed = sum(1 for r in results if r[1] == "PASS")
    failed = [r for r in results if r[1] == "FAIL"]
    notrun = [r for r in results if r[1] == "NOT RUN"]
    knownf = [r for r in results if r[1] == "KNOWN"]
    for r in knownf:
        say(f"known failure, row {r[0]}: {r[2]}")
    say(f"\n{passed} passed, {len(failed)} failed, {len(knownf)} known failures, {len(notrun)} not run")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
