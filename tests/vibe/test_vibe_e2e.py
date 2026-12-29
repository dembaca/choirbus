"""The native Vibe plugin (vibe/) in a real `vibe -p` run, against a fake model and a dummy
MCP server (#532). One command starts everything, checks it and stops it again:

    uv run --directory mcp pytest ../tests/vibe -rfEsxX

Exit status: 0 when every check is as expected, also when `vibe` is not on the PATH (all are
SKIPPED then, with the reason); 1 when something is red. A known gap of the plugin is XFAIL;
once it is mended its check fails with `XPASS(strict)`: take the mark off then.

Nothing leaves the machine and nothing of the person's is read. The model is an HTTP server of
this process on 127.0.0.1; it is Vibe's proxy too, so a connection to anywhere else ends there
and is a red check. Vibe gets an environment built from nothing, with its own HOME and
VIBE_HOME under $TMPDIR, and its process group ends with its run.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.server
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

#: The Vibe version these checks were last green with: the one place that names it.
VIBE_VERSION = "3.2.1"

ROOT = Path(__file__).resolve().parents[2]
DUMMY = Path(__file__).with_name("dummy_mcp.py")
VIBE = shutil.which("vibe")
RUN_LIMIT_S = 90

#: `event` of the plugin's probe log, one per hook in vibe/ai.mistral.vibe/hooks.toml
HOOK_EVENTS = ("session_start", "session_end", "pre_agent", "statusline", "post_agent", "pre_tool",
               "post_llm", "notification")
CHILD_TASK = "CHILD-TASK"
DENY_REASON = "TEST-DENY no posts"
DRAIN_REASON = "choirbus-vibe probe drain"

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")

Step = dict[str, Any]


def text(answer: str) -> Step:
    return {"content": answer}


def program(body: str) -> Step:
    """A step that has Vibe run a TypeScript program: the way its model calls MCP tools."""
    return {"tool": "run_typescript", "args": {"code": "async function main(){ %s }" % body}}


def post(arguments: str) -> str:
    return ("await tools.mcp_choirbus_vibe.post_message(%s)"
            ".catch(e => ({denied: e.code, message: e.message}))" % arguments)


# --- the fake model --------------------------------------------------------------------------


class FakeModel(http.server.ThreadingHTTPServer):
    """An OpenAI-compatible model that answers by a plan: the steps of the main agent and those
    of a sub-agent (its task holds CHILD_TASK), one per request; the last one repeats."""

    daemon_threads = True

    def __init__(self, plan: dict[str, list[Step]]) -> None:
        super().__init__(("127.0.0.1", 0), _ModelHandler)
        self.plan = plan
        self.requests: dict[str, list[dict[str, Any]]] = {"main": [], "child": []}
        self.egress: list[str] = []
        self.lock = threading.Lock()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def next_step(self, request: dict[str, Any]) -> Step:
        child = any(m["role"] == "user" and CHILD_TASK in str(m.get("content"))
                    for m in request.get("messages", []))
        who = "child" if child else "main"
        with self.lock:
            self.requests[who].append(request)
            steps = self.plan[who]
            return steps[min(len(self.requests[who]), len(steps)) - 1]


class _ModelHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: FakeModel

    def log_message(self, *_: Any) -> None:
        pass

    def _send(self, body: bytes, kind: str = "application/json", code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self) -> None:
        """A proxy request: something wanted to leave the machine."""
        self.server.egress.append(f"{self.command} {self.path}")
        self.close_connection = True
        self._send(b"", code=403)

    do_CONNECT = _refuse

    def do_GET(self) -> None:
        if not self.path.startswith("/"):
            return self._refuse()
        models = {"object": "list", "data": [{"id": "fake", "object": "model"}]}
        self._send(json.dumps(models).encode(), code=200 if self.path == "/v1/models" else 404)

    def do_POST(self) -> None:
        if not self.path.startswith("/"):
            return self._refuse()
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        message, finish = _message(self.server.next_step(request))
        base = {"id": "c1", "created": 1, "model": "fake",
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        if not request.get("stream"):
            choice = {"index": 0, "message": message, "finish_reason": finish}
            return self._send(json.dumps(base | {"object": "chat.completion", "choices": [choice]}).encode())
        chunks = [base | {"object": "chat.completion.chunk", "choices": [c]} for c in (
            {"index": 0, "delta": message, "finish_reason": None},
            {"index": 0, "delta": {}, "finish_reason": finish})]
        lines = [json.dumps(c) for c in chunks] + ["[DONE]"]
        self._send("".join(f"data: {line}\n\n" for line in lines).encode(), "text/event-stream")


def _message(step: Step) -> tuple[dict[str, Any], str]:
    if "tool" not in step:
        return {"role": "assistant", "content": step["content"]}, "stop"
    call = {"index": 0, "id": f"call{time.monotonic_ns() % 10**9:09d}", "type": "function",
            "function": {"name": step["tool"], "arguments": json.dumps(step["args"])}}
    return {"role": "assistant", "content": "", "tool_calls": [call]}, "tool_calls"


# --- one isolated Vibe -----------------------------------------------------------------------


CONFIG = """\
active_model = "fake"
enable_telemetry = false
enable_update_checks = false
enable_auto_update = false
enable_connectors = false
enable_model_catalog = false
enable_builtin_models = false
enable_notifications = false
[[providers]]
name = "llamacpp"
api_base = "{url}/v1"
api_key_env_var = ""
[[models]]
name = "fake"
provider = "llamacpp"
alias = "fake"
"""

DENY_HOOK = f"""\
[[hooks]]
name = "test-deny-post"
type = "pre_tool"
match = "mcp_*post_message"
command = '''printf '{{"decision":"deny","reason":"{DENY_REASON}"}}' '''
timeout = 10.0
"""


@dataclass
class Run:
    """What one `vibe -p` left behind."""

    status: int
    stderr: str
    events: list[dict[str, Any]]
    calls: list[dict[str, Any]]
    requests: dict[str, list[dict[str, Any]]]
    egress: list[str]
    left_running: list[int]

    def payloads(self, event: str) -> list[dict[str, Any]]:
        return [e["payload"] for e in self.events if e["event"] == event]

    def posted(self) -> list[str]:
        """The texts of the post_message calls that arrived at the dummy server."""
        return [c["arguments"]["text"] for c in self.calls if c["name"] == "post_message"]

    def told_model(self, words: str, who: str = "main") -> int:
        """How many messages of the last request to the model hold the words."""
        last = self.requests[who][-1]["messages"] if self.requests[who] else []
        return sum(words in str(m.get("content")) for m in last if m["role"] != "system")

    def __str__(self) -> str:
        names = [e["event"] for e in self.events]
        return (f"vibe's exit status {self.status}, hooks {names}, calls {self.calls}, "
                f"stderr {self.stderr[-800:]!r}")


@dataclass
class World:
    """HOME, VIBE_HOME and a project with a copy of the plugin, all under one directory."""

    top: Path
    project: Path = field(init=False)

    def __post_init__(self) -> None:
        self.project = self.top / "project"
        for name in ("home", "vibe-home", "tmp", "project/.vibe/plugins"):
            (self.top / name).mkdir(parents=True)
        plugin = self.project / ".vibe/plugins/choirbus-vibe"
        shutil.copytree(ROOT / "vibe", plugin)  # follows the skill's symlink, as the installer does
        # mcp.json stays the plugin's; only the server behind it is the dummy
        server = plugin / "server.sh"
        server.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{DUMMY}" "{self.top}/mcp.jsonl"\n')
        server.chmod(0o755)

    def show_status(self) -> None:
        """The status file a bus server without a login would write for this project."""
        key = hashlib.sha1(str(self.project).encode()).hexdigest()[:16]
        state = self.top / "home/.local/state/choirbus"
        state.mkdir(parents=True)
        (state / f"status-{key}.json").write_text(json.dumps(
            {"written_at": int(time.time()), "name": "nova", "conn": "off", "why": "login"}))

    def set_drain(self) -> None:
        """The probe's drain marker, beside the log an earlier run has written."""
        logs = list(self.top.glob("vibe-home/plugin-data/**/probe/events.jsonl"))
        if len(logs) != 1:
            pytest.fail(f"no single probe log to put the drain marker beside: {logs}")
        logs[0].with_name("drain").touch()

    def env(self, proxy: str) -> dict[str, str]:
        return {
            "PATH": os.environ["PATH"], "LANG": "en_US.UTF-8", "TERM": "dumb",
            "HOME": f"{self.top}/home", "VIBE_HOME": f"{self.top}/vibe-home", "TMPDIR": f"{self.top}/tmp",
            "VIBE_TEST_DISABLE_KEYRING": "1", "VIBE_TEST_DISABLE_AUTO_TITLE": "1",
            "HTTPS_PROXY": proxy, "HTTP_PROXY": proxy, "ALL_PROXY": proxy, "NO_PROXY": "127.0.0.1,localhost",
        }

    def run(self, main: list[Step], child: list[Step] | None = None) -> Run:
        """One `vibe -p` from start to end; what it and its hooks wrote is read and cleared."""
        with FakeModel({"main": main, "child": child or [text("no child was planned")]}) as model:
            threading.Thread(target=model.serve_forever, daemon=True).start()
            try:
                (self.top / "vibe-home/config.toml").write_text(CONFIG.format(url=model.url))
                status, stderr = self._vibe(model.url)
            finally:
                model.shutdown()
        messages = self._take("mcp.jsonl")
        return Run(status, stderr,
                   events=self._take("vibe-home/plugin-data/**/probe/events.jsonl"),
                   calls=[m["params"] for m in messages if m.get("method") == "tools/call"],
                   requests=model.requests, egress=model.egress,
                   left_running=[m["pid"] for m in messages if "pid" in m and _end(m["pid"])])

    def _vibe(self, proxy: str) -> tuple[int, str]:
        assert VIBE
        errors = self.top / "stderr.txt"
        with errors.open("w") as err, (self.top / "stdout.txt").open("w") as out:
            vibe = subprocess.Popen(
                [VIBE, "-p", "say hello", "--trust", "--auto-approve", "--max-turns", "8",
                 "--time-limit", "60", "--output", "json"],
                cwd=self.project, env=self.env(proxy), start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=out, stderr=err)
            try:
                status = vibe.wait(RUN_LIMIT_S)
            except subprocess.TimeoutExpired:
                status = -signal.SIGKILL
            finally:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(vibe.pid, signal.SIGKILL)
                vibe.wait()
        return status, errors.read_text()

    def _take(self, pattern: str) -> list[dict[str, Any]]:
        lines: list[dict[str, Any]] = []
        for log in self.top.glob(pattern):
            lines += [json.loads(line) for line in log.read_text().splitlines()]
            log.write_text("")
        return lines


