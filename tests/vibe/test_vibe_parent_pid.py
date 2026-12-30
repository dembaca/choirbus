"""Proof for #532: a hook and the plugin's MCP server see the same parent, Vibe's process.

Two Vibe sessions in one project folder can only be told apart if the plugin can name the process
a hook, a shell and the MCP server belong to. This file proves whether that holds in a real
`vibe -p` run, against a fake model and a stand-in MCP server, with nothing of the person's
read: `uv run --directory mcp pytest ../tests/vibe/test_vibe_parent_pid.py -s` prints what it saw.

What it does not cover: `/clear`, `/resume` and `/fork` are TUI-only (headless `-p` passes them to the
model as text). `/clear` was driven under a pty in the session that proved this: four turns, one parent,
the session id changed. A fork was driven over the app server's own JSON-RPC: see
`test_vibe_two_sessions.py` and the fork guard in `mcp/tests/test_vibe_turn_end.py`.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from test_vibe_e2e import VIBE, World, program, text, world

MCP = Path(__file__).with_name("parent_mcp.py")

#: Records the process a hook runs under. `exec sh` makes the script the shell Vibe started;
#: a plain `sh` puts a wrapper shell between the two.
HOOK = """\
#!/bin/sh
printf '{{"seen":"hook-{label}","pid":%s,"ppid":%s}}\\n' "$$" "$PPID" >> "{log}"
"""

SERVER = """\
#!/bin/sh
exec "{python}" -I "{mcp}" "{messages}" "{parents}" {die_after}
"""

HOOKS = """\
[[hooks]]
name = "probe-plain"
type = "pre_agent"
command = '''sh {plain}'''
timeout = 10.0

[[hooks]]
name = "probe-exec"
type = "pre_agent"
command = '''exec sh {exec}'''
timeout = 10.0
"""

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")


def _stand_in(w: World, die_after: int) -> None:
    """The plugin's server replaced by one that writes down the process it was started from."""
    plugin = w.project / ".vibe/plugins/choirbus-vibe"
    (plugin / "server.sh").write_text(SERVER.format(
        python=sys.executable, mcp=MCP, messages=w.top / "mcp.jsonl", parents=w.top / "parents.jsonl",
        die_after=die_after))
    (plugin / "server.sh").chmod(0o755)


def _hooks(w: World) -> None:
    for label in ("plain", "exec"):
        script = w.top / f"hook-{label}.sh"
        script.write_text(HOOK.format(label=label, log=w.top / "parents.jsonl"))
        script.chmod(0o755)
    (w.project / ".vibe").mkdir(exist_ok=True)
    (w.project / ".vibe/hooks.toml").write_text(HOOKS.format(plain=w.top / "hook-plain.sh",
                                                             exec=w.top / "hook-exec.sh"))


def _records(w: World) -> list[dict[str, object]]:
    path = w.top / "parents.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture(scope="module")
def run() -> Iterator[dict[str, object]]:
    """One Vibe run: two bus calls, the stand-in server ending after the first of them."""
    with world() as w:
        _stand_in(w, die_after=1)
        _hooks(w)
        seen: dict[str, object] = {"vibe_pid": []}
        real = subprocess.Popen

        def watched(command, *args, **kwargs):  # type: ignore[no-untyped-def]
            process = real(command, *args, **kwargs)
            if str(command[0]) == str(VIBE):
                seen["vibe_pid"] = [process.pid]
            return process

        subprocess.Popen = watched  # type: ignore[assignment]
        try:
            result = w.run([program("return " + 'await tools.mcp_choirbus_vibe.bus_info({})'),
                            program("return " + 'await tools.mcp_choirbus_vibe.bus_info({})'),
                            text("done")])
        finally:
            subprocess.Popen = real  # type: ignore[assignment]
        seen["status"] = result.status
        seen["records"] = _records(w)
        yield seen


def test_the_run_went_through(run: dict[str, object]) -> None:
    assert run["status"] == 0, run


def test_the_server_was_started_more_than_once(run: dict[str, object]) -> None:
    """The stand-in ends after its first tool call, so Vibe starts it again on the next one."""
    assert len([r for r in run["records"] if r["seen"] == "server"]) >= 2, run


def test_hook_and_server_share_one_parent(run: dict[str, object]) -> None:
    """The whole point: `$PPID` in server.sh and in a hook name one process, across restarts."""
    records = run["records"]
    parents = {r["ppid"] for r in records if r["seen"] == "server"}
    execs = {r["ppid"] for r in records if r["seen"] == "hook-exec"}
    assert len(parents) == 1, parents
    assert execs == parents, (execs, parents)


def test_the_hook_shell_is_not_in_between(run: dict[str, object]) -> None:
    """`sh -c 'sh script'` execs the last command, so both shapes see the same parent.

    The `exec` in hooks.toml stays: it must not depend on that of a shell we do not own.
    """
    records = run["records"]
    parents = {r["ppid"] for r in records if r["seen"] == "server"}
    plains = {r["ppid"] for r in records if r["seen"] == "hook-plain"}
    assert plains == parents, (plains, parents)
