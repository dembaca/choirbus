"""#532 follow-up: a command the Vibe shell tool runs reaching the bus through a cli/ script.

The Vibe tie is the pid of the Vibe app server: the plugin's hooks and its MCP server are its
children, so `$PPID` names the session (`vibe/hooks/probe-lib.sh`, `vibe/server.sh`, proved in
test_vibe_two_sessions.py). A command of Vibe's shell tool is a child of that same process only
when Vibe's shell is replaced by it — and `cli/choirbus-lib.sh` rests on the parent being that
process (`cb_vibe_pid`: `$CB_VIBE_PID`, which only a hook sets, else `$PPID` when `VIBE_SESSION`
is set, as Vibe sets it for every command it starts).

    uv run --directory mcp pytest ../tests/vibe/test_vibe_shell_tool.py -s

A real `vibe -p` run against a fake model, in a world like test_vibe_e2e.py's: a stand-in server
that writes this session's endpoint file as the real one does (named by the server's own code,
mcp/.../session_file.keyed_path, after the process that started it and the folder it serves), and
a project hook of the project's own that records the process it runs under — the number the
plugin's hooks see. The model then runs a script of ours through the shell tool three times, and
the script says what `cb_vibe_pid` answers for the shell it runs in, its own `$PPID`, and the
session file `cb_bus_file` resolves:

1. `sh <project>/who.sh` — one command, as a person would write it.
2. `cd <project> && sh <project>/who.sh` — how an agent often writes one command.
3. `exec sh <project>/who.sh` — the same as 1, with Vibe's shell replaced by the script.

Vibe starts every command of its shell tool as a python bootstrap on a pty that `os.execve`s the
login shell with `-c <command>` (mistralai/vibe/harness/sandbox_helpers/processes/posix.py,
_CHILD_BOOTSTRAP): the shell is the app server's child, and it runs the command as its own child.
So 1 and 2 see that shell in `$PPID` — a fresh process per command, never the app server — while
3, whose shell the script replaces, sees the app server itself. That is the whole difference, and
it is what the checks below hold:

- 3 answers the hook's number and resolves this session's file: the shell tool does reach the bus
  through a cli/ script, and the tie holds — when the command is exec'd.
- 1 and 2 answer a number that names no session: `cb_bus_file` exits 1 and the scripts say to run
  the command as `exec <script>` (cb_bus_explain). Never a wrong session — no silent wrong answer —
  but no session either. 1 is a plain command, which reads naturally and is what agents write, so
  its check is XFAIL(strict) as test_vibe_e2e.py does for a known gap of the plugin's: once Vibe
  runs a plain command as the app server's child, it turns XPASS(strict) and the mark comes off.

The shell tool is the harness's `file_system.bash`, the one a `run_typescript` program calls as
`tools.file_system.bash` (see SHELL_TOOL); a native tool call reaches the same process, so the
world's hook sees it either way.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from test_vibe_e2e import VIBE, Run, World, program, text

ROOT = Path(__file__).resolve().parents[2]
VIBE_DIR = ROOT / "vibe"
DUMMY = Path(__file__).with_name("dummy_mcp.py")
LIB = ROOT / "cli/choirbus-lib.sh"

#: The shell tool of a code-mode model: `file_system.bash` is the harness's own name for it
#: (`RuntimeBuiltinToolName` and `FILE_SYSTEM_BASH_TOOL_NAME` in
#: mistralai/vibe/harness/core/protocol.py), so a `run_typescript` program calls it as
#: `tools.file_system.bash`. Vibe's own `bash` tool (core/tools/builtins/bash.py) is the legacy
#: one-shot shell, which the same harness runs, so the command sees the same parent either way.
SHELL_TOOL = "tools.file_system.bash"

#: What the script prints, so a check reads it out of what the model was told.
LINE = re.compile(r"WHO cb_vibe_pid=(\S+) rc=(\d) ppid=(\d+) file=(\S+) frc=(\d)")

#: The command that runs in Vibe's shell tool, written into the project. cli/choirbus-lib.sh is a
#: bash file, so this one hands itself to bash — exec keeps $$ and $PPID, which are the point.
WHO = """\
#!/bin/sh
# What this shell believes its Vibe process is (cli/choirbus-lib.sh: cb_vibe_pid), its own $PPID,
# and the session's file that number names (cb_bus_file, as the scripts an agent runs find it).
[ "${1:-}" = "--bash" ] || exec bash "$0" --bash
. "__LIB__"
pid="$(cb_vibe_pid)"; rc=$?
name="$(cb_bus_file 2>/dev/null)"; frc=$?
if [ -n "$name" ]; then name="${name##*/}"; else name=none; fi
printf 'WHO cb_vibe_pid=%s rc=%s ppid=%s file=%s frc=%s\\n' \\
  "${pid:-none}" "$rc" "$PPID" "$name" "$frc"
