"""The terminal client (`python -m acpx.client`) against the host and the fake agent (#1473): keygen,
a signed start and prompts, output, a permission yes and no, cancel, stop, and its frame handling."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from acpx.client import ClientSession, Terminal, Tunnel, _is_auth_error, choose, clean
from acpx.frames import EPOCH, Outgoing
from acpx.host import Template
from acpx.resume import GAP
from acpx.signer import KeyFileError, Signer
from conftest import ACPX_HOME, MACHINE, wait_group_gone

HERE = Path(__file__).resolve().parent
ENV = {**os.environ, "PYTHONPATH": str(ACPX_HOME)}


def _keygen(tmp: Path) -> Path:
    key = tmp / "client.key"
    done = subprocess.run([sys.executable, "-m", "acpx.client", "keygen", "--key", str(key),
                           "--pin", str(tmp / "signers")], capture_output=True, timeout=30, env=ENV)
    assert done.returncode == 0, done.stderr
    return key


class ClientProc:
    """`python -m acpx.client run` with a pipe for stdin; its stdout read by a thread."""

    def __init__(self, url: str, key: Path, cwd: Path, template: str = "fake", session: str = "cli-session-1",
                 extra: list[str] | None = None) -> None:
        argv = [sys.executable, "-m", "acpx.client", "run", "--nats", url, "--machine", MACHINE, "--key", str(key),
                "--template", template, "--cwd", str(cwd), "--session", session, *(extra or [])]
        self.session = session
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=ENV)
        self.text = ""
        self.pos = 0
        self._lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        while chunk := self.proc.stdout.read1(4096):
            with self._lock:
                self.text += chunk.decode("utf-8", "replace")

    async def expect(self, needle: str, timeout: float = 20) -> str:
        """Waits for `needle` after what an earlier expect matched; returns the text up to its end."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                i = self.text.find(needle, self.pos)
                if i >= 0:
                    seen, self.pos = self.text[self.pos:i + len(needle)], i + len(needle)
                    return seen
            await asyncio.sleep(0.02)
        raise AssertionError(f"no {needle!r} in {self.text[self.pos:][-800:]!r}")

    def type(self, line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line.encode() + b"\n")
        self.proc.stdin.flush()

    def interrupt(self) -> None:
        self.proc.send_signal(signal.SIGINT)

    async def exit_code(self, timeout: float = 20) -> int:
        return await asyncio.to_thread(self.proc.wait, timeout)

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)


@pytest.fixture
def client_proc(nats_server: Any) -> Any:
    made: list[ClientProc] = []

    def make(key: Path, cwd: Path, **kw: Any) -> ClientProc:
        made.append(ClientProc(nats_server.url, key, cwd, **kw))
        return made[-1]

    try:
        yield make
    finally:
        for c in made:
            c.kill()


async def _stopped(host: Any, client: ClientProc, pgid: int, code: int = 0) -> None:
    await client.expect("[stopped]")
    assert await client.exit_code() == code
    assert client.session not in host.sessions and await wait_group_gone(pgid)


# -- against the fake agent -----------------------------------------------------------------------

async def test_prompt_permission_yes_and_no_cancel_and_stop(make_host: Any, client_proc: Any, tmp_path: Path,
                                                            work: Path) -> None:
    key = _keygen(tmp_path)
    host = await make_host()
    client = client_proc(key, work)
    await client.expect("[session fs-")
    pgid = host.sessions[client.session].proc.pid
    client.type("hello")
    assert "echo: hello (done)\n[end_turn]" in await client.expect("[end_turn]")
    client.type("ASK")
    asked = await client.expect("allow? [y/N] ")
    assert "[tool_call] Write notes.txt (pending)" in asked
    assert "[permission] Write notes.txt (allow_once: Allow, reject_once: Reject)" in asked   # allow_always held back
    client.type("y")
    assert "permission: allow-once" in await client.expect("[end_turn]")
    client.type("ASK")
    await client.expect("allow? [y/N] ")
    client.type("n")
    assert "permission: reject-once" in await client.expect("[end_turn]")
    client.type("SLOW")
    await client.expect("slow 2")
    client.interrupt()
    assert "[cancelling]" in await client.expect("[cancelled]")
    client.type("again")
    assert "echo: again (done)" in await client.expect("[end_turn]")
    client.interrupt()                                    # Ctrl-C at the prompt: stop and leave
    await _stopped(host, client, pgid)
    assert host.nonces.unfinished() == []


