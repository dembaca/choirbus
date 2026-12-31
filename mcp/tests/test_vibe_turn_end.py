"""RT-6.69 the Vibe plugin's turn-end hook (vibe/hooks/turn-end.sh) and the one of the person's
wake loop (vibe/hooks/wake.sh) against the server's own hook API, with a stand-in only for the
chat behind it: no Vibe, no bus. The hooks in a real Vibe are checked in tests/vibe/."""

import asyncio
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from choirbus import hookapi, identity, unanswered, unread, usage
from choirbus.mmjson import post_of
from choirbus.model import UnreadChannel

from fakes import HookClient

ROOT = Path(__file__).resolve().parents[2]
UID = "u" * 26
OTHER = "o" * 26
ASKED = "a" * 26
#: The wake loop's title and instructions; Vibe joins them to its prompt.
LOOP = ("Choirbus wake", "Read what waits for you on the bus with wait_for_events and deal with it.")


@pytest.fixture(autouse=True)
def _the_session_has_its_name(monkeypatch):
    monkeypatch.setattr(identity, "nats_name", lambda client: UID)


@pytest.fixture
def waits(monkeypatch):
    """Channel → unread posts, as the inbox counts them."""
    rows = {}

    async def detail(client, got):
        return [{"id": r.channel.channel_id, "type": "D", "pending": r.waiting, "fyi": 0} for r in got]

    monkeypatch.setattr(hookapi, "queued", lambda: [unread.Pending(UnreadChannel(c), n, []) for c, n in rows.items()])
    monkeypatch.setattr(unread, "detail", detail)
    return rows


class Vibe:
    """Runs the hook as Vibe does: a payload on stdin, PLUGIN_ROOT and PLUGIN_DATA set."""

    def __init__(self, top: Path) -> None:
        self.project, self.data, self.home = top / "project", top / "data", top / "home"
        self.state = self.home / ".local/state/choirbus"
        for folder in (self.project, self.data, self.home):
            folder.mkdir()
        self.root = top / "plugin"
        shutil.copytree(ROOT / "vibe", self.root, ignore=shutil.ignore_patterns("skills"))
        # The folder the plugin serves, as the installer writes it into mcp.json: the hooks and
        # the server cut the same folder key from it (#532).
        config = json.loads((self.root / "mcp.json").read_text())
        config["mcpServers"]["choirbus-vibe"]["env"]["CB_WORKSPACE"] = str(self.project)
        (self.root / "mcp.json").write_text(json.dumps(config))
        self.python = sys.executable
        #: The Vibe process this hook runs under (#532): a hook reads it from $PPID alone, and
        #: this process is the parent of every hook it starts, so the two sides agree.
        self.pid = str(os.getpid())

    async def turn_ends(self, turn="t1", session="s1", parent=None):
        """The hook's answer, {} for none."""
        return await self.hook("turn-end.sh", {"hook_event_name": "post_agent", "session_id": session,
                                               "parent_session_id": parent,
                                               "turn_id": turn, "response_text": "SECRET-REPLY"})

    async def lets_through(self, prompt=None):
        """Whether a prompt reaches the model: a pass of the wake loop, unless another is given."""
        got = await self.hook("wake.sh", {"hook_event_name": "pre_agent", "session_id": "s1", "turn_id": "t1",
                                          "input_kind": "user",
                                          "prompt": "\n".join(LOOP) if prompt is None else prompt})
        assert not got or got["decision"] == "deny"
        return not got

    async def hook(self, script, payload):
        payload = {"cwd": str(self.project), **payload}
        hook = await asyncio.create_subprocess_exec(
            "/bin/sh", str(self.root / "hooks" / script), cwd=self.root,
            env={"PATH": os.environ["PATH"], "HOME": str(self.home), "PLUGIN_ROOT": str(self.root),
                 "PLUGIN_DATA": str(self.data), "CB_PLUGIN_PYTHON": self.python,
                 # no CB_VIBE_PID: the shell's hook-lib.sh takes the process for this session
                 # from $PPID alone, and that is this test's process (#532).
                 # neither may lead the hook away from its own server
                 "HTTP_PROXY": "http://127.0.0.1:9", "XDG_STATE_HOME": "/nowhere"},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(hook.communicate(json.dumps(payload).encode()), 20)
        assert (hook.returncode, err) == (0, b"")
        return json.loads(out) if out else {}

    def came(self, event="turn_end"):
        """What the log says came of each turn end, or of each pass of the loop ("wake")."""
        lines = (self.data / "log/events.jsonl").read_text()
        assert "SECRET-REPLY" not in lines
        return [e["payload"]["bus"] for e in map(json.loads, lines.splitlines()) if e["event"] == event]

    async def without_the_shell(self):
        """turn_end.py on its own, as no shell wraps it: it has no pid at all (#532)."""
        payload = {"hook_event_name": "post_agent", "session_id": "s1", "turn_id": "t1",
                   "response_text": "SECRET-REPLY", "cwd": str(self.project)}
        hook = await asyncio.create_subprocess_exec(
            sys.executable, "-IS", str(self.root / "hooks/turn_end.py"), cwd=self.root,
            env={"PATH": os.environ["PATH"], "HOME": str(self.home), "PLUGIN_ROOT": str(self.root),
                 "PLUGIN_DATA": str(self.data)},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(hook.communicate(json.dumps(payload).encode()), 20)
        assert (hook.returncode, err) == (0, b""), err
        return json.loads(out) if out else {}

    def kept(self):
        return list((self.data / "turn-end").glob("*"))

    def folder_key(self):
        """The first 16 hex of sha1 of the folder the plugin serves: what the hooks and the
        server hash into the name of this session's files (#532)."""
        return hashlib.sha1(str(self.project.resolve()).encode()).hexdigest()[:16]

    def point_at(self, port, key="k", pid=None):
        """An endpoint file as the server writes it, for a stand-in: keyed on the folder and the
        Vibe process (#532), never on the folder alone."""
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / f"endpoint-vibe-{self.folder_key()}-{pid or self.pid}.env").write_text(
            f"CB_BUS_ENDPOINT=http://127.0.0.1:{port}\nCB_BUS_KEY={key}\n")

    def folder_file(self, port, key="k"):
        """The file a server of an older release wrote: keyed on the folder, never this hook's."""
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / f"endpoint-{self.folder_key()}.env").write_text(
            f"CB_BUS_ENDPOINT=http://127.0.0.1:{port}\nCB_BUS_KEY={key}\n")


