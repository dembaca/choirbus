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

Two runs have the real bus server in place of the dummy, put there by the real installer and
without a bus or a login. Its environment is built by `uv` from the person's uv cache; what the
cache lacks, `uv` downloads.

The runs in which something waits at a turn's end (RT-6.69) have a stand-in for the server's hook
API: without a bus the real one has nothing to say. The same hook against the server's own hook
API, without Vibe: mcp/tests/test_vibe_turn_end.py.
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
from collections.abc import Callable, Iterator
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

#: `event` of the plugin's hook log, one per hook in vibe/ai.mistral.vibe/hooks.toml that logs its
#: payload; the wake loop's events are the ones test_vibe_wake.py reads, and the sub-agent guard
#: logs none: its deny is the proof (`guard_ran`).
HOOK_EVENTS = ("session_start", "pre_agent", "statusline", "post_agent")
CHILD_TASK = "CHILD-TASK"
GUARD_REASON = "sub-agents stay off the bus"
PROMPT = "say hello"
REPLY = "the last reply"
#: What Vibe gives a plugin's MCP server to start; no setting of the plugin changes it.
START_LIMIT_S = 10
DENY_REASON = "TEST-DENY no posts"
#: What the stand-in for the hook API says; the posts are ids it wants marked.
DRAIN = {"action": "drain", "reason": "STAND-IN 2 unread", "banner": "collecting"}
ANSWER = {"action": "answer", "reason": "STAND-IN no answer", "banner": "answering", "posts": ["p1"]}
IDLE = {"action": "idle"}
#: Vibe's retries per turn, for all hooks together.
RETRIES = 3
OTHER_REASON = "TEST-DENY another hook"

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


# --- a stand-in for the bus server's hook API ------------------------------------------------


class FakeBus(http.server.ThreadingHTTPServer):
    """Answers GET /v1/turn-end by a plan, the last answer repeating; None: accepts and never
    answers. It notes each call with what the model had been told by then."""

    daemon_threads = True
    key = "stand-in-key"

    def __init__(self, plan: list[dict[str, Any] | None], told: Callable[[], str]) -> None:
        super().__init__(("127.0.0.1", 0), _BusHandler)
        self.plan = plan
        self.told = told
        self.calls: list[dict[str, Any]] = []
        self.over = threading.Event()

    def answer(self, call: dict[str, Any]) -> dict[str, Any] | None:
        self.calls.append(call | {"told": self.told()})
        if call["path"] != "/v1/turn-end":
            return {"ok": True}
        asked = sum(c["path"] == "/v1/turn-end" for c in self.calls)
        return self.plan[min(asked, len(self.plan)) - 1]

    def endpoint_file(self, world: World) -> None:
        """Where the plugin's hook looks for the server of this project: the file the server
        writes, keyed on the folder and the Vibe process (#532)."""
        state = world.top / "home/.local/state/choirbus"
        state.mkdir(parents=True, exist_ok=True)
        (state / f"endpoint-vibe-{world.folder_key()}-{world.vibe_pid}.env").write_text(
            f"CB_BUS_ENDPOINT=http://127.0.0.1:{self.server_address[1]}\nCB_BUS_KEY={self.key}\n")


class _BusHandler(http.server.BaseHTTPRequestHandler):
    server: FakeBus

    def log_message(self, *_: Any) -> None:
        pass

    def _serve(self) -> None:
        path, _, query = self.path.partition("?")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        known = self.headers.get("Authorization") == f"Bearer {self.server.key}"
        got = self.server.answer({"path": path, "query": query, "body": json.loads(body or b"{}")}) if known else {}
        if got is None:
            self.server.over.wait(RUN_LIMIT_S)
            return
        data = json.dumps(got).encode()
        self.send_response(200 if known else 401)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _serve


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

#: A hook of the project's own that sends every turn back, as another plugin's may.
RETRY_HOOK = f"""\
[[hooks]]
name = "test-retry"
type = "post_agent"
command = '''printf '{{"decision":"deny","reason":"{OTHER_REASON}"}}' '''
timeout = 10.0
"""

DENY_HOOK = f"""\
[[hooks]]
name = "test-deny-post"
type = "pre_tool"
match = "mcp_*post_message"
command = '''printf '{{"decision":"deny","reason":"{DENY_REASON}"}}' '''
timeout = 10.0
"""

#: TEST ONLY, appended to the copied plugin's hooks/hook-lib.sh: a hook reads the Vibe process
#: from $PPID alone (#532), and no test can be Vibe, so the tests give the hooks a number of
#: their own here and write the files that number names. The real line above is untouched.
TEST_PID = """\
# TEST ONLY (#532): the number of the Vibe process, from the test that runs the session.
if [ -n "${CB_TEST_VIBE_PID:-}" ]; then CB_VIBE_PID="$CB_TEST_VIBE_PID"; fi
export CB_VIBE_PID
"""