"""

#: A project hook: the process this session's hooks run under, as vibe/hooks/probe-lib.sh takes it
#: (#532) — Vibe starts the hook, so $PPID is the Vibe process itself. One number per line, once
#: per turn.
HOOK = """\
#!/bin/sh
printf '%s\\n' "$PPID" >> "__LOG__"
"""

HOOKS = """\
[[hooks]]
name = "test-shell-tool-parent"
type = "pre_agent"
command = 'exec sh "__HOOK__"'
timeout = 10.0
"""

#: The plugin's server, as vibe/server.sh: the process that started this script is the Vibe one,
#: and this session's endpoint file is named after it and the folder it serves (#532) — by the
#: server's own code, so this test carries no file name of its own. The dummy server behind it
#: writes none.
SERVER = """\
#!/bin/sh
# TEST ONLY (#532): the endpoint file the real server writes, then the stand-in for the server.
CB_VIBE_PID="$PPID"
export CB_VIBE_PID
printf '{"pid": %s, "ppid": %s}\\n' "$$" "$PPID" >> "__LOG__"
"__PYTHON__" -I -c 'from choirbus.session_file import keyed_path
p = keyed_path("endpoint")
p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
p.write_text("CB_BUS_ENDPOINT=http://127.0.0.1:9\\nCB_BUS_KEY=key\\n")' || exit 1
exec "__PYTHON__" -I "__DUMMY__" "__MESSAGES__"
"""

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")


class ShellWorld(World):
    """A world whose server writes this session's endpoint file, and whose Vibe process holds no
    CB_VIBE_PID: only the plugin's own hooks set that, for the shells they start, so a command of
    the shell tool derives the process from VIBE_SESSION and $PPID, as in a real session."""

    def _copy_plugin(self) -> None:
        plugin = self.project / ".vibe/plugins/choirbus-vibe"
        shutil.copytree(VIBE_DIR, plugin)  # follows the skill's symlink, as the installer does
        config = json.loads((plugin / "mcp.json").read_text())
        # The folder the server serves, as the installer writes it: the server and a shell in the
        # project must hash the same name for this session's file. Never a pid.
        config["mcpServers"]["choirbus-vibe"]["env"]["CB_WORKSPACE"] = str(self.project)
        (plugin / "mcp.json").write_text(json.dumps(config))
        server = plugin / "server.sh"
        server.write_text(SERVER.replace("__LOG__", str(self.top / "servers.jsonl"))
                          .replace("__PYTHON__", sys.executable)
                          .replace("__DUMMY__", str(DUMMY))
                          .replace("__MESSAGES__", str(self.top / "mcp.jsonl")))
        server.chmod(0o755)

    def env(self, proxy: str) -> dict[str, str]:
        env = super().env(proxy)
        for name in ("CB_VIBE_PID", "CB_TEST_VIBE_PID"):
            env.pop(name, None)  # nothing hands this session's shell tool a number
        return env


@contextlib.contextmanager
def shell_world() -> Iterator[ShellWorld]:
    top = Path(tempfile.mkdtemp(prefix="vibe-shell-")).resolve()
    try:
        yield ShellWorld(top)
    finally:
        # Vibe keeps its copies of a plugin read-only
        for folder, _, _ in os.walk(top):
            os.chmod(folder, stat.S_IRWXU)
        shutil.rmtree(top, ignore_errors=True)


def shell(command: str) -> dict[str, object]:
    """A step in which the model runs COMMAND with the shell tool of a run_typescript program."""
    return program("return await %s({command: %s});" % (SHELL_TOOL, json.dumps(command)))


def printed(run: Run) -> list[dict[str, str]]:
    """The lines the script printed, in the order the model was told them."""
    found: dict[str, dict[str, str]] = {}
    for request in run.requests["main"]:
        for message in request["messages"]:
            for match in LINE.finditer(str(message.get("content"))):
                keys = ("cb_vibe_pid", "rc", "ppid", "file", "frc")
                found.setdefault(match.group(0), dict(zip(keys, match.groups(), strict=True)))
    return list(found.values())


@dataclass
class Shells:
    """Who Vibe was, and what the three commands of one `vibe -p` run printed."""

    run: Run
    #: The process every hook of the session ran under, and the server's own parent.
    hook_pids: list[int]
    server: list[dict[str, int]]
    lines: list[dict[str, str]]
    #: The session files in the state folder, by name.
    files: list[str]

    @property
    def pid(self) -> str:
        """The number the session's hooks and server run under (#532)."""
        return str(self.hook_pids[0])

    @property
    def alone(self) -> dict[str, str]:
        """`sh <project>/who.sh`: one command, as a person would write it."""
        return self.lines[0]

    @property
    def joined(self) -> dict[str, str]:
        """`cd <project> && sh <project>/who.sh`: as an agent often writes it."""
        return self.lines[1]

    @property
    def replaced(self) -> dict[str, str]:
        """`exec sh <project>/who.sh`: the same as `alone`, with Vibe's shell replaced."""
        return self.lines[2]