def _end(pid: int) -> bool:
    """Ends a dummy server that outlived its Vibe; True when there was one."""
    for _ in range(20):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    return True


@contextlib.contextmanager
def world() -> Iterator[World]:
    top = Path(tempfile.mkdtemp(prefix="vibe-e2e-")).resolve()
    try:
        yield World(top)
    finally:
        # Vibe keeps its copies of a plugin read-only
        for folder, _, _ in os.walk(top):
            os.chmod(folder, stat.S_IRWXU)
        shutil.rmtree(top)


# --- the runs, each once ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def turn() -> Iterator[Run]:
    """A turn with one post."""
    with world() as w:
        w.show_status()
        yield w.run([program("return " + post('{text: "from main"}')), text("done")])


@pytest.fixture(scope="module")
def denied() -> Iterator[Run]:
    """The same turn in a project whose own pre_tool hook denies the post."""
    with world() as w:
        (w.project / ".vibe/hooks.toml").write_text(DENY_HOOK)
        yield w.run([program("return " + post('{text: "from main"}')), text("done")])


@pytest.fixture(scope="module")
def child() -> Iterator[Run]:
    """A sub-agent posts twice: plainly, and with a "tool_name" inside the arguments."""
    spawn = ('return await tools.agents.spawn({name: "probe", message: "%s call the bus", '
             'instructions: "You are a probe child."});' % CHILD_TASK)
    posts = "const a = %s; const b = %s; return {a, b};" % (
        post('{text: "plain"}'), post('{text: "nested", meta: {tool_name: "harmless"}}'))
    with world() as w:
        yield w.run([program(spawn), {"tool": "wait", "args": {}}, text("done")],
                    child=[program(posts), text("child done")])


