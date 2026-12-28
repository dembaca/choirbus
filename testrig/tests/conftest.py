"""What every test module here shares: the bus tests' skip, and the probe cache.

`CB_TESTRIG_REQUIRE_BUS=1` turns the bus tests' skip into a failure, and CI
sets it (review point 1): a workflow that ran the tests before `uv sync` skipped
all eight bus tests and reported green, and nothing said the module was
unchecked. The run is refused once, at collection, with the sentence that names
the missing sync — thirteen tracebacks would say the same thing worse.

A skip is still right locally, where the echo run is the proof the harness works
without the bus.

`forget_interpreter` runs around every test because the probe's verdict is
cached for the process: a test that points the probe at another interpreter
would otherwise inherit a previous test's answer.
"""

from __future__ import annotations

import os
import re
from typing import Any

import pytest

from bus_testrig.bus import forget_interpreter, interpreter


@pytest.fixture(autouse=True)
def _forget_probed_interpreter():
    forget_interpreter()
    yield
    forget_interpreter()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "bus: starts the real MCP server, so it needs `uv sync --directory mcp`")
    # Every connection here is loopback. An ambient HTTP(S)_PROXY would send it
    # to a proxy host that does not exist, and both `httpx` (trust_env) and
    # `websockets` (proxy=True) honour those variables by default: on a machine
    # that sets one, 25 of 29 tests in test_gateway_and_stub.py failed here with
    # `Connect call failed ('127.0.0.1', 9)`. Cleared once for the session
    # rather than at twenty call sites, so a new test cannot forget it.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(name, None)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """A skip is a failed job where the bus is required (review point 1)."""
    if os.environ.get("CB_TESTRIG_REQUIRE_BUS") != "1":
        return
    if not any(item.get_closest_marker("bus") for item in items):
        return
    try:
        interpreter()
    except RuntimeError as exc:
        pytest.exit(f"CB_TESTRIG_REQUIRE_BUS=1 and the bus cannot be imported: {exc}",
                    returncode=1)


_RUN = re.compile(r"-run\d+(?=\]$)")


def pytest_terminal_summary(terminalreporter: Any) -> None:
    """LAB_REPEAT's tally (lab Test 8c in test_scripted_agent.py): per variant of a row repeated
    as `...-run<n>]`, how many runs passed and failed, and each failure's message in short."""
    if not os.environ.get("LAB_REPEAT"):
        return
    tally: dict[str, dict[str, int]] = {}
    why: dict[str, list[str]] = {}
    for outcome in ("passed", "failed", "error", "skipped"):
        for rep in terminalreporter.stats.get(outcome, []):
            nodeid = getattr(rep, "nodeid", "")
            if not _RUN.search(nodeid) or (outcome == "passed" and rep.when != "call"):
                continue
            variant = _RUN.sub("", nodeid[nodeid.index("["):])  # the parameters but the run
            tally.setdefault(variant, {}).setdefault(outcome, 0)
            tally[variant][outcome] += 1
            if outcome in ("failed", "error"):
                crash = getattr(getattr(rep, "longrepr", None), "reprcrash", None)
                message = str(getattr(crash, "message", "") or rep.longreprtext.strip()).strip()
                why.setdefault(variant, []).append((message.splitlines() or [""])[0][:200])
    if not tally:
        return
    terminalreporter.section("LAB_REPEAT tally")
    for variant in sorted(tally):
        counts = ", ".join(f"{k} {v}" for k, v in sorted(tally[variant].items()))
        terminalreporter.write_line(f"{variant}: {counts}")
        for message in why.get(variant, []):
            terminalreporter.write_line(f"    {message}")
