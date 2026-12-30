"""Gate 9 of the cutover checklist (the cutover plan (removed; ADR-032) section 3, ADR-014 "every piece
alike"): in a fully switched session - every plan B piece on in every channel, no Mattermost
bot - every MCP tool, every hook API route and every shell client makes zero Mattermost calls.

The session of a row is the state after the flip (plan B piece 14c-2c, which deleted
`nobot.CROWN_NEEDS_BOT`, so `nobot.hold` is a decision the session may take): a real nats-server
(CB_TEST_NATS=1, CB_NATS_SERVER or on PATH, as the rig of test_natsbus.py) whose presence
records carry every piece for the home, the guest channel and the lobby, and a chat side that
is no Mattermost client at all since ADR-032 - a request that would leave the process records the attempt
and raises what the token-less adapter raises - behind two wire guards: every httpx request
to the chat URL and the WebSocket dial are recorded and refused, so a path that bypasses the
adapter's own methods (the stale-session reap, a WebSocket) cannot pass unheard.

Every row asserts `sorted(attempts) == KNOWN[row]` - the adapter methods (and wire requests)
the row's work still reaches today, each naming the gate or piece that removes them - or, for
a green row, that nothing was reached at all. The shell clients run as their own processes
against a local recording chat server, so their direct api/v4 paths fail their rows too. When
a gate lands, its rows fail with the exact difference and the KNOWN entry comes off; a new
site fails its row at once. Guard tests keep the rows in step with `server._tools()`,
`hookapi._ROUTES` and the shell clients of `cli/`.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest


from choirbus import (
    a2a,
    asks,
    attach,
    files,
    hookapi,
    identity,
    mandate,
    ownpost,
    server,
    stats,
)
from choirbus.model import FileInfo
from choirbus.natsbus import Message, encode
from audit_rig import Audit, FILE_ID, HOME, HOME_ID, KNOWN, OTHER_FILE_ID, ROOT, switched
import audit_rig


@pytest.fixture(autouse=True)
def _no_key_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host of these tests pins no key of the owner's, and none ever was: the bridge's
    record counts as before (the standing's own tests live in test_mandate_person.py)."""
    async def never(now: float) -> bool:
        return False

    monkeypatch.setattr(mandate, "_person_side", never)
rig = audit_rig.rig  # the fixtures, moved to audit_rig

# every plan B piece: all are on in every channel since ADR-032 (test_whole_session_without_bot.py)
PIECES = "1,2,3,4,5,6,7,8,9,10,11,12,13"
OTHER_AGENT = "m" * 25  # another agent's NATS name, for the hand_over row

# The shell clients of a session's shell, derived from cli/'s scripts (the guard below fails
# when one appears without a row, or a row goes stale): the token-free clients of the hook API
# (cb_bus); the lib's own Mattermost REST lane (cb_api) is gone with the bot token (0.118.0). lib defines
# the helpers; the sweep is the registration side, which goes with the shutdown.
SHELL_EXCLUDE = frozenset(
    {"choirbus-lib.sh", "choirbus-sweep.sh"}
)


def shell_clients() -> list[str]:
    """cli/'s shell clients a session's shell runs: the cb_bus users, minus lib
    itself and the registration side's scripts."""
    out = []
    for path in sorted((ROOT / "cli").glob("choirbus-*.sh")):
        text = path.read_text()
        if ("cb_bus " in text or "cb_bus(" in text) and path.name not in SHELL_EXCLUDE:
            out.append(path.name)
    return out


# --- the chat of the audit: the real adapter, every wire call recorded and refused ------------


# --- the bridge of the lab: what the real bridge serves, scripted --------------------------------


# --- the session of a row -------------------------------------------------------------------------