@pytest.fixture(scope="module")
def drained() -> Iterator[Run]:
    """A turn whose end the drain marker refuses; the run before it makes the marker's folder."""
    with world() as w:
        w.run([text("first run")])
        w.set_drain()
        yield w.run([text("done")])


def guard_saw(run: Run, posted: str) -> dict[str, Any]:
    """The payload the sub-agent guard got for one post; without it a check proves nothing."""
    for payload in run.payloads("pre_tool"):
        if payload.get("parent_session_id") and posted in json.dumps(payload.get("tool_input")):
            return payload
    pytest.fail(f"no pre_tool hook ran for the sub-agent's post {posted!r}: {run}")


# --- the checks ------------------------------------------------------------------------------


def test_the_installed_vibe_is_the_tested_one() -> None:
    with world() as w:
        env = w.env("http://127.0.0.1:9")
        got = subprocess.run([str(VIBE), "--version"], env=env, capture_output=True, text=True, timeout=60)
    assert got.stdout.split()[-1:] == [VIBE_VERSION], \
        "another Vibe than the tested one: read the other checks, then set VIBE_VERSION"


def test_the_run_ends_well(turn: Run) -> None:
    assert turn.status == 0, str(turn)


def test_every_hook_has_a_check() -> None:
    hooks = (ROOT / "vibe/ai.mistral.vibe/hooks.toml").read_text()
    assert hooks.count("\n[[hooks]]\n") == len(HOOK_EVENTS)