async def test_piped_lines_run_to_the_end_then_stop(make_host: Any, client_proc: Any, tmp_path: Path,
                                                    work: Path) -> None:
    """End of file is no more input: the lines typed ahead run, the answer "y" included, then stop."""
    key = _keygen(tmp_path)
    host = await make_host()
    client = client_proc(key, work)
    for line in ("hello", "ASK", "y"):
        client.type(line)
    assert client.proc.stdin is not None
    client.proc.stdin.close()
    started = await client.expect("[session fs-")
    pgid = int(re.search(r"pid=(\d+)", started).group(1))  # type: ignore[union-attr]
    out = await client.expect("[stopped]")
    assert "echo: hello (done)" in out and "permission: allow-once" in out and out.count("[end_turn]") == 2
    assert await client.exit_code() == 0
    assert client.session not in host.sessions and await wait_group_gone(pgid)


async def test_updates_during_a_question_are_shown_and_it_is_still_answered(
        make_host: Any, client_proc: Any, tmp_path: Path, work: Path) -> None:
    """A tool_call_update, a thought and a plan while `allow? [y/N]` is open: shown, the question
    asked again, and the answer still goes out (they once made the client spin without yielding)."""
    key = _keygen(tmp_path)
    await make_host()
    client = client_proc(key, work)
    await client.expect("[session fs-")
    client.type("ASKBUSY")
    await client.expect("allow? [y/N] ")
    shown = await client.expect("[plan]", timeout=5)
    assert "[tool_call_update] Write notes.txt (waiting) (pending)" in shown and "[agent_thought_chunk]" in shown
    await client.expect("allow? [y/N] ", timeout=5)
    client.type("y")
    assert "permission: allow-once" in await client.expect("[end_turn]", timeout=10)
    client.interrupt()
    await client.expect("[stopped]", timeout=10)


async def test_ctrl_c_during_a_busy_question_cancels(make_host: Any, client_proc: Any, tmp_path: Path,
                                                     work: Path) -> None:
    key = _keygen(tmp_path)
    host = await make_host()
    client = client_proc(key, work)
    await client.expect("[session fs-")
    pgid = host.sessions[client.session].proc.pid
    client.type("ASKBUSY")
    await client.expect("[plan]", timeout=5)
    client.interrupt()
    assert "[no answer: cancelled]" in await client.expect("[cancelled]", timeout=5)
    client.interrupt()
    await _stopped(host, client, pgid)


async def test_two_permission_requests_at_once_are_asked_one_after_the_other(
        make_host: Any, client_proc: Any, tmp_path: Path, work: Path) -> None:
    """Chosen: a second request while one is open waits and is asked after it (not answered
    `cancelled`), as a real adapter's parallel tool calls need."""
    key = _keygen(tmp_path)
    await make_host()
    client = client_proc(key, work)
    await client.expect("[session fs-")
    client.type("ASK2")
    assert "[permission] Write notes.txt" in await client.expect("allow? [y/N] ", timeout=5)
    client.type("y")
    await client.expect("[permission] Write more.txt", timeout=5)   # its tool_call came during the first
    await client.expect("allow? [y/N] ", timeout=5)
    client.type("n")
    assert "permission: allow-once, reject-once" in await client.expect("[end_turn]", timeout=10)
    client.interrupt()
    await client.expect("[stopped]", timeout=10)


async def test_a_second_ctrl_c_in_a_turn_stops(make_host: Any, client_proc: Any, tmp_path: Path,
                                               work: Path) -> None:
    key = _keygen(tmp_path)
    host = await make_host()
    client = client_proc(key, work)
    await client.expect("[session fs-")
    pgid = host.sessions[client.session].proc.pid
    client.type("HOLD")                                   # no output for 3 s
    await asyncio.sleep(0.3)
    client.interrupt()
    await client.expect("[cancelling]")
    client.interrupt()
    await _stopped(host, client, pgid)


