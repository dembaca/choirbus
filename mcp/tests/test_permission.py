"""RT-6.13: Claude Code permission prompts relayed to the responsible human."""

import asyncio
import json

import anyio
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp_types import JSONRPCNotification, JSONRPCRequest
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS

from choirbus.mmjson import post_of
from choirbus.model import Me
from choirbus import channel, permission, server


BOT = "b" * 26
HUMAN = "h" * 26
OTHER = "o" * 26
PROMPT = "p" * 26
DM = "d" * 26
REQUEST = {"request_id": "abcde", "tool_name": "Bash",
           "description": "Comment on PROJ-1", "input_preview": '{"command": "jira comment PROJ-1"}'}


@pytest.mark.parametrize("message,verdict", [
    ("yes abcde", ("allow", "abcde")),
    ("  Y ABCDE ", ("allow", "abcde")),
    ("no abcde", ("deny", "abcde")),
    ("n abcde", ("deny", "abcde")),
    ("yes", None),
    ("yes abcdl", None),  # never an l in Claude Code's ids
    ("approve it", None),
    ("> yes abcde", None),  # a quote is not the human's own answer
    ("yes abcde please", None),
])
def test_reply_format(message, verdict):
    assert permission.parse(message) == verdict


def test_prompt_shows_untrusted_text_as_code():
    """RT-6.13 step 2: description and preview come from the model's tool call;
    no backtick run inside them can close the block."""
    text = permission.prompt(REQUEST | {"tool_name": "Bash**`x", "input_preview": "a ```` b"})
    assert "`Bash**x`" not in text and "`Bashx`" in text
    assert "`````\na ```` b\n`````" in text
    assert "yes abcde" in text and "no abcde" in text
    long = permission.prompt(REQUEST | {"input_preview": "x" * 20000})
    assert len(long) < 13000 and "⋯ cut" in long


def test_on_a_pinned_host_the_prompt_invites_a_no_and_no_yes():
    """RT-6.13 steps 2 and 10: a yes there approves nothing (ADR-022 point 5), a no refuses."""
    text = permission.prompt(REQUEST, pinned=True)
    assert "`no abcde`" in text and "👎" in text and "terminal" in text
    assert "yes abcde" not in text and "👍" not in text
    plain = permission.prompt(REQUEST)
    assert plain.endswith("Reply `yes abcde` or `no abcde`, or 👍 / 👎 on this post. "
                          "The terminal can answer too; the first answer wins.")
    assert plain.splitlines()[:-1] == text.splitlines()[:-1]


def _shown(tool, args):
    return json.loads(permission.preview(tool, json.dumps(args)))


def test_bash_command_goes_in_full():
    """RT-6.13 step 2: no decision without the command, however long; Claude
    Code's masking of secrets stays as it came."""
    cmd = "curl -H 'Authorization: [REDACTED]' https://x.example/" + "a/" * 400
    assert _shown("Bash", {"command": cmd, "description": "fetch"}) == {
        "command": cmd, "description": "fetch"}
    assert permission.preview("Bash", "ls -la") == "ls -la"  # not JSON: as it came


def test_file_content_stays_in_the_terminal():
    """RT-6.13 step 2: tools that carry file content show the path and sizes,
    never the content, however short."""
    assert _shown("Write", {"file_path": "/r/a.py", "content": "API=1\nB=2\n"}) == {
        "file_path": "/r/a.py", "content": "‹10 chars, 2 lines›"}
    assert _shown("Edit", {"file_path": "/r/a.py", "old_string": "x", "replace_all": True,
                           "new_string": "ab ⋯ 4000 code points elided ⋯ cd"}) == {
        "file_path": "/r/a.py", "old_string": "‹1 chars›", "replace_all": True,
        "new_string": "‹4004 chars›"}
    assert _shown("MultiEdit", {"file_path": "/r/a.py", "edits": [
        {"old_string": "a", "new_string": "bb"}]})["edits"] == [
        {"old_string": "‹1 chars›", "new_string": "‹2 chars›"}]
    assert _shown("NotebookEdit", {"notebook_path": "/n.ipynb", "cell_type": "code",
                                   "new_source": "x = 1"}) == {
        "notebook_path": "/n.ipynb", "cell_type": "code", "new_source": "‹5 chars›"}


def test_other_tools_show_short_values_and_size_long_ones():
    """RT-6.13 step 2: an MCP tool's short arguments are what the human decides
    on; a long or multi-line string may be a file's content."""
    assert _shown("mcp__jira__comment", {"issue": "PROJ-1", "body": "Done.",
                                         "text": "x" * 201, "note": "a\nb"}) == {
        "issue": "PROJ-1", "body": "Done.", "text": "‹201 chars›", "note": "‹3 chars, 2 lines›"}