@pytest.fixture
def vibe(tmp_path):
    return Vibe(tmp_path)


@pytest.fixture
async def serve(vibe, monkeypatch):
    """The server's hook API for a chat client, its endpoint file written by itself."""
    monkeypatch.setenv("XDG_STATE_HOME", str(vibe.home / ".local/state"))
    monkeypatch.setenv("CB_WORKSPACE", str(vibe.project))
    # The server this fixture starts writes the file the hook reads (#532): keyed on this
    # process and this folder, and the hook takes the same process from its own $PPID.
    monkeypatch.setenv("CB_VIBE_PID", vibe.pid)
    hookapi._own_cache.clear()
    made = []

    async def start(client):
        async def get():
            return client

        api = hookapi.HookAPI(get)
        await api.start()
        made.append(api)
        return api

    yield start
    for api in made:
        await api.close()


def chat(*messages):
    """The work channel, newest first; the agent's own posts."""
    return HookClient(uid=UID, agents=(), reactions=None, posts=[
        {"id": f"p{n}", "user_id": UID, "message": m, "create_at": 2000 - n, "root_id": "", "type": "", "props": {}}
        for n, m in enumerate(messages)])


def asked_something():
    unanswered.add(UID, post_of({"id": ASKED, "user_id": OTHER, "message": "@me why?", "create_at": 1000,
                                 "root_id": "", "channel_id": "c", "type": "", "props": {}}),
                   channel="work", author="nova", dm=False)


async def test_what_waits_holds_the_turn_with_the_servers_words(vibe, serve, waits):
    """RT-6.69: unread messages hold the turn, three times at most; with nothing left it ends."""
    await serve(chat())
    waits["dm"] = 2
    got = await vibe.turn_ends()
    assert got["decision"] == "deny"
    assert got["reason"].startswith("You have 2 unread message(s) on the bus. Call wait_for_events")
    assert got["system_message"].endswith("Collecting 2 unread bus message(s)")
    assert waits == {"dm": 2}  # asked, not read
    waits.clear()
    assert await vibe.turn_ends() == {}
    assert vibe.came() == ["drain", "idle"]
    assert vibe.kept() == []