async def test_end_of_file_at_a_question_answers_cancelled_and_stops(make_host: Any, client_proc: Any,
                                                                     tmp_path: Path, work: Path) -> None:
    key = _keygen(tmp_path)
    host = await make_host()
    client = client_proc(key, work)
    await client.expect("[session fs-")
    pgid = host.sessions[client.session].proc.pid
    client.type("ASK")
    await client.expect("allow? [y/N] ")
    assert client.proc.stdin is not None
    client.proc.stdin.close()
    await client.expect("[no answer: cancelled]")
    await _stopped(host, client, pgid)


async def test_a_refused_start_exits_2(make_host: Any, client_proc: Any, tmp_path: Path) -> None:
    key = _keygen(tmp_path)
    host = await make_host()
    client = client_proc(key, tmp_path)    # not under fake's root
    await client.expect("[start refused: cwd]")
    assert await client.exit_code() == 2 and host.sessions == {}


async def test_an_agent_that_needs_a_login_says_so_and_stops(make_host: Any, client_proc: Any, tmp_path: Path,
                                                             work: Path) -> None:
    stub = [sys.executable, "-I", str(HERE / "env_agent.py"), "--needs-login"]
    key = _keygen(tmp_path)
    host = await make_host(roots={"fake": str(work), "claude": str(work)},
                           commands={"claude": Template(tuple(stub), {"CLAUDE_AGENT_ACP_PROTOCOL": "v1"})})
    client = client_proc(key, work, template="claude")
    await client.expect("[started claude")
    pgid = host.sessions[client.session].proc.pid
    await client.expect("[Claude Code is not logged in on this machine]")
    await _stopped(host, client, pgid, code=1)


async def test_the_agents_control_characters_do_not_reach_the_terminal(
        make_host: Any, client_proc: Any, tmp_path: Path, work: Path) -> None:
    key = _keygen(tmp_path)
    await make_host()
    client = client_proc(key, work)
    await client.expect("[session fs-")
    client.type("bell\x07 \x1b[2Jclear")                   # the fake echoes it back
    out = await client.expect("[end_turn]")
    assert "\x07" not in out and "\x1b" not in out and "bell [2Jclear" in out
    client.interrupt()
    await client.expect("[stopped]")


# -- pieces ---------------------------------------------------------------------------------------

class Captured:
    text = ""

    def write(self, s: str) -> None:
        self.text += s

    def flush(self) -> None:
        pass


def _session(tty: bool) -> tuple[ClientSession, list[dict[str, Any]], Captured]:
    args = argparse.Namespace(machine=MACHINE, session="cli-session-1")
    out = Captured()
    cs = ClientSession(None, args, None, Terminal(out))  # type: ignore[arg-type]
    cs.tty, cs.echo = tty, not tty
    sent: list[dict[str, Any]] = []

    async def send(msg: dict[str, Any]) -> None:
        sent.append(msg)
    cs.tunnel.send = send  # type: ignore[method-assign]
    return cs, sent, out


ASKED = {"options": [{"optionId": "o", "kind": "allow_once", "name": "Allow"},
                     {"optionId": "r", "kind": "reject_once", "name": "Reject"}],
         "toolCall": {"title": "Write notes.txt"}}


@pytest.mark.parametrize("tty", [True, False])
async def test_a_line_typed_ahead_answers_only_from_a_pipe(tty: bool) -> None:
    cs, sent, _ = _session(tty)
    cs.held.append("y")                      # typed during the turn, before the question
    cs.events.put_nowait(("line", "n"))      # typed after it was shown
    await asyncio.wait_for(cs.permission("fake-1", ASKED, False), 5)
    chosen = sent[-1]["result"]["outcome"]["optionId"]
    assert chosen == ("r" if tty else "o")
    assert list(cs.held) == (["y"] if tty else [])     # at a terminal it stays the next prompt


async def test_events_during_a_question_are_shown_or_kept_and_nothing_spins() -> None:
    cs, sent, out = _session(True)
    second = {"jsonrpc": "2.0", "id": "fake-2", "method": "session/request_permission", "params": ASKED}
    update = {"jsonrpc": "2.0", "method": "session/update",
              "params": {"update": {"sessionUpdate": "tool_call_update", "title": "busy", "status": "pending"}}}
    for event in (("msg", update), ("msg", second), ("gap", (3, 5)), ("line", "y")):
        cs.events.put_nowait(event)
    await asyncio.wait_for(cs.permission("fake-1", ASKED, False), 5)
    assert sent == [{"jsonrpc": "2.0", "id": "fake-1", "result": {"outcome": {"outcome": "selected", "optionId": "o"}}}]
    assert list(cs.later) == [("msg", second)]
    assert "allow? [y/N] \n[tool_call_update] busy (pending)\nallow? [y/N] \n[gap: frames 3..4 lost]\nallow? [y/N] " \
        in out.text