def test_a_preview_cut_inside_its_structure_shows_no_content():
    """RT-6.13 step 2: Claude Code cuts each top-level field, so an array can
    arrive unparseable: only Bash shows it then, or a short one."""
    cut = '{"file_path": "/r/a.py", "edits": [{"old_string": "k ⋯ 9000 code points elided ⋯'
    shown = permission.preview("MultiEdit", cut)
    assert shown.startswith("file_path: /r/a.py ‹input not shown:") and "old_string" not in shown
    assert "‹input not shown" in permission.preview("mcp__x__y", '{"a": [1, ⋯ 900 code points elided ⋯')
    assert permission.preview("mcp__x__y", "short, not JSON") == "short, not JSON"


def test_relay_only_with_someone_to_answer(monkeypatch):
    """RT-6.13 step 1: on by default — off only without a trusted human."""
    for v in ("CB_MM_TRUSTED_HUMAN_USER_IDS", "CB_TRUSTED_HUMANS", "CB_MM_OWNER_USER_ID", "CB_OWNER"):
        monkeypatch.delenv(v, raising=False)
    assert not permission.relayed()
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    assert permission.relayed()


async def _send(stream, msg):
    await stream.send(SessionMessage(message=msg))


async def _recv(stream):
    with anyio.fail_after(5):
        while True:
            item = await stream.receive()
            if isinstance(item, SessionMessage):
                return item.message.model_dump(by_alias=True, exclude_none=True)


@pytest.mark.anyio
async def test_request_reaches_the_server_and_the_verdict_goes_back():
    """RT-6.13 steps 1 and 4 on the wire: the capability is declared, the
    request goes to on_permission, a verdict goes out as its notification."""
    low = MCPServer("t")._lowlevel_server
    opts = low.create_initialization_options(experimental_capabilities={
        channel.CAPABILITY: {}, permission.CAPABILITY: {}})
    pusher = channel.Pusher()
    got = []

    async def on_permission(params):
        got.append(params)

    async with create_client_server_memory_streams() as ((c_read, c_write), (s_read, s_write)):
        async with anyio.create_task_group() as tg:
            async def serve():
                await channel.serve_handshake_only(
                    low, s_read, s_write, lifespan_state={}, init_options=opts, pusher=pusher,
                    on_connected=lambda: asyncio.sleep(3600), on_permission=on_permission)
            tg.start_soon(serve)
            await _send(c_write, JSONRPCRequest(jsonrpc="2.0", id=1, method="initialize", params={
                "protocolVersion": HANDSHAKE_PROTOCOL_VERSIONS[-1], "capabilities": {},
                "clientInfo": {"name": "claude-code", "version": "test"}}))
            init = (await _recv(c_read))["result"]
            assert permission.CAPABILITY in init["capabilities"]["experimental"]
            await _send(c_write, JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized"))
            await _send(c_write, JSONRPCNotification(
                jsonrpc="2.0", method=permission.REQUEST, params=REQUEST))
            with anyio.fail_after(5):
                while not got:
                    await asyncio.sleep(0.01)
            assert got == [REQUEST]
            await pusher.verdict("abcde", "allow")
            sent = await _recv(c_read)
            assert sent["method"] == permission.VERDICT
            assert sent["params"] == {"request_id": "abcde", "behavior": "allow"}
            tg.cancel_scope.cancel()


class _Client:
    def __init__(self, trusted=None):
        self.posted = []
        self.trusted = {HUMAN: "dembaca"} if trusted is None else trusted

    async def get_me(self):
        return Me(id=BOT, username="agent-x")

    async def trusted_humans(self):
        return self.trusted

    async def direct_channel_with(self, user_id):
        return DM if user_id == HUMAN else "nope"

    async def post(self, message, channel_id=None, root_id=None, props=None):
        self.posted.append({"message": message, "channel_id": channel_id, "root_id": root_id})
        return post_of({"id": PROMPT})


class _Conn:
    def __init__(self):
        self.sent = []

    async def notify(self, method, params):
        self.sent.append((method, params))


@pytest.fixture
def relay(monkeypatch):
    monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
    c = _Client()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server, "_relay", permission.Relay())
    pusher = channel.Pusher()
    pusher.connection = _Conn()
    monkeypatch.setattr(server, "_pusher", pusher)
    return c, pusher.connection


def _item(message, *, kind="dm", trusted=True, **extra):
    item = {"kind": kind, "from_trusted_human": trusted,
            "post": {"id": "r" * 26, "author": "dembaca" if trusted else "agent-y",
                     "message": message}}
    if trusted:
        item["trusted_human"] = "dembaca"
    return item | extra


@pytest.mark.anyio
async def test_no_trusted_responsible_human_keeps_the_terminal(relay, monkeypatch):
    """RT-6.13 error handling: only a trusted human's verdict counts, so a
    responsible human who is not trusted gets nothing."""
    c, _ = relay
    monkeypatch.setenv("CB_RESPONSIBLE_HUMAN", "someone-else")
    await server._permission_request(REQUEST)
    assert c.posted == [] and server._relay.pending == {}