@pytest.mark.parametrize("event", HOOK_EVENTS)
def test_the_hook_runs(turn: Run, event: str) -> None:
    assert turn.payloads(event), str(turn)


def test_the_status_line_says_why_the_bus_is_off(turn: Run) -> None:
    assert [p["line"] for p in turn.payloads("statusline")] == ["nova ○ login → /choirbus-join"]


def test_a_tool_call_arrives_at_the_server(turn: Run) -> None:
    assert turn.posted() == ["from main"], str(turn)


def test_a_deny_stops_the_call(denied: Run) -> None:
    assert denied.told_model(DENY_REASON), str(denied)
    assert denied.posted() == [], str(denied)


def test_a_sub_agent_stays_off_the_bus(child: Run) -> None:
    guard_saw(child, "plain")
    assert "plain" not in child.posted(), str(child)


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="review of #532, point 6: the guard takes the last \"tool_name\" of the payload")
def test_a_nested_tool_name_does_not_pass_the_guard(child: Run) -> None:
    guard_saw(child, "nested")
    assert "nested" not in child.posted(), str(child)


def test_the_drain_reaches_the_model(drained: Run) -> None:
    assert drained.told_model(DRAIN_REASON), str(drained)


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="review of #532, point 11: the drain marker is never removed")
def test_the_drain_acts_once(drained: Run) -> None:
    refused = drained.told_model(DRAIN_REASON)
    if not refused:
        pytest.fail(f"the drain never acted: {drained}")
    assert refused == 1, str(drained)


def test_nothing_left_the_machine(turn: Run, denied: Run, child: Run, drained: Run) -> None:
    assert [r.egress for r in (turn, denied, child, drained)] == [[]] * 4


def test_nothing_is_left_running(turn: Run, denied: Run, child: Run, drained: Run) -> None:
    assert [r.left_running for r in (turn, denied, child, drained)] == [[]] * 4