async def test_a_fourth_retry_is_never_asked_for(vibe, serve, waits):
    """RT-6.69: Vibe drops a fourth deny unseen, so the server is not asked then: a sign-off it
    would count as asked waits for the next turn."""
    await serve(chat("WORKING · on it"))
    waits["dm"] = 1
    assert [bool(await vibe.turn_ends()) for _ in range(4)] == [True, True, True, False]
    assert vibe.came() == ["drain"] * 3 + ["no retry left"]
    waits.clear()
    got = await vibe.turn_ends(turn="t2")
    assert got["reason"].startswith("Status due on the bus")
    assert await vibe.turn_ends(turn="t2") == {}


async def test_a_post_counts_as_told_only_once_the_model_read_it(vibe, serve, waits):
    """RT-6.69: the posts a reason names are marked at the next end of the same turn. A new turn
    without that end means Vibe dropped the retry or the person stopped it: asked again."""
    await serve(chat())
    asked_something()
    assert ASKED in (await vibe.turn_ends(turn="t1"))["reason"]
    assert [r["post_id"] for r in unanswered.due(UID)] == [ASKED]
    assert ASKED in (await vibe.turn_ends(turn="t2"))["reason"]
    assert await vibe.turn_ends(turn="t2") == {}
    assert unanswered.due(UID) == []
    assert vibe.came() == ["answer", "answer", "idle"]


async def test_a_mark_that_fails_does_not_repeat_the_reason(vibe, serve, waits, monkeypatch):
    await serve(chat())
    asked_something()
    monkeypatch.setattr(unanswered, "remind", lambda uid, ids: 0)
    assert await vibe.turn_ends()
    assert await vibe.turn_ends() == {}


async def test_sessions_keep_their_own_count(vibe, serve, waits):
    await serve(chat())
    waits["dm"] = 1
    for _ in range(3):
        assert await vibe.turn_ends(session="s1")
    assert await vibe.turn_ends(session="s2")
    assert await vibe.turn_ends(session="s1") == {}


async def test_the_server_is_found_by_the_vibe_process(vibe, serve, waits):
    """#532: the file is keyed on the Vibe process, so a session in a folder below still asks
    the project's server (the folder no longer names any file)."""
    await serve(chat())
    waits["dm"] = 1
    config = json.loads((vibe.root / "mcp.json").read_text())
    config["mcpServers"]["choirbus-vibe"]["env"]["CB_WORKSPACE"] = str(vibe.project)
    (vibe.root / "mcp.json").write_text(json.dumps(config))
    vibe.project = vibe.project / "below"
    vibe.project.mkdir()
    assert await vibe.turn_ends()


async def test_another_sessions_file_is_never_used(vibe, waits):
    """#532, RT-6.10: another Vibe session's file, and the folder-keyed one an older server
    wrote, are never this hook's: without its own file the hook is inert."""
    vibe.point_at(9, pid="9999")  # another Vibe session of the same project
    vibe.folder_file(9)  # a server of an older release
    waits["dm"] = 1
    assert await vibe.turn_ends() == {}
    assert vibe.came() == ["no server"]


async def test_without_a_pid_the_hook_stays_inert(vibe, waits):
    """#532: run without its shell (hook-lib.sh) the hook has no pid, and it reads none from
    anywhere else — never from the folder, which another session shares."""
    vibe.folder_file(9)
    waits["dm"] = 1
    got = await vibe.without_the_shell()
    assert got == {}
    assert vibe.came() == ["no server"]


async def test_a_forked_session_stays_off_the_bus(vibe, serve, waits):
    """#532: a fork runs in its parent's process, so the pid tie would hand it the parent's bus.
    It carries `parent_session_id` and stays off it, as a sub-agent does."""
    await serve(chat())
    waits["dm"] = 1
    assert await vibe.turn_ends(parent="p0") == {}
    assert vibe.came() == ["sub-agent"]