#: The stand-in for the plugin's server: the dummy MCP server and nothing else. A state file it
#: wrote would be named with "${{CB_TEST_VIBE_PID:-$PPID}}", the number this test's plugin keys
#: on; the real server takes $PPID alone (vibe/server.sh).
STAND_IN_SERVER = """\
#!/bin/sh
# TEST ONLY: no state file of its own; the number would be "${{CB_TEST_VIBE_PID:-$PPID}}".
exec "{python}" -I "{dummy}" "{messages}"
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
    log_modes: set[int]
    server_started_s: float = 0.0
    bus: list[dict[str, Any]] = field(default_factory=list)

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
    with_dummy: bool = True
    #: The pid the copied plugin's hooks are told names their Vibe process (TEST ONLY, below), so
    #: a test can write the files that number names (#532). Vibe itself is the only parent a hook
    #: takes its number from (hooks/hook-lib.sh): the real derivation is proved in
    #: test_vibe_parent_pid.py and by the real server of the gated run.
    vibe_pid: str = "4242"
    project: Path = field(init=False)

    def __post_init__(self) -> None:
        self.project = self.top / "project"
        for name in ("home", "vibe-home", "tmp", "project/.vibe/plugins"):
            (self.top / name).mkdir(parents=True)
        if self.with_dummy:
            self._copy_plugin()

    def _copy_plugin(self) -> None:
        plugin = self.project / ".vibe/plugins/choirbus-vibe"
        shutil.copytree(ROOT / "vibe", plugin)  # follows the skill's symlink, as the installer does
        # The folder the plugin serves goes into mcp.json as the installer writes it, and no pid:
        # a hook takes the Vibe process from $PPID alone (#532), never from a setting it was
        # started with. Only the copied hook-lib.sh below is given a number, and only by a test.
        config = json.loads((plugin / "mcp.json").read_text())
        config["mcpServers"]["choirbus-vibe"]["env"]["CB_WORKSPACE"] = str(self.project)
        (plugin / "mcp.json").write_text(json.dumps(config))
        with (plugin / "hooks/hook-lib.sh").open("a") as fh:
            fh.write(TEST_PID)
        server = plugin / "server.sh"
        server.write_text(STAND_IN_SERVER.format(python=sys.executable, dummy=DUMMY,
                                                 messages=self.top / "mcp.jsonl"))
        server.chmod(0o755)

    def install(self, **settings: str) -> str:
        """The plugin as a person gets it: from the installer, the real server behind it."""
        cache = subprocess.run(["uv", "cache", "dir"], capture_output=True, text=True, check=True).stdout.strip()
        (self.top / "home/.cache").mkdir()
        (self.top / "home/.cache/uv").symlink_to(cache)
        env = {name: value for name, value in self.env("").items() if not name.endswith("_PROXY")}
        got = subprocess.run(
            [str(ROOT / "scripts/vibe-plugin-install.sh"), "--checkout", str(ROOT), "--workspace", str(self.project)],
            env=env | {"CB_AGENT_HOMES": "e2e-home"} | settings, capture_output=True, text=True, timeout=300)
        assert got.returncode == 0, got.stderr
        return got.stdout

    def folder_key(self) -> str:
        """The first 16 hex of sha1 of the folder the plugin serves: what its hooks and its
        server hash into the name of this session's files (#532)."""
        return hashlib.sha1(str(self.project).encode()).hexdigest()[:16]

    def show_status(self) -> None:
        """The status file a bus server without a login would write, keyed on the folder and the
        Vibe process (#532), as the server writes it."""
        state = self.top / "home/.local/state/choirbus"
        state.mkdir(parents=True, exist_ok=True)
        (state / f"status-vibe-{self.folder_key()}-{self.vibe_pid}.json").write_text(json.dumps(
            {"written_at": int(time.time()), "name": "nova", "conn": "off", "why": "login"}))

    def env(self, proxy: str) -> dict[str, str]:
        return {
            "PATH": os.environ["PATH"], "LANG": "en_US.UTF-8", "TERM": "dumb",
            "HOME": f"{self.top}/home", "VIBE_HOME": f"{self.top}/vibe-home", "TMPDIR": f"{self.top}/tmp",
            "VIBE_TEST_DISABLE_KEYRING": "1", "VIBE_TEST_DISABLE_AUTO_TITLE": "1",
            "HTTPS_PROXY": proxy, "HTTP_PROXY": proxy, "ALL_PROXY": proxy, "NO_PROXY": "127.0.0.1,localhost",
            # TEST ONLY, the copied hook-lib.sh's: never a number the real plugin reads (#532).
            **({"CB_TEST_VIBE_PID": self.vibe_pid} if self.with_dummy else {}),
        }

    def run_on_bus(self, plan: list[dict[str, Any] | None]) -> Run:
        """One `vibe -p` whose only model answer is REPLY, beside a stand-in for the hook API."""
        told: list[Callable[[], str]] = [str]
        with FakeBus(plan, lambda: told[0]()) as bus:
            threading.Thread(target=bus.serve_forever, daemon=True).start()
            bus.endpoint_file(self)
            try:
                run = self.run([text(REPLY)], on_model=lambda m: told.__setitem__(
                    0, lambda: json.dumps([r["messages"] for r in m.requests["main"]])))
            finally:
                bus.over.set()
                bus.shutdown()
        run.bus = bus.calls
        return run

    def run(self, main: list[Step], child: list[Step] | None = None, trust: bool = True,
            on_model: Callable[[FakeModel], None] | None = None,
            args: tuple[str, ...] = ()) -> Run:
        """One `vibe -p` from start to end; what it and its hooks wrote is read and cleared.
        `args` go to Vibe's command line after the prompt (`--resume <id>`, `--continue`)."""
        with FakeModel({"main": main, "child": child or [text("no child was planned")]}) as model:
            threading.Thread(target=model.serve_forever, daemon=True).start()
            if on_model:
                on_model(model)
            try:
                (self.top / "vibe-home/config.toml").write_text(CONFIG.format(url=model.url))
                status, stderr = self._vibe(model.url, trust, args)
            finally:
                model.shutdown()
        messages = self._take("mcp.jsonl")
        log_modes = {stat.S_IMODE(p.stat().st_mode) for p in self.top.glob("vibe-home/plugin-data/**/log/*.jsonl")}
        return Run(status, stderr,
                   events=self._take("vibe-home/plugin-data/**/log/events.jsonl"),
                   calls=[m["params"] for m in messages if m.get("method") == "tools/call"],
                   requests=model.requests, egress=model.egress,
                   left_running=[m["pid"] for m in messages if "pid" in m and _end(m["pid"])],
                   log_modes=log_modes)

    def _vibe(self, proxy: str, trust: bool, args: tuple[str, ...] = ()) -> tuple[int, str]:
        assert VIBE
        errors = self.top / "stderr.txt"
        with errors.open("w") as err, (self.top / "stdout.txt").open("w") as out:
            vibe = subprocess.Popen(
                [VIBE, "-p", PROMPT, *args, *(["--trust"] if trust else []), "--auto-approve", "--max-turns", "8",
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
def world(with_dummy: bool = True) -> Iterator[World]:
    top = Path(tempfile.mkdtemp(prefix="vibe-e2e-")).resolve()
    try:
        yield World(top, with_dummy)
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
        yield w.run([program("return " + post('{text: "from main"}')), text(REPLY)])


@pytest.fixture(scope="module")
def denied() -> Iterator[Run]:
    """The same turn in a project whose own pre_tool hook denies the post."""
    with world() as w:
        (w.project / ".vibe/hooks.toml").write_text(DENY_HOOK)
        yield w.run([program("return " + post('{text: "from main"}')), text("done")])


@pytest.fixture(scope="module")
def child() -> Iterator[Run]:
    """A sub-agent posts three times: plainly, and with each name the guard reads inside the
    arguments."""
    spawn = ('return await tools.agents.spawn({name: "probe", message: "%s call the bus", '
             'instructions: "You are a probe child."});' % CHILD_TASK)
    posts = "const a = %s; const b = %s; const c = %s; return {a, b, c};" % (
        post('{text: "plain"}'), post('{text: "nested", meta: {tool_name: "harmless"}}'),
        post('{text: "orphan", meta: {parent_session_id: ""}}'))
    with world() as w:
        yield w.run([program(spawn), {"tool": "wait", "args": {}}, text("done")],
                    child=[program(posts), text("child done")])


@pytest.fixture(scope="module")
def waiting() -> Iterator[Run]:
    """A turn at whose end messages wait, then a post without an answer, then nothing."""
    with world() as w:
        yield w.run_on_bus([DRAIN, ANSWER, IDLE])


@pytest.fixture(scope="module")
def endless() -> Iterator[Run]:
    """A turn at whose end something waits whatever the agent does."""
    with world() as w:
        yield w.run_on_bus([DRAIN])


@pytest.fixture(scope="module")
def crowded() -> Iterator[Run]:
    """A turn whose retries another hook of the project uses up."""
    with world() as w:
        (w.project / ".vibe/hooks.toml").write_text(RETRY_HOOK)
        yield w.run_on_bus([ANSWER])


@pytest.fixture(scope="module")
def unanswered() -> Iterator[Run]:
    """A turn at whose end the server takes the question and never answers."""
    with world() as w:
        yield w.run_on_bus([None])


@pytest.fixture(scope="module")
def real_server() -> Iterator[Run]:
    """A turn that asks the real choirbus-mcp for bus_info, off the bus: no join URL, no login."""
    if shutil.which("uv") is None:
        pytest.skip("`uv` is not on the PATH: the real server was not checked")
    with world(with_dummy=False) as w:
        w.install()
        server = w.project / ".vibe/plugins/choirbus-vibe/server.sh"
        server.write_text(server.read_text().replace("set -eu\n", f'set -eu\necho $$ >> "{w.top}/server.pids"\n', 1))
        run = w.run([program("return await tools.mcp_choirbus_vibe.bus_info({})"), text("done")])
        run.left_running += _groups_left(w.top / "server.pids")
        run.server_started_s = _start_real_server(w)
        yield run


@pytest.fixture(scope="module")
def gated_server() -> Iterator[Run]:
    """The same with settings the server cannot fetch, from a closed port of this machine: it
    stays off the bus, but serves its hook API, which a server without any bus settings does not."""
    if shutil.which("uv") is None:
        pytest.skip("`uv` is not on the PATH: the real server was not checked")
    with world(with_dummy=False) as w:
        w.install(CB_SETTINGS_URL="https://127.0.0.1:9")
        yield w.run([program("return await tools.mcp_choirbus_vibe.bus_info({})"), text("done")])


def _start_real_server(w: World) -> float:
    """Seconds from the installed server's start to its list of tools, with Vibe's environment."""
    plugin = w.project / ".vibe/plugins/choirbus-vibe"
    env = {name: w.env("")[name] for name in ("PATH", "HOME", "TERM")}
    env |= json.loads((plugin / "mcp.json").read_text())["mcpServers"]["choirbus-vibe"]["env"]
    hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}
    began = time.monotonic()
    with (w.top / "server-stderr.txt").open("w") as err:
        server = subprocess.Popen([str(plugin / "server.sh")], cwd=plugin, env=env, text=True, stderr=err,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
        assert server.stdin and server.stdout
        killer = threading.Timer(60, os.killpg, (server.pid, signal.SIGKILL))
        killer.start()
        try:
            for message in ({"id": 1, "method": "initialize", "params": hello},
                            {"method": "notifications/initialized"}, {"id": 2, "method": "tools/list"}):
                server.stdin.write(json.dumps({"jsonrpc": "2.0"} | message) + "\n")
                server.stdin.flush()
            for line in server.stdout:
                if json.loads(line).get("id") == 2:
                    return time.monotonic() - began
        finally:
            killer.cancel()
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(server.pid, signal.SIGKILL)
            server.wait()
    pytest.fail("the real server listed no tools: " + (w.top / "server-stderr.txt").read_text()[-800:])


def _groups_left(pids: Path) -> list[int]:
    """The process groups of the servers Vibe started that still hold a process 3 s after the
    run; ended here. Vibe gives each server a group of its own, so `uv` and Python are in it."""
    left = [int(pid) for pid in pids.read_text().split()]
    assert left, "Vibe started no server"
    for _ in range(30):
        left = [group for group in left if _alive(group)]
        if not left:
            return []
        time.sleep(0.1)
    for group in left:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(group, signal.SIGKILL)
    return left


def _alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    return True


def guard_ran(run: Run, posts: int) -> None:
    """The sub-agent guard saw every post of the sub-agent: the program's answer in the model's
    last request holds its reason once per call. Without it a check proves nothing."""
    last = run.requests["child"][-1]["messages"] if run.requests["child"] else []
    seen = sum(str(m.get("content")).count(GUARD_REASON) for m in last if m["role"] != "system")
    if seen != posts:
        pytest.fail(f"the guard ran for {seen} of the sub-agent's {posts} posts: {run}")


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
    assert hooks.count("\n[[hooks]]\n") == len(HOOK_EVENTS) + 2  # the wake loop's and the guard's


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


def test_the_agent_is_told_to_call_bus_info_first(turn: Run) -> None:
    first = turn.requests["main"][0]["messages"]
    assert any("call the tool bus_info" in str(m.get("content")) for m in first), str(first)[-800:]


def test_the_log_keeps_no_text_and_is_the_persons_own(turn: Run, child: Run) -> None:
    assert turn.log_modes == {0o600}
    log = json.dumps(turn.events + child.events)
    for words in (PROMPT, REPLY, "from main", "plain", "nested", CHILD_TASK):
        assert words not in log


def test_a_folder_that_is_not_trusted_loads_no_plugin() -> None:
    with world() as w:
        run = w.run([text("done")], trust=False)
    assert run.requests["main"], str(run)
    assert run.events == [], str(run)


@pytest.mark.parametrize("posted", ["plain", "nested", "orphan"])
def test_a_sub_agent_stays_off_the_bus(child: Run, posted: str) -> None:
    guard_ran(child, posts=3)
    assert posted not in child.posted(), str(child)
    assert child.told_model(GUARD_REASON, "child"), str(child)


def test_the_real_server_starts_in_vibes_time(real_server: Run) -> None:
    assert 0 < real_server.server_started_s < START_LIMIT_S


def test_the_real_server_answers_bus_info(real_server: Run) -> None:
    assert real_server.status == 0, str(real_server)
    assert real_server.told_model("on_bus"), str(real_server.requests["main"][-1]["messages"][-2:])


def came(run: Run) -> list[str]:
    """What the turn-end hook's log says came of each end of the turn."""
    return [p["bus"] for p in run.payloads("turn_end")]


def test_what_waits_reaches_the_model_as_a_message(waiting: Run) -> None:
    """RT-6.69"""
    assert waiting.status == 0, str(waiting)
    told = [m["role"] for m in waiting.requests["main"][-1]["messages"]
            if DRAIN["reason"] in str(m.get("content")) or ANSWER["reason"] in str(m.get("content"))]
    assert told == ["user", "user"], str(waiting)
    assert len(waiting.requests["main"]) == 3
    assert came(waiting) == ["drain", "answer", "idle"]


def test_a_post_is_marked_only_after_the_model_was_told(waiting: Run) -> None:
    """RT-6.69: also that the rounds of one turn are counted as one turn's."""
    assert [c["path"] for c in waiting.bus] == ["/v1/turn-end"] * 2 + ["/v1/reminded", "/v1/turn-end"]
    assert [c["query"].split("&")[0] for c in waiting.bus if c["query"]] == ["drains=0", "drains=1", "drains=1"]
    marked = waiting.bus[2]
    assert marked["body"] == {"post_ids": ["p1"]}
    assert ANSWER["reason"] in marked["told"]


def test_a_turn_ends_after_vibes_three_retries(endless: Run) -> None:
    """RT-6.69: the fourth end asks the server nothing."""
    assert endless.status == 0, str(endless)
    assert endless.told_model(DRAIN["reason"]) == RETRIES
    assert len(endless.bus) == RETRIES
    assert came(endless) == ["drain"] * RETRIES + ["no retry left"]


def test_a_reason_vibe_dropped_marks_nothing(crowded: Run) -> None:
    """RT-6.69: Vibe drops our retry because another hook used them up."""
    assert crowded.status == 0, str(crowded)
    assert crowded.told_model(OTHER_REASON) == RETRIES
    assert came(crowded) == ["answer"], str(crowded)
    assert not crowded.told_model(ANSWER["reason"])
    assert [c["path"] for c in crowded.bus] == ["/v1/turn-end"]


def test_without_an_answer_the_turn_ends(unanswered: Run) -> None:
    """RT-6.69"""
    assert unanswered.status == 0, str(unanswered)
    assert came(unanswered) == ["status 0"]
    assert len(unanswered.requests["main"]) == 1


def test_without_a_server_the_turn_ends(turn: Run, real_server: Run) -> None:
    """RT-6.69: a server that knows no bus serves no hook API either."""
    assert came(turn) == came(real_server) == ["no server"]


def test_the_hook_asks_the_real_server(gated_server: Run) -> None:
    """RT-6.69: found by the endpoint file the real server wrote; off the bus it says 503."""
    assert came(gated_server) == ["status 503"], str(gated_server)
    assert gated_server.status == 0, str(gated_server)


RUNS = ("turn", "denied", "child", "waiting", "endless", "crowded", "unanswered", "real_server", "gated_server")


@pytest.mark.parametrize("name", RUNS)
def test_nothing_left_the_machine(name: str, request: pytest.FixtureRequest) -> None:
    assert request.getfixturevalue(name).egress == []


@pytest.mark.parametrize("name", RUNS)
def test_nothing_is_left_running(name: str, request: pytest.FixtureRequest) -> None:
    assert request.getfixturevalue(name).left_running == []