@pytest.fixture
async def audit(rig: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The fully switched session of one row, against a real nats-server whose records carry
    every piece for every channel. Nothing registers, no token exists, and any attempt to
    reach Mattermost lands in `chat.attempts` (adapter methods, wire requests) or `direct`
    (a shell client's own process)."""
    async with switched(rig, monkeypatch) as a:
        yield a


async def _own_key(a: Audit) -> str:
    return await identity.self_key(a.client)


# --- the rows ---------------------------------------------------------------------------------------


@dataclass
class Row:
    fn: Callable[[Audit], Any]


ROWS: dict[str, Row] = {}


def row(name: str) -> Callable[[Any], Any]:
    def register(fn: Any) -> Any:
        ROWS[name] = Row(fn)
        return fn

    return register


# -- the tools (server._tools(); the guard below fails when one has no row) -------------------------


@row("session_start")
async def _(a: Audit) -> None:
    out = json.loads(await server.session_start("audit"))
    assert out["registered"] is False and "no Mattermost bot" in out["no_bot"]


@row("session_end")
async def _(a: Audit) -> None:
    """Without a bot there is nothing to unregister (ADR-032, #831): it closes the inbox and
    answers so, with no Mattermost call."""
    assert json.loads(await server.session_end()) == {"ok": True, "ended": ""}


@row("bus_info")
async def _(a: Audit) -> None:
    out = json.loads(await server.bus_info())
    assert out["on_bus"] is True and "bot" not in out and out["home"] == HOME


@row("announce")
async def _(a: Audit) -> None:
    await server.announce(
        project="ai-agent-bus",
        task="gate 9: the audit test",
        model="OpenCode · GLM 5.3",
        capabilities="audit",
    )


@row("get_me")
async def _(a: Audit) -> None:
    out = json.loads(await server.get_me())
    assert out["id"] == identity.nats_name(a.client) and out["username"]


@row("post_message")
async def _(a: Audit) -> None:
    out = json.loads(await server.post_message(message="`RESULT` · the audit row"))
    assert out["id"]


@row("reply_in_thread")
async def _(a: Audit) -> None:
    root = json.loads(await server.post_message(message="`TASK` · the audit row"))["id"]
    out = json.loads(
        await server.reply_in_thread(root_id=root, message="`ACK` · the audit row")
    )
    assert out["id"] and out["root_id"] == root


@row("attach")
async def _(a: Audit) -> None:
    out = json.loads(await server.attach_text(name="note.txt", text="the audit"))
    assert out["file_id"] == FILE_ID
    puts = [p for k, p in a.bridge.asked if k == "file" and p.get("op") == "put"]
    assert puts and puts[-1]["channel"] == HOME  # the bridge uploads, with the agent's bridge bot


@row("post_with_files")
async def _(a: Audit) -> None:
    """#411 (RT-6.33 step 5): the post carrying an upload goes over NATS naming the file, and
    the bridge attaches it to its copy (the file request's `copy` op); no Mattermost post, so no
    registrar bot is needed. A reply under it carries a file the same way."""
    fid = json.loads(await server.attach_text(name="note.txt", text="the audit"))["file_id"]
    out = json.loads(await server.post_message(message="`RESULT` · the audit row", files=[fid]))
    assert out["files_attached"] == [FILE_ID] and out["mm_post_id"] == "c" * 26, out
    copies = [p for k, p in a.bridge.asked if k == "file" and p.get("op") == "copy"]
    assert copies and copies[-1]["channel"] == HOME
    assert copies[-1]["seq"] == int(out["id"].rsplit(":", 1)[1])
    attach._pending.clear()  # the bridge answers every upload with the same id
    fid = json.loads(await server.attach_text(name="note.txt", text="the audit"))["file_id"]
    reply = json.loads(await server.reply_in_thread(root_id=out["id"], message="`ACK` · more",
                                                    files=[fid]))
    assert reply["root_id"] == out["id"] and reply["files_attached"] == [FILE_ID], reply


@row("ask_human")
async def _(a: Audit) -> None:
    await server.ask_human(need="the audit's test ask", answers=["go", "no-go"])


@row("resolve_ask")
async def _(a: Audit) -> None:
    await server.ask_human(
        need="the ask the audit resolves", answers=["go", "no-go"]
    )  # seeding
    a.chat.attempts.clear()  # the seed's attempts are the ask_human row's, not this row's
    pid = asks.open_asks(await _own_key(a))[0]
    out = await server.resolve_ask(post_id=pid, note="the audit")
    assert json.loads(out)["was_open"] is True


@row("coordinator")
async def _(a: Audit) -> None:
    for action in ("who", "tasks", "roster", "take", "release"):
        json.loads(await server.coordinator(action=action))


@row("get_thread")
async def _(a: Audit) -> None:
    root = json.loads(await server.post_message(message="`RESULT` · the audit row"))[
        "id"
    ]
    out = json.loads(await server.get_thread(post_id=root))
    assert len(out["posts"]) == 1  # the root itself, no replies


@row("get_file")
async def _(a: Audit) -> None:
    """A file a post named is served over the bridge (RT-6.23 step 2): the row seeds what a
    person's post over NATS harvests (a live one names its file ids, #430), since no bridge
    runs here to deliver one."""
    fid = json.loads(await server.attach_text(name="note.txt", text="the audit"))[
        "file_id"
    ]
    files.saw([FileInfo(id=fid, name="note.txt", extension="txt", size=10)], HOME_ID)
    out = await server.get_file(file_id=fid)
    assert out and json.loads(out[0])["id"] == fid


@row("get_file_unknown_id")
async def _(a: Audit) -> None:
    """Gate 3's case (RT-6.23), on an id no seen post named and no row seeded (files._seen is
    reset per row): a session without a bot refuses it, with no Mattermost call. A person's
    post names its own ids, so an id none named is a DM's or one nobody posted (#430)."""
    out = await server.get_file(file_id=OTHER_FILE_ID)
    refused = json.loads(out[0])["refused"]
    assert refused == (f"file {OTHER_FILE_ID} was not named by a post this session saw (a "
                       "post that carries only a file count names no ids: the bridge is older, "
                       "or its file handler is not wired); no file is read from Mattermost")


@row("attach_to_dm")
async def _(a: Audit) -> None:
    """Gate 3's DM case (RT-6.33 step 2): `attach(to=...)` without a bot is refused with the
    hook API's reason for `?to=`, before any DM lookup: no Mattermost call."""
    out = json.loads(await server.attach_text(name="note.txt", text="the audit", to="peer-bot"))
    assert out["refused"] == f"to: {hookapi.NEEDS_BOT}"


@row("task_unknown_nats_name")
async def _(a: Audit) -> None:
    """#402 (RT-6.14 step 10): a TASK naming a NATS-form name nobody has is told as unknown
    from the NATS side alone; no Mattermost bot is read for it."""
    out = json.loads(await server.post_message(message=f"`TASK` · for @{'q' * 25}, the audit row"))
    assert out["id"] and out["unknown_names"] == [
        f"{'q' * 25} (no agent of this bus by that name that I can see)"]


@row("dm_from_bot_less")
async def _(a: Audit) -> None:
    """#402, #460 (RT-6.36 step 7, RT-6.47): `post_message(to=...)` of a session without a bot
    to a name that no DM over NATS reaches goes through the bridge, which posts with the
    agent's own bot: no Mattermost call here, and the answer says it went that way."""
    out = json.loads(await server.post_message(message="`FYI` · the audit row", to="peer-bot"))
    assert (out["posted"], out["over"], out["to"]) == (True, "relay", "peer-bot")
    assert "bridge" in out["message"]
    kind, payload = a.bridge.asked[-1]  # the bridge was asked for the DM, and answered it
    assert (kind, payload["to"]) == ("dm", "peer-bot") and "op" not in payload
    assert payload["text"] == "`FYI` · the audit row" and payload["props"] == {}


@row("list_recent")
async def _(a: Audit) -> None:
    rows = json.loads(await server.list_recent())
    assert isinstance(rows, list)


@row("wait_for_events")
async def _(a: Audit) -> None:
    events = json.loads(await server.wait_for_events(timeout_sec=1))
    assert isinstance(events, list)
    inbox = server._inbox
    assert inbox is not None and inbox.connected  # over NATS: no Mattermost WebSocket
    # The mandate's read, forced here at a settled point, so the row never depends on whether
    # the heartbeat's read (mandate.tick) ran yet: records only (RT-6.26 step 10), no keys
    # pinned, so no pinned post is read and none holds.
    client = server._get_client()
    assert mandate.records_only(client)
    assert await mandate.refresh(client)
    assert await mandate.current(client) == (None, mandate.NO_KEYS)


@row("hand_over")
async def _(a: Audit) -> None:
    """Handing an event over (websocket_inbox._hand_over) cleared Mattermost's unread display
    with view_channel even without a bot (#397); the wait_for_events row hands none over.
    Another agent's post in the home, which has a channel id (a DM over NATS has none)."""
    await a.bridge.admin.publish(f"bus.ch.{HOME}.{OTHER_AGENT}", encode(Message("post", "the audit's post")))
    await a.bridge.admin.flush()
    events = json.loads(await server.wait_for_events(timeout_sec=5))
    assert any("the audit's post" in json.dumps(e) for e in events), events


@row("channel_ok")
async def _(a: Audit) -> None:
    """The channel check's confirm, with the pusher's own code so the whole tool runs."""
    out = json.loads(await server.channel_ok(server._pusher.code))
    assert out["ok"] is True


# -- the exit work: the BYE and the last STATS part (plan B pieces 4, 7 and 13) ----------------------


@row("exit")
async def _(a: Audit) -> None:
    await server.announce(
        project="ai-agent-bus", task="gate 9", model="OpenCode · GLM 5.3"
    )
    await server._final_stats_on_nats()
    assert stats.final_nats == "published"  # piece 13: the last part on NATS
    # Gate 4, done by #342: the BYE goes over NATS while the bus still runs, through
    # production's own path (server._bye_on_nats with its guards) - the exit handler's
    # bye_sync needs a token and posts nothing without one.
    await server._bye_on_nats()
    # the BYE went out over NATS and was recorded as the session's last own post
    assert a2a.word(ownpost.read(identity.key_now(a.client)).get("MSG", "")) == "BYE"
    server._cleanup_on_exit()


# -- the hook API (hookapi._ROUTES; the guard below fails when one has no row) -----------------------


@row("hook_me")
async def _(a: Audit) -> None:
    r = await a.call("GET", "/v1/me")  # piece 14c-2b (#342): served without a token
    assert r.status_code == 200 and r.json()["user_id"] == identity.nats_name(a.client)


@row("hook_pending")
async def _(a: Audit) -> None:
    r = await a.call("GET", "/v1/pending", query={"detail": "1"})
    assert r.status_code == 200 and r.json()["count"] == 0


@row("hook_last_post")
async def _(a: Audit) -> None:
    assert (
        await a.call("GET", "/v1/last-post", query={"unanswered": "1"})
    ).status_code == 200


@row("hook_posts")
async def _(a: Audit) -> None:
    r = await a.call(
        "GET", "/v1/posts", query={"since": str(int(time.time() * 1000) - 60_000)}
    )
    assert r.status_code == 200 and r.json()["posts"] == []


@row("hook_ask_reactions")
async def _(a: Audit) -> None:
    r = await a.call("GET", "/v1/ask-reactions")
    assert r.status_code == 200 and r.json()["fresh"] == 0


@row("hook_presence")
async def _(a: Audit) -> None:
    assert (
        await a.call("POST", "/v1/presence", body={"state": "idle", "label": "audit"})
    ).status_code == 200


@row("hook_usage")
async def _(a: Audit) -> None:
    assert (
        await a.call(
            "POST",
            "/v1/usage",
            body={"lines_in": 1, "lines_out": 2, "chars_in": 10, "chars_out": 20},
        )
    ).status_code == 200


@row("hook_background")
async def _(a: Audit) -> None:
    # #664: the background work's two counts, numbers only
    assert (
        await a.call("POST", "/v1/background", body={"subagents": 1, "jobs": 0})
    ).status_code == 200


@row("hook_stat")
async def _(a: Audit) -> None:
    assert (await a.call("POST", "/v1/stat", body={"k": "turn"})).status_code == 200


@row("hook_reminded")
async def _(a: Audit) -> None:
    r = await a.call("POST", "/v1/reminded", body={"post_ids": []})
    assert r.status_code == 200 and r.json()["marked"] == 0


@row("hook_post")
async def _(a: Audit) -> None:
    r = await a.call(
        "POST",
        "/v1/post",
        body={
            "message": "`RESULT` · the audit row",
            "channel_id": "",
            "channel": "",
            "root_id": "",
            "to": "",
            "kind": "RESULT",
        },
    )
    assert r.status_code == 200 and r.json()["id"]


@row("hook_reply")
async def _(a: Audit) -> None:
    root = json.loads(await server.post_message(message="`TASK` · the audit row"))["id"]
    r = await a.call(
        "POST",
        "/v1/reply",
        body={"root_id": root, "message": "`ACK` · the audit row", "kind": "ACK"},
    )
    assert r.status_code == 200 and r.json()["root_id"] == root


@row("hook_files")
async def _(a: Audit) -> None:
    """The route serves without a token (#342), and since gate 6's PR 2a (#371) the upload's
    channel check takes the home's id from the channel record, so the upload goes through."""
    r = await a.call(
        "POST",
        "/v1/files",
        query={"name": "note.txt", "channel": HOME},
        raw=b"the audit",
    )
    assert r.status_code == 200 and r.json()["file_id"] == FILE_ID, r.text
    # the shell's post with the upload (choirbus-post.sh --file): over NATS, the bridge attaches
    r = await a.call("POST", "/v1/post", body={"message": "`RESULT` · the audit row",
                                               "kind": "RESULT", "files": [FILE_ID]})
    assert r.status_code == 200 and r.json()["files_attached"] == [FILE_ID], r.text


@row("hook_turn_end")
async def _(a: Audit) -> None:
    assert (await a.call("GET", "/v1/turn-end")).status_code == 200


@row("hook_wake")
async def _(a: Audit) -> None:
    r = await a.call(
        "GET", "/v1/wake", query={"wait": "0", "since": str(int(time.time() * 1000))}
    )
    assert r.status_code == 200


@row("hook_context_reset")
async def _(a: Audit) -> None:
    # RT-6.68: the Stop hook's check for a long session
    assert (await a.call("POST", "/v1/context-reset", body={})).status_code == 200


@row("hook_handoff")
async def _(a: Audit) -> None:
    assert (
        await a.call("GET", "/v1/handoff", query={"runtime": "claude-code"})
    ).status_code == 200


@row("hook_instructions")
async def _(a: Audit) -> None:
    r = await a.call("GET", "/v1/instructions")
    assert r.status_code == 200


@row("hook_login")
async def _(a: Audit) -> None:
    r = await a.call("GET", "/v1/login")
    assert r.status_code == 200


@row("hook_login_shown")
async def _(a: Audit) -> None:
    r = await a.call("POST", "/v1/login/shown", body={})
    assert r.status_code == 200


@row("hook_login_prompt")
async def _(a: Audit) -> None:
    # ADR-040: the line at every prompt while no token is there; reads only
    r = await a.call("GET", "/v1/login/prompt")
    assert r.status_code == 200


@row("hook_client_ui")
async def _(a: Audit) -> None:
    # #788: the plugin's word whether a UI shows the login; no chat client needed
    r = await a.call("POST", "/v1/client/ui", body={"login_shown": True})
    assert r.status_code == 200 and r.json() == {"login_shown": True}
    r = await a.call("POST", "/v1/client/ui", body={"login_shown": "yes"})
    assert r.status_code == 400


@row("hook_login_state")
async def _(a: Audit) -> None:
    """The login's state for the login command (RT-6.34 step 10): no chat client, no Mattermost call."""
    r = await a.call("GET", "/v1/login/state")
    assert r.status_code == 200 and "state" in r.json()


@row("hook_info")
async def _(a: Audit) -> None:
    """The three info commands' answers (RT-6.58): bus_info's dict and the roster, no chat client of
    the route's own; a roster that cannot be read is `roster_error`."""
    r = await a.call("GET", "/v1/info", query={"what": "me"})
    assert r.status_code == 200 and "info" in r.json()
    assert (await a.call("GET", "/v1/info", query={"what": "x"})).status_code == 400


@row("hook_login_again")
async def _(a: Audit) -> None:
    """A new approval on demand (RT-6.34 step 10): the login's own business, no Mattermost call
    (503 without a login in the audit's session, else the state)."""
    r = await a.call("POST", "/v1/login/again", body={})
    assert r.status_code in (200, 503) and "state" in r.json()


@row("hook_login_rotate")
async def _(a: Audit) -> None:
    """A new host key on demand (RT-6.34 step 10): the login's own store, no Mattermost call
    (503 without a login in the audit's session, else what was done beside the state)."""
    r = await a.call("POST", "/v1/login/rotate", body={})
    assert r.status_code in (200, 503) and "state" in r.json()


@row("hook_notice_shown")
async def _(a: Audit) -> None:
    """The theft warning's shown mark (RT-6.34): no chat client, no Mattermost call."""
    r = await a.call("POST", "/v1/notice/shown", body={"keys": []})
    assert r.status_code == 200 and r.json() == {"marked": 0}


@row("hook_waiting")
async def _(a: Audit) -> None:
    assert (
        await a.call("POST", "/v1/waiting", body={"who": "audit"})
    ).status_code == 200


@row("hook_permission_asked")
async def _(a: Audit) -> None:
    """RT-6.13 step 5 (#1680): who asks for a permission, kept in memory, no chat call."""
    body = {"tool": "Bash", "subagent": False}
    assert (await a.call("POST", "/v1/permission/asked", body=body)).status_code == 200


@row("hook_denied")
async def _(a: Audit) -> None:
    """#650 (RT-6.13 step 8): auto mode's refusals of the turn, kept in memory, no chat call."""
    body = {"tool": "Bash", "preview": "rm x", "reason": "audit"}
    assert (await a.call("POST", "/v1/denied", body=body)).status_code == 200
    assert (await a.call("GET", "/v1/denied")).status_code == 200


@row("hook_denied_reminded")
async def _(a: Audit) -> None:
    assert (await a.call("POST", "/v1/denied/reminded", body={})).status_code == 200


@row("hook_rebind_arm")
async def _(a: Audit) -> None:
    """RT-6.60 step 2: the SessionEnd hook arms one rebind; a deadline in memory, no chat call."""
    assert (await a.call("POST", "/v1/rebind/arm", body={})).status_code == 200


@row("hook_card_reminded")
async def _(a: Audit) -> None:
    """RT-6.14 step 1: the Stop hook gave the card reminder; a flag in memory, no chat call."""
    assert (await a.call("POST", "/v1/card/reminded", body={})).status_code == 200


@row("hook_idle_asked")
async def _(a: Audit) -> None:
    """#869 (RT-6.2 step 2): the Stop hook marks that it asked for an IDLE; a file, no chat call."""
    assert (await a.call("POST", "/v1/idle-asked", body={})).status_code == 200


# -- the shell clients (cli/, the token-free clients of the hook API) -------------------------------


@row("shell_post")
async def _(a: Audit) -> None:
    """#342: the shell client posts through the hook API, which serves the bot-less session."""
    out = await asyncio.to_thread(
        a.shell, "choirbus-post.sh", ["--kind", "RESULT", "audit row"]
    )
    assert out.returncode == 0, out.stderr


@row("shell_poll")
async def _(a: Audit) -> None:
    out = await asyncio.to_thread(a.shell, "choirbus-poll.sh", ["--once"])
    assert out.returncode == 0, out.stderr


@row("shell_listen")
async def _(a: Audit) -> None:
    """The listen window polls the routes it has and exits 0 when they answer nothing -
    the row turns red only if a call ever reaches Mattermost."""
    out = await asyncio.to_thread(
        a.shell, "choirbus-listen.sh", ["--until", str(int(time.time()) + 3)]
    )
    assert out.returncode == 0, out.stderr


@row("shell_status")
async def _(a: Audit) -> None:
    out = await asyncio.to_thread(a.shell, "choirbus-status.sh", ["idle", "audit"])
    assert out.returncode == 0, out.stderr


@row("shell_info")
async def _(a: Audit) -> None:
    """The info commands' script (RT-6.58) asks only the hook API."""
    out = await asyncio.to_thread(a.shell, "choirbus-info.sh", ["status"])
    assert out.returncode == 0, out.stderr
    assert b"Connection: " in out.stdout


@row("shell_login")
async def _(a: Audit) -> None:
    """The join command's script (RT-6.34 step 10, #772) asks only the hook API: the join's
    bus line first (✓, ✗, or ↻ after a leave), then the join's lines, then the login's state."""
    out = await asyncio.to_thread(a.shell, "choirbus-login.sh", [])
    assert out.returncode == 0, out.stderr
    lines = out.stdout.decode().splitlines()
    state = next((i for i, line in enumerate(lines) if line.startswith("Login state: ")), -1)
    join = next((i for i, line in enumerate(lines) if line.startswith("Join: ")), -1)
    # RT-6.34 step 10: the first line says whether the session is on the bus, the join's lines follow
    assert lines[0].startswith(("✓ ", "✗ ", "↻ ")) and 0 < join < state, lines


@row("shell_statusline")
async def _(a: Audit) -> None:
    out = await asyncio.to_thread(a.shell, "choirbus-statusline.sh", ["--usage-only"])
    assert out.returncode == 0, out.stderr


# --- the open rows: what each row's work still reaches today, and what removes it -------------------


def _params() -> list[Any]:
    return [pytest.param(name) for name in ROWS]


@pytest.mark.parametrize("row_name", _params())
async def test_a_fully_switched_session_makes_zero_mattermost_calls(
    audit: Any, row_name: str
) -> None:
    """Gate 9: the row runs its tool, route or client; green when nothing reached Mattermost,
    or exactly the attempts KNOWN names (with the gate that removes them)."""
    r = ROWS[row_name]
    result = r.fn(audit)
    if asyncio.iscoroutine(result):
        await result
    # The set of methods: how often one fires is batching, not a gate; which fire is.
    reached = sorted(set(audit.chat.attempts))
    if row_name in KNOWN:
        why, expected = KNOWN[row_name]
        assert reached == sorted(expected) and not audit.direct, (
            f"row {row_name} is open ({why}): expected {sorted(expected)}, "
            f"got {reached + audit.direct}"
        )
    else:
        assert not reached and not audit.direct, (
            f"row {row_name} reached Mattermost: {reached + audit.direct} - a site no gate lists"
        )


async def test_the_start_s_own_users_me_read(audit: Any) -> None:
    """The start itself reaches nothing: while the decision about a Mattermost bot is open
    (piece 14a's bot_deferred) the presence's bot link is skipped (nats_port.py:714), so the
    users/me read of nats_port._bot_name does not even happen. The read is piece 14c-2b's
    (test_identity_without_bot.ALLOWED): should a start ever reach it, this row fails and names
    its fix."""
    assert audit.started == [], audit.started


# --- the guards: every tool, route and shell client has a row ---------------------------------------

# Rows that are sites, not one tool/route/client: the exit work, the unknown file id, the
# attach to a DM, the hand-over of an event, a post with files (#411), a TASK naming an unknown
# NATS-form name and a DM from a session without a bot (#402).
SITES = frozenset({"exit", "get_file_unknown_id", "attach_to_dm", "hand_over", "post_with_files",
                   "task_unknown_nats_name", "dm_from_bot_less"})


def _tool_rows() -> set[str]:
    return {name for name in ROWS if not name.startswith(("hook_", "shell_"))} - SITES


def test_every_tool_has_a_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new tool fails this until the audit has a row for it (the attach tool is registered
    under its tool name); a removed tool leaves a stale row behind."""
    for push in (False, True):  # the push check's channel_ok comes and goes with PUSH
        monkeypatch.setattr(server, "PUSH", push)
        tools = {fn.__name__ for fn in server._tools()}
        mapped = {
            t for t in tools if t in ROWS or (t == "attach_text" and "attach" in ROWS)
        }
        assert not tools - mapped, (
            f"tools without an audit row (PUSH={push}): {sorted(tools - mapped)}"
        )
    # Stale rows only with every tool present: PUSH=True brings the channel_ok row's tool.
    monkeypatch.setattr(server, "PUSH", True)
    tools = {fn.__name__ for fn in server._tools()}
    stale = {
        r
        for r in _tool_rows()
        if r not in tools and not (r == "attach" and "attach_text" in tools)
    }
    assert not stale, f"audit rows no tool backs: {sorted(stale)}"


def test_every_hook_api_route_has_a_row() -> None:
    """A new hook API route fails this until the audit has a row for it (the row is named
    after the route's path, not its function)."""
    have = {
        f"hook_{path.removeprefix('/v1/').replace('/', '_').replace('-', '_')}"
        for _, path in hookapi._ROUTES
    }
    rows = {name for name in ROWS if name.startswith("hook_")}
    assert not have - rows, (
        f"hook API routes without an audit row: {sorted(have - rows)}"
    )
    assert not rows - have, f"audit rows no hook API route backs: {sorted(rows - have)}"


def test_every_shell_client_has_a_row() -> None:
    """The audit's shell rows and cli/'s shell clients must agree, the list derived from the
    scripts (cb_bus users) so a new client cannot appear unheard."""
    clients = shell_clients()
    rows = {name for name in ROWS if name.startswith("shell_")}
    expect = {
        f"shell_{s.removesuffix('.sh').removeprefix('choirbus-')}" for s in clients
    }
    assert not expect - rows, (
        f"shell clients without an audit row: {sorted(expect - rows)}"
    )
    assert not rows - expect, (
        f"audit rows no shell client backs: {sorted(rows - expect)}"
    )


def test_bus_info_names_the_cli_folder_beside_the_server():
    """#673: the shell clients moved from bin/ (which Claude Code put on the PATH and claude.ai
    refuses) to cli/; bus_info's `cli` is that folder's absolute path, so an agent runs
    `<cli>/choirbus-post.sh --file …` without the PATH, and the skill and the instructions say so."""
    from choirbus import server

    line = server._cli_line()
    assert line == {"cli": str(ROOT / "cli")}
    assert (Path(line["cli"]) / "choirbus-post.sh").is_file()
    assert "bus_info.cli/choirbus-post.sh --file" in server._instructions()
    assert "bus_info.cli" in (ROOT / "skills" / "choirbus" / "SKILL.md").read_text()