def test_only_acps_auth_required_error_counts_as_not_logged_in() -> None:
    assert _is_auth_error({"code": -32000, "message": "Authentication required"})
    assert _is_auth_error({"code": -32000, "message": "auth required", "data": {}})
    for error in ({"code": -32000, "message": "author not found"},
                  {"code": -32000, "message": "OAuth token refresh failed"},
                  {"code": -32603, "message": "Authentication required"},
                  {"code": -32000}, "Authentication required", None):
        assert not _is_auth_error(error), error


def test_choose_offers_allow_once_or_reject_once_never_allow_always() -> None:
    options = [{"optionId": "a", "kind": "allow_always"}, {"optionId": "o", "kind": "allow_once"},
               {"optionId": "r", "kind": "reject_once"}]
    assert choose(options, True) == {"outcome": "selected", "optionId": "o"}
    assert choose(options, False) == {"outcome": "selected", "optionId": "r"}
    assert choose(options, None) == {"outcome": "cancelled"}
    assert choose(options[:1], True) == {"outcome": "cancelled"}      # only allow_always: no
    assert choose("junk", True) == {"outcome": "cancelled"}


def test_clean_keeps_newline_and_tab_only() -> None:
    assert clean("a\x1b]0;x\x07b\tc\nd\x9b\x7fe") == "a]0;xb\tc\nde"


def test_the_terminal_starts_a_line_after_streamed_text() -> None:
    class Out:
        text = ""

        def write(self, s: str) -> None:
            self.text += s

        def flush(self) -> None:
            pass

    out = Out()
    term = Terminal(out)  # type: ignore[arg-type]
    term.text("abc")
    term.line("[end_turn]")
    term.line("[x]")
    assert out.text == "abc\n[end_turn]\n[x]\n"


class FakeNats:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, subject: str, data: bytes, headers: dict[str, str] | None = None) -> None:
        if subject.endswith(".ack"):
            self.sent.append((subject, json.loads(data)))


class Msg:
    def __init__(self, data: bytes, headers: dict[str, str]) -> None:
        self.data, self.headers = data, headers


async def test_the_tunnel_acks_asks_for_holes_and_reports_gaps() -> None:
    nc, events = FakeNats(), asyncio.Queue()  # type: ignore[var-annotated]
    tunnel = Tunnel(nc, MACHINE, "cli-session-1", events)
    out = Outgoing(7)
    one, _, three = (out.split(json.dumps({"jsonrpc": "2.0", "method": "session/update", "n": i}).encode())[0]
                       for i in range(3))
    await tunnel.on_out(Msg(one.data, one.headers()))
    assert events.get_nowait() == ("msg", {"jsonrpc": "2.0", "method": "session/update", "n": 0})
    assert nc.sent[-1][1] == {"ack": 1}
    await tunnel.on_out(Msg(three.data, three.headers()))          # 2 is missing
    assert nc.sent[-1][1] == {"resend": 2} and events.empty()
    await tunnel.on_out(Msg(b"", {EPOCH: "7", GAP: "2-3"}))         # the host no longer has 2
    assert events.get_nowait() == ("gap", (2, 3))
    assert events.get_nowait()[1]["n"] == 2 and nc.sent[-1][1] == {"ack": 3}
    await tunnel.on_out(Msg(b"x", {}))                              # no Acp-Enc
    assert events.get_nowait() == ("bad", "enc-not-none")


def test_a_key_file_is_never_overwritten_and_must_be_private(tmp_path: Path) -> None:
    key = tmp_path / "k"
    signer = Signer()
    signer.save(key)
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(KeyFileError, match="never overwritten"):
        Signer().save(key)
    assert Signer.load(key).spki == signer.spki
    key.chmod(0o640)
    with pytest.raises(KeyFileError, match="others"):
        Signer.load(key)