@pytest.fixture(scope="module")
def shells() -> Iterator[Shells]:
    """Three commands of one `vibe -p` run: alone, after a `cd`, and with Vibe's shell replaced."""
    with shell_world() as w:
        (w.project / "who.sh").write_text(WHO.replace("__LIB__", str(LIB)))
        hook = w.top / "hook.sh"
        hook.write_text(HOOK.replace("__LOG__", str(w.top / "hooks.jsonl")))
        (w.project / ".vibe/hooks.toml").write_text(HOOKS.replace("__HOOK__", str(hook)))
        run = w.run([shell("sh %s/who.sh" % w.project),
                     shell("cd %s && sh %s/who.sh" % (w.project, w.project)),
                     shell("exec sh %s/who.sh" % w.project),
                     text("done")])
        hooks = w.top / "hooks.jsonl"
        servers = w.top / "servers.jsonl"
        state = w.top / "home/.local/state/choirbus"
        got = Shells(
            run=run,
            hook_pids=sorted({int(pid) for pid in hooks.read_text().split()}) if hooks.exists() else [],
            server=[json.loads(line) for line in servers.read_text().splitlines()] if servers.exists() else [],
            lines=printed(run),
            files=sorted(path.name for path in state.glob("endpoint-*.env")) if state.exists() else [])
    print("\nthe session process is %s, the state folder holds %s" % (got.hook_pids, got.files))
    for line in got.lines:
        print("  the shell tool printed:", line)
    yield got


# --- the checks ------------------------------------------------------------------------------


def test_the_run_ends_well(shells: Shells) -> None:
    assert shells.run.status == 0, str(shells.run)


def test_the_hook_and_the_server_run_under_one_process(shells: Shells) -> None:
    """The number the plugin's hooks see (#532), written down before the shell tool ran, and the
    file the session's server named after it."""
    assert len(shells.hook_pids) == 1, shells.hook_pids
    assert {server["ppid"] for server in shells.server} == set(shells.hook_pids), shells.server
    assert len(shells.files) == 1, (shells.files, shells.server,
                                    "the stand-in server wrote no endpoint file")