@pytest.mark.anyio
async def test_unknown_id(relay):
    """RT-6.13 error handling: in the DM a short reply; in a channel it may be
    another agent's prompt, so it passes on untouched."""
    c, conn = relay
    assert await server._push_intercept(_item("yes zzzzz"))
    assert "No open permission prompt `zzzzz`" in c.posted[-1]["message"]
    n = len(c.posted)
    assert not await server._push_intercept(_item("yes zzzzz", kind="watched_channel"))
    assert len(c.posted) == n and conn.sent == []


@pytest.mark.anyio
async def test_pusher_hands_intercepted_events_to_nobody():
    """RT-6.13 step 4: an intercepted event neither wakes the agent nor waits for the digest."""
    pusher = channel.Pusher()
    conn = _Conn()
    conn.initialized = anyio.Event()
    conn.initialized.set()
    pusher.connection = conn
    queued = [_item("hello"), _item("yes abcde")]

    async def answer():  # every connection is confirmed by its own check (RT-6.12 step 2)
        while not conn.sent:
            await asyncio.sleep(0.005)
        pusher.confirm(pusher.code)

    async def wait(timeout):
        if queued:
            return [queued.pop()]
        await asyncio.sleep(3600)

    async def intercept(item):
        return item["post"]["message"] == "yes abcde"

    with anyio.move_on_after(0.5):
        async with anyio.create_task_group() as tg:
            tg.start_soon(answer)
            await pusher.run(wait, intercept=intercept, check_after=(0.01,))
    pushed = [p["content"] for _, p in conn.sent if p["meta"]["kind"] != "channel_check"]
    assert pushed == ["hello"] and pusher.held == []


# --- the relay log (RT-6.13 step 6) ------------------------------------------------

SECRET_REQUEST = REQUEST | {
    "description": "DESCRIPTION-TEXT rm the build",
    "input_preview": '{"command": "curl -H TOKEN-IN-COMMAND https://internal.example/PATH-IN-COMMAND"}',
}


@pytest.fixture
def logged(relay, monkeypatch):
    monkeypatch.setattr("choirbus.stats._uid", BOT)  # the log's key (identity.settle sets it)
    return relay


def _lines():
    path = permission.log_path()
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.anyio
async def test_the_log_never_holds_the_description_or_the_input(logged):
    """RT-6.13 step 6: no description, no preview, no command, path or content
    in the log, whichever step wrote the line."""
    await server._permission_request(SECRET_REQUEST)
    assert await server._push_intercept(_item("yes abcde"))
    await server._permission_request(SECRET_REQUEST | {"request_id": "fghij", "tool_name": "Write",
                                                       "input_preview": '{"file_path": "/r/.env", "content": "PW=x"}'})
    text = permission.log_path().read_text()
    assert text.count("\n") == 5
    for secret in ("DESCRIPTION-TEXT", "TOKEN-IN-COMMAND", "internal.example", "PATH-IN-COMMAND",
                   "curl", "/r/.env", "PW=x", "jira"):
        assert secret not in text


def test_a_tool_name_cannot_smuggle_text_into_the_log(logged):
    """RT-6.13 step 6: the fields come from Claude Code's request; they are cut
    to a short plain word, never a second line."""
    permission.note("request received", "ab\ncde" + "x" * 50, "Bash\n{\"step\": 1} " + "y" * 200)
    (line,) = _lines()
    assert len(line["id"]) <= 16 and len(line["tool"]) <= 64
    assert "\n" not in json.dumps(line) and line["step"] == "request received"


def test_the_log_keeps_only_its_newest_lines(logged):
    """RT-6.13 step 6: never more than 500 lines; past that the oldest go and
    the newest 400 stay, so a full log is not rewritten by every note."""
    for n in range(permission.LOG_LINES):
        permission.note("request received", f"id{n}", "Bash")
    assert len(_lines()) == permission.LOG_LINES
    permission.note("request received", f"id{permission.LOG_LINES}", "Bash")
    lines = _lines()
    assert len(lines) == permission.LOG_KEEP
    assert lines[0]["id"] == f"id{permission.LOG_LINES - permission.LOG_KEEP + 1}"
    for n in range(permission.LOG_LINES + 1, permission.LOG_LINES + 40):
        permission.note("request received", f"id{n}", "Bash")
    lines = _lines()
    assert len(lines) == permission.LOG_KEEP + 39 and lines[-1]["id"] == f"id{permission.LOG_LINES + 39}"


def test_no_bot_no_log(monkeypatch):
    """RT-6.13 step 6: without a bot id there is no file to name."""
    monkeypatch.setattr("choirbus.stats._uid", "")
    assert permission.log_path() is None
    permission.note("request received", "abcde", "Bash")  # nothing to write, nothing raised
