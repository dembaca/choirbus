"""#532, the point of the issue: two Vibe sessions in one project folder, each on its own server.

Two `vibe -p` runs in one project at the same time, one HOME and one state folder. Each must
reach its own choirbus MCP server and never the other's: the stand-in server names its state
file after the Vibe process that started it and the folder it serves, as the real one does
(`vibe/server.sh`: `CB_VIBE_PID=$PPID`; `session_file.keyed_path`:
`endpoint-vibe-<folder key>-<pid>.env`), and a project hook records the process its own session
runs under and the file that number names.

    uv run --directory mcp pytest ../tests/vibe/test_vibe_two_sessions.py -s
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from test_vibe_e2e import CONFIG, VIBE, FakeModel, World, program, text

VIBE_DIR = Path(__file__).resolve().parents[2] / "vibe"
MCP = Path(__file__).with_name("parent_mcp.py")

SERVER = """\
#!/bin/sh
# As vibe/server.sh: the Vibe process is this script's parent, and the file is named after it
# and the folder the plugin serves, as turn_end.workspace reads the folder (#532).
pid="${CB_VIBE_PID:-$PPID}"
dir="${CB_WORKSPACE:-$(pwd -P)}"
key="$(printf '%s' "$dir" | { shasum 2>/dev/null || sha1sum; } | cut -c1-16)"
mkdir -p "$HOME/.local/state/choirbus"
printf 'CB_BUS_ENDPOINT=http://127.0.0.1:9\\nCB_BUS_KEY=key\\nCB_BUS_PID=%s\\n' "$$" \\
  > "$HOME/.local/state/choirbus/endpoint-vibe-$key-$pid.env"