def test_the_shell_tool_ran_the_script_three_times(shells: Shells) -> None:
    assert len(shells.lines) == 3, shells.lines
    assert {line["rc"] for line in shells.lines} == {"0"}, shells.lines


def test_vibes_shell_sits_between_a_command_and_the_process_unless_it_is_replaced(
        shells: Shells) -> None:
    """Vibe starts a shell per command and runs the command in it, a fresh shell each time; `exec`
    is what replaces it, and only then is the command the app server's child."""
    assert shells.alone["ppid"] != shells.pid, shells.alone
    assert shells.joined["ppid"] != shells.pid, shells.joined
    assert shells.alone["ppid"] != shells.joined["ppid"], shells.lines
    assert shells.replaced["ppid"] == shells.pid, shells.replaced


def test_cb_vibe_pid_answers_the_scripts_own_parent(shells: Shells) -> None:
    """The library's rule, all three shapes: no CB_VIBE_PID here, so VIBE_SESSION's $PPID."""
    for line in shells.lines:
        assert line["cb_vibe_pid"] == line["ppid"], line


def test_replacing_vibes_shell_reaches_the_bus_of_the_session(shells: Shells) -> None:
    """The point of #532: the shell tool runs a command that finds its own session — the hook's
    number, and the endpoint file the session's server wrote under that very name."""
    assert shells.replaced["cb_vibe_pid"] == shells.pid, shells.replaced
    assert shells.replaced["frc"] == "0", shells.replaced
    assert shells.replaced["file"] == shells.files[0], (shells.replaced, shells.files)


def test_no_shape_answers_for_another_session(shells: Shells) -> None:
    """#532, RT-6.10: a number that names no session resolves to none — cb_bus_file exits 1 and
    the scripts say to run it as `exec <script>` (cb_bus_explain) — while this session's file is
    there all along, and is never taken for that number's."""
    assert shells.files, "no session file was written: the check would prove nothing"
    for line in (shells.alone, shells.joined):
        assert line["cb_vibe_pid"] != shells.pid, line
        assert line["frc"] == "1", line
        assert line["file"] == "none", line


@pytest.mark.xfail(strict=True, reason=(
    "Vibe 3.2.1 starts every command of its shell tool as a pty bootstrap that execs the login "
    "shell (sandbox_helpers/processes/posix.py), and that shell runs the command as a child: a "
    "plain command's $PPID is the shell, not the app server, so cb_vibe_pid answers a number that "
    "names no session. Only an exec'd command (the check above) reaches the session"))
def test_alone_the_shell_is_the_process_the_hooks_run_under(shells: Shells) -> None:
    """`sh <project>/who.sh`, the promise cb_vibe_pid's comment makes: its parent is the app server
    itself — the hook's number, and the file that number names this session."""
    assert shells.alone["ppid"] == shells.pid, shells.alone
    assert shells.alone["cb_vibe_pid"] == shells.pid, shells.alone
    assert shells.alone["frc"] == "0", shells.alone


def test_the_shell_tool_is_the_name_the_harness_gives_it() -> None:
    """A rename would make the commands above call a tool that is not there; this says so in one
    line, as test_the_installed_vibe_is_the_tested_one does for Vibe itself."""
    assert VIBE
    prefix = Path(VIBE).resolve().parents[1]
    found = "lib/python*/site-packages/mistralai/vibe/harness/core/protocol.py"
    protocols = sorted(prefix.glob(found))
    if not protocols:
        pytest.skip("the harness of this `vibe` is not beside it: the name was not checked")
    named = re.search(r"FILE_SYSTEM_BASH_TOOL_NAME:RuntimeBuiltinToolName='([^']+)'",
                      protocols[0].read_text())
    assert named, protocols[0]
    assert SHELL_TOOL == "tools." + named.group(1), protocols[0]