async def test_off_the_bus_the_turn_ends(vibe, serve, waits):
    """RT-6.69: no server, no bus session (503) and a key that is not the server's hold nothing."""
    waits["dm"] = 1
    assert await vibe.turn_ends() == {}
    api = await serve(None)
    assert await vibe.turn_ends() == {}
    vibe.point_at(api.endpoint.rsplit(":", 1)[1], key="another")
    assert await vibe.turn_ends() == {}
    assert vibe.came() == ["no server", "status 503", "status 401"]


@pytest.mark.parametrize("reply", [b"", b"no http at all", b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nnull",
                                   b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\n\r\n{\"action\": \"drain\""])
async def test_a_broken_answer_ends_the_turn(vibe, reply):
    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(reply)
        writer.close()

    async with await asyncio.start_server(answer, "127.0.0.1", 0) as stand_in:
        vibe.point_at(stand_in.sockets[0].getsockname()[1])
        assert await vibe.turn_ends() == {}
    assert vibe.came() == ["status 0"]


async def test_a_server_that_does_not_answer_ends_the_turn_in_the_hooks_time(vibe):
    """RT-6.69: within the 10 s of hooks.toml, so Vibe shows no failed hook."""
    gone = asyncio.Event()

    async def silent(reader, writer):
        await gone.wait()
        writer.close()

    async with await asyncio.start_server(silent, "127.0.0.1", 0) as stand_in:
        vibe.point_at(stand_in.sockets[0].getsockname()[1])
        began = time.monotonic()
        assert await vibe.turn_ends() == {}
        assert time.monotonic() - began < 9.5
        gone.set()
    assert vibe.came() == ["status 0"]


async def test_without_a_place_for_its_state_the_turn_ends(vibe, serve, waits):
    """RT-6.69: uncounted retries could loop, so none is asked for."""
    await serve(chat())
    waits["dm"] = 1
    (vibe.data / "turn-end").write_text("in the way")
    assert await vibe.turn_ends() == {}
    assert vibe.came()[0].startswith("failed: ")


async def test_a_state_folder_that_is_a_link_is_not_followed(vibe, serve, waits):
    await serve(chat())
    waits["dm"] = 1
    moved = vibe.home / "elsewhere"
    vibe.state.rename(moved)
    vibe.state.symlink_to(moved)
    assert await vibe.turn_ends() == {}
    assert vibe.came() == ["no server"]


# --- the wake loop: a prompt that Vibe's /loop repeats, refused while nothing waits -------------


def at_home(*messages):
    """The same in a home: the server wakes nobody without one."""
    client = chat(*messages)
    client.project_channel_name = "work"
    return client


async def test_a_pass_wakes_the_agent_only_while_something_waits(vibe, serve, waits):
    """RT-6.69: the pass is refused, then let through, and asking reads nothing."""
    await serve(at_home("IDLE · done"))
    assert not await vibe.lets_through()
    waits["dm"] = 1
    assert await vibe.lets_through()
    assert waits == {"dm": 1}
    waits.clear()
    assert not await vibe.lets_through()
    assert vibe.came("wake") == ["nothing", "dm", "nothing"]


@pytest.mark.parametrize("prompt", [
    "", LOOP[0], LOOP[1], "\n".join(LOOP) + " Now.", "Please: " + "\n".join(LOOP), " ".join(LOOP),
    "\n".join(LOOP).lower(), "/loop 5m " + "\n".join(LOOP), json.dumps({"prompt": "\n".join(LOOP)}), "\\n".join(LOOP)])
async def test_a_prompt_of_the_persons_own_goes_through_unasked(vibe, prompt):
    """RT-6.69: also one that quotes the loop's words, and with no server there."""
    assert await vibe.lets_through(prompt)
    assert not (vibe.data / "log").exists()


async def test_an_agent_that_has_not_signed_on_is_not_woken(vibe, serve, waits):
    """RT-6.69: the server's own gate (RT-6.2 step 3): no post in the home yet."""
    await serve(at_home())
    waits["dm"] = 1
    assert not await vibe.lets_through()
    assert vibe.came("wake") == ["nothing"]


async def test_in_doubt_a_pass_does_not_wake(vibe, serve, waits):
    """RT-6.69: no server, no bus session, another key; the next pass asks again."""
    waits["dm"] = 1
    assert not await vibe.lets_through()
    api = await serve(None)
    assert not await vibe.lets_through()
    port = api.endpoint.rsplit(":", 1)[1]
    vibe.point_at(port, key="another")
    assert not await vibe.lets_through()
    assert vibe.came("wake") == ["no server", "status 503", "status 401"]
    await serve(at_home("IDLE · done"))
    assert await vibe.lets_through()


async def test_a_pass_finds_the_folder_its_payload_names(vibe, serve, waits):
    """RT-6.69, #532: a hand install writes no CB_WORKSPACE into mcp.json, and Vibe runs a hook in
    the plugin's own folder — never the session's. The pass must ask about the folder its payload
    names (`cwd`), or `turn_end.server` looks for a file the session's server never wrote and the
    wake loop wakes nobody."""
    await serve(at_home("IDLE · done"))
    waits["dm"] = 1
    config = json.loads((vibe.root / "mcp.json").read_text())
    config["mcpServers"]["choirbus-vibe"]["env"].pop("CB_WORKSPACE", None)
    (vibe.root / "mcp.json").write_text(json.dumps(config))
    assert await vibe.lets_through()


@pytest.mark.parametrize("broken", ["wake.py", "hook-lib.sh", "hook_json.py"])
async def test_a_broken_hook_does_not_wake(vibe, serve, waits, broken):
    """RT-6.69: Vibe lets a prompt through when its hook fails, so this one never fails open."""
    await serve(at_home("IDLE · done"))
    waits["dm"] = 1
    (vibe.root / "hooks" / broken).write_text("exit 3 )")
    assert not await vibe.lets_through()


async def test_a_server_that_does_not_answer_refuses_the_pass_in_the_hooks_time(vibe):
    """RT-6.69: also one that keeps sending, each byte within the call's own timeout."""
    async def slow(reader, writer):
        try:
            while True:
                writer.write(b"HTTP/1.1 200 OK\r\n" if reader.at_eof() else b"H")
                await writer.drain()
                await asyncio.sleep(1)
        except ConnectionError:
            pass

    async with await asyncio.start_server(slow, "127.0.0.1", 0) as stand_in:
        vibe.point_at(stand_in.sockets[0].getsockname()[1])
        began = time.monotonic()
        assert not await vibe.lets_through()
        assert 8 < time.monotonic() - began < 14


async def test_a_pass_asks_what_came_since_the_last_turn_ended(vibe, serve, waits, monkeypatch):
    """RT-6.69: without a connected inbox the server goes by that time, so what the agent read
    in its last turn does not wake it again."""
    asked = []
    real = hookapi._wake_query
    monkeypatch.setattr(hookapi, "_wake_query", lambda query: asked.append(real(query)) or asked[-1])
    await serve(at_home("IDLE · done"))
    before = int(time.time() * 1000)
    await vibe.lets_through()
    await vibe.lets_through()
    assert before <= asked[0][0] == asked[1][0]
    ended = int(time.time() * 1000)
    await vibe.turn_ends()
    await vibe.lets_through()
    assert asked[2][0] >= ended
    assert all(time.time() < until < time.time() + 61 for _, until in asked)


def test_the_readme_gives_the_loops_words():
    """RT-6.69: what the person types into Vibe's form is what the hook compares with."""
    readme = (ROOT / "vibe/README.md").read_text()
    assert f"Title         {LOOP[0]}\n" in readme
    assert f"Instructions  {LOOP[1]}\n" in readme
    assert '"prompt": ' + json.dumps("\n".join(LOOP)) in (ROOT / "vibe/hooks/wake.sh").read_text()


# --- #1906 the context report of the turn-end hook -----------------------------------------


def make_context_session(root: Path, generation="0000000000000001", total=238021,
                         window=1048576) -> Path:
    """A session directory in Vibe 3.2.10's layout, with a conversation marker beside the
    numbers: nothing but the two numbers may leave it (#1906)."""
    session = root / "session"
    (session / "generations" / generation).mkdir(parents=True)
    (session / "CURRENT").write_text(json.dumps({"generation": generation, "session_id": "s1"}))
    (session / "generations" / generation / "projection-state.json").write_text(json.dumps({
        "session_api": {"agent_config": {"completion": {"context_window": window}}},
        "snapshot": {"session": {"contextUsage": {"totalTokens": total}},
                     "history": [{"text": "SECRET-CONVERSATION-MARKER"}]}}))
    return session


async def test_the_turn_end_reports_the_context_numbers(vibe, serve):
    """#1906: after its real work the existing hook posts {ctx, ctx_size} to /v1/usage, and
    nothing but the two numbers leaves Vibe's file — not into the log either."""
    usage.reset()
    await serve(chat())
    session = make_context_session(vibe.home / "sessions")
    got = await vibe.hook("turn-end.sh", {"hook_event_name": "post_agent", "session_id": "s1",
                                          "turn_id": "t1", "response_text": "SECRET-REPLY",
                                          "transcript_path": str(session)})
    assert got == {}
    last = usage.last()
    assert last is not None and last["ctx"] == 23.0 and last["ctx_size"] == 1048576
    lines = (vibe.data / "log/events.jsonl").read_text()
    assert "SECRET-CONVERSATION-MARKER" not in lines and "SECRET-REPLY" not in lines
    events = [json.loads(line) for line in lines.splitlines()]
    turn_ends = [e for e in events if e["event"] == "turn_end"]
    assert turn_ends[-1]["payload"]["ctx"] == "reported"


async def test_a_subagents_turn_reports_no_context(vibe, serve):
    """#1906: a sub-agent runs in its parent's process; its numbers are not the session's."""
    usage.reset()
    await serve(chat())
    session = make_context_session(vibe.home / "sessions")
    got = await vibe.hook("turn-end.sh", {"hook_event_name": "post_agent", "session_id": "s1",
                                          "parent_session_id": "p1", "turn_id": "t1",
                                          "response_text": "SECRET-REPLY",
                                          "transcript_path": str(session)})
    assert got == {}
    assert usage.last() is None


async def test_no_transcript_path_reports_no_context(vibe, serve):
    """#1906: without the session directory the hook sends nothing; the turn ends as before."""
    usage.reset()
    await serve(chat())
    assert await vibe.turn_ends() == {}
    assert usage.last() is None


async def test_an_unknown_layout_reports_no_context(vibe, serve):
    """#1906: fail closed — a file the reader does not know sends nothing, turn ends as before."""
    usage.reset()
    await serve(chat())
    session = make_context_session(vibe.home / "sessions")
    (session / "generations" / "0000000000000001" / "projection-state.json").write_text(
        json.dumps({"snapshot": {"session": {}}}))
    got = await vibe.hook("turn-end.sh", {"hook_event_name": "post_agent", "session_id": "s1",
                                          "turn_id": "t1", "response_text": "SECRET-REPLY",
                                          "transcript_path": str(session)})
    assert got == {}
    assert usage.last() is None


async def test_a_server_that_hangs_on_the_report_costs_a_second(vibe):
    """#1906: the report's call is capped at REPORT_SEC (1 s), as the Claude Code status line
    caps its background count (CB_BUS_MAX_TIME=1) — a server that answers the ask at once but
    never answers POST /v1/usage costs the turn about a second, not the 8 s the ask left."""
    answered = asyncio.Event()

    async def stand_in(reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            if head.startswith(b"GET"):
                body = json.dumps({"action": "idle"}).encode()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                             + str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
            else:  # POST /v1/usage: never answered
                await answered.wait()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except OSError:
                pass

    async with await asyncio.start_server(stand_in, "127.0.0.1", 0) as server:
        vibe.point_at(server.sockets[0].getsockname()[1])
        session = make_context_session(vibe.home / "sessions")
        began = time.monotonic()
        got = await vibe.hook("turn-end.sh", {"hook_event_name": "post_agent", "session_id": "s1",
                                              "turn_id": "t1", "response_text": "SECRET-REPLY",
                                              "transcript_path": str(session)})
        took = time.monotonic() - began
        answered.set()
    assert got == {}  # the ask was answered: the turn ends, not held
    assert 0.9 < took < 6  # the hang cost the cap, not the whole deadline (without it: ~8 s)
    assert vibe.came() == ["idle"]
    events = [json.loads(line) for line in (vibe.data / "log/events.jsonl").read_text().splitlines()]
    turn_ends = [e for e in events if e["event"] == "turn_end"]
    assert turn_ends[-1]["payload"]["ctx"] == "status 0"  # the call gave up, nothing reported