printf '{"pid": %s, "ppid": %s}\\n' "$$" "$pid" >> "__LOG__"
exec "__PYTHON__" -I "__MCP__" "__MESSAGES__" "__PARENTS__"
"""

#: A hook of the plugin itself, as the production one is: the process its session runs under
#: (probe-lib.sh: CB_VIBE_PID=$PPID) and the state file that number and the folder name — the
#: folder hashed as probe-statusline.sh hashes it, so a hook and the server must find one name.
HOOK = """\
#!/bin/sh
set -eu
umask 077
. "${PLUGIN_ROOT}/hooks/probe-lib.sh"
payload="$(cat)"
state="${CB_PROBE_STATE_DIR:-$HOME/.local/state/choirbus}"
pid="${CB_VIBE_PID:-}"
session="$(json_field "$payload" session_id)"
dir=""
if [ -f "${PLUGIN_ROOT}/mcp.json" ]; then
  dir="$(sed -n 's/.*"CB_WORKSPACE"[[:space:]]*:[[:space:]]*"\\([^"]*\\)".*/\\1/p' "${PLUGIN_ROOT}/mcp.json")"
fi
[ -n "$dir" ] || dir="$(json_field "$payload" cwd)"
key="$(printf '%s' "$dir" | { shasum 2>/dev/null || sha1sum; } | cut -c1-16)"
if [ -f "$state/endpoint-vibe-$key-$pid.env" ]; then mine=true; else mine=false; fi
printf '{"pid": "%s", "key": "%s", "session": "%s", "mine": %s}\\n' "$pid" "$key" "$session" "$mine" >> "__LOG__"
"""

HOOKS_ENTRY = """\

[[hooks]]
name = "choirbus-vibe-probe-parent"
type = "pre_agent"
command = 'exec sh "$PLUGIN_ROOT/hooks/probe-parent.sh"'
timeout = 10.0
description = "The Vibe process this session runs under and the state file that number and the folder name (#532)"
"""

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")


class Two(World):
    """A world whose server and hook are keyed on the Vibe process and the folder (#532)."""

    def _copy_plugin(self) -> None:
        plugin = self.project / ".vibe/plugins/choirbus-vibe"
        shutil.copytree(VIBE_DIR, plugin)
        # The folder the plugin serves goes into mcp.json as the installer writes it: this
        # session's files are named after it and the Vibe process, and no pid is ever set here.
        config = json.loads((plugin / "mcp.json").read_text())
        config["mcpServers"]["choirbus-vibe"]["env"]["CB_WORKSPACE"] = str(self.project)
        (plugin / "mcp.json").write_text(json.dumps(config))
        (plugin / "server.sh").write_text(
            SERVER.replace("__LOG__", str(self.top / "servers.jsonl"))
            .replace("__PYTHON__", sys.executable)
            .replace("__MCP__", str(MCP))
            .replace("__MESSAGES__", str(self.top / "mcp.jsonl"))
            .replace("__PARENTS__", str(self.top / "parents.jsonl")))
        (plugin / "server.sh").chmod(0o755)
        hook = plugin / "hooks/probe-parent.sh"
        hook.write_text(HOOK.replace("__LOG__", str(self.top / "hooks.jsonl")))
        hook.chmod(0o755)
        manifest = plugin / "ai.mistral.vibe/hooks.toml"
        manifest.write_text(manifest.read_text() + HOOKS_ENTRY)


@contextlib.contextmanager
def two_sessions() -> Iterator[World]:
    top = Path(tempfile.mkdtemp(prefix="vibe-two-")).resolve()
    try:
        yield Two(top)
    finally:
        for folder, _, _ in os.walk(top):
            os.chmod(folder, stat.S_IRWXU)
        shutil.rmtree(top, ignore_errors=True)


def _start(w: World, url: str, name: str) -> subprocess.Popen[bytes]:
    env = w.env(url)
    env.pop("CB_VIBE_PID", None)  # the real derivation: server.sh takes its own parent
    return subprocess.Popen(
        [str(VIBE), "-p", "call the bus", "--trust", "--auto-approve", "--max-turns", "4",
         "--time-limit", "60", "--output", "json"],
        cwd=w.project, env=env, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=(w.top / f"{name}.err").open("w"))


@pytest.fixture(scope="module")
def run() -> Iterator[dict[str, object]]:
    with two_sessions() as w:
        with FakeModel({"main": [program("return " + 'await tools.mcp_choirbus_vibe.bus_info({})'),
                                 text("done")],
                        "child": [text("done")]}) as model:
            threading.Thread(target=model.serve_forever, daemon=True).start()
            (w.top / "vibe-home/config.toml").write_text(CONFIG.format(url=model.url))
            first, second = _start(w, model.url, "first"), _start(w, model.url, "second")
            codes = None
            try:
                codes = (first.wait(150), second.wait(150))
            finally:
                for process in (first, second):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
        time.sleep(0.5)
        def read(name: str) -> list[dict[str, object]]:
            path = w.top / name
            return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

        errors = "".join((w.top / name).read_text()[-800:] for name in ("first.err", "second.err")
                         if (w.top / name).exists())
        state = w.top / "home/.local/state/choirbus"
        yield {"codes": codes, "servers": read("servers.jsonl"), "hooks": read("hooks.jsonl"),
               "errors": errors, "folder": w.folder_key(),
               "files": sorted(p.name for p in state.glob("endpoint-vibe-*.env"))}


def test_both_sessions_ran(run: dict[str, object]) -> None:
    assert run["codes"] == (0, 0), (run["codes"], run["errors"])


def test_each_session_has_its_own_server_and_file(run: dict[str, object]) -> None:
    """Two Vibe processes, each with servers of its own, each with its own file."""
    servers, files, folder = run["servers"], run["files"], run["folder"]
    parents = {server["ppid"] for server in servers}
    assert len(parents) == 2, servers
    assert len({server["pid"] for server in servers}) == len(servers), servers
    assert files == sorted(f"endpoint-vibe-{folder}-{parent}.env" for parent in parents), (files, servers)


def test_each_sessions_hook_sees_its_own_file(run: dict[str, object]) -> None:
    """The hook of a session runs under that session's process (CB_VIBE_PID) and the file that
    number and the folder name exists for it — the two processes differ, so neither hook can
    read the other's."""
    hooks, servers = run["hooks"], run["servers"]
    assert hooks, "no hook ran"
    pids = {str(hook["pid"]) for hook in hooks}
    assert pids == {str(server["ppid"]) for server in servers}, (pids, servers)
    assert len(pids) == 2, hooks
    assert {str(hook["key"]) for hook in hooks} == {run["folder"]}, hooks
    for hook in hooks:
        assert hook["mine"] is True, hook
    assert len({hook["session"] for hook in hooks}) == 2, hooks
