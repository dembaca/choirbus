"""RT-6.2 end of a turn, RT-6.3 listen window ended by the human,
RT-6.4 bus unavailable (docs/arc42/06-runtime-view.md)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time

import pytest
from fakes import FakeEvents
from hook_rig import (CHANNEL, IN_PROJECT, IN_PROJECT_SWITCH, ME, OWNER, PROJECT, ROOT, TEAM, MmChat, hook_api,
                      presence_of)
from choirbus import a2a, contextreset, hookapi, login as login_mod, owners, ownpost, server, stall
from choirbus.websocket_inbox import WebSocketInbox

STOP = "hooks/stop-inbox-check.sh"
PROMPT = "hooks/turn-status.sh"


def turn_state(run) -> dict[str, int]:
    f = run.state_dir / f"turn-{ME}.env"
    if not f.exists():
        return {}
    return {k: int(v) for k, v in (l.split("=") for l in f.read_text().split())}


LISTEN = "cli/choirbus-listen.sh"


def window(run) -> dict[str, str]:
    f = run.state_dir / f"listen-{ME}.env"
    if not f.exists():
        return {}
    return dict(l.split("=", 1) for l in f.read_text().splitlines())


def set_window(run, **values) -> None:
    f = run.state_dir / f"listen-{ME}.env"
    f.parent.mkdir(parents=True, exist_ok=True)
    w = window(run) | {k: str(v) for k, v in values.items()}
    f.write_text("".join(f"{k}={v}\n" for k, v in w.items()))


def until_in(reason: str) -> int:
    return int(reason.split("--until ", 1)[1].split("`", 1)[0])


# --- RT-6.2 -------------------------------------------------------------------

def test_drain_blocks_at_most_three_times(mm, run):
    """RT-6.2 step 1: pending mentions/DMs block the stop, bounded per turn."""
    mm.unread_dm(2)
    for _ in range(3):
        r = run(STOP)
        assert r.blocked and "2 unread message(s)" in r.reason
    assert run(STOP).passed


def test_signoff_requested_once_per_turn(mm, run):
    """RT-6.2 step 2: a busy latest post asks for IDLE/BYE once, as a headline
    and a line each for done, open, next."""
    mm.own_post("HELLO working on x")
    r = run(STOP)
    assert r.blocked and "a headline `IDLE · <gist>` and a line each for `**done:**`" in r.reason and len(r.reason) < 800
    assert run(STOP).passed


def test_coordinators_signoff_counts_with_its_crown(mm, run):
    """RT-6.2 step 2, RT-6.6: the 👑 before a coordinator's IDLE is no new post."""
    mm.own_post("👑 IDLE · done: x · next: y")
    assert run(STOP, CB_LISTEN_SEC="0").passed


def test_signoff_from_a_server_without_signed_off(mm, run, monkeypatch):
    """RT-6.2 step 2 (reported 0.65.1): a server before 0.65.1 still runs after a
    plugin update and sends /v1/last-post without signed_off; the hook falls
    back to the old rule, an IDLE or BYE as the latest own post (👑 or not)."""
    from choirbus import hookapi

    async def old_last_post(client, query, body):
        at, message, _ = await hookapi._last(client, query, body)
        return 200, {"at": at, "message": message}

    monkeypatch.setitem(hookapi._ROUTES, ("GET", "/v1/last-post"), old_last_post)
    mm.own_post("👑 IDLE · done: x · next: y")
    assert run(STOP, CB_LISTEN_SEC="0").passed
    mm.own_post("PROGRESS · still going")
    r = run(STOP, CB_LISTEN_SEC="0")
    assert r.blocked and "IDLE" in r.reason
    # RT-6.14 step 2: since 0.65.4 the word is in backticks.
    mm.own_post("👑 `IDLE` · done: x\n\nnext: y")
    assert run(STOP, CB_LISTEN_SEC="0").passed


def test_no_window_after_a_bye_in_backticks(mm, run, monkeypatch):
    """RT-6.2 step 3, RT-6.14 step 2: a `BYE` (👑 or not) of this server process skips the window too."""
    monkeypatch.setattr(ownpost, "_here", "p")
    for bye in ("`BYE` · done", "👑 `BYE` · done"):
        mm.own_post(bye)
        r = run(STOP, **IN_PROJECT)
        assert r.passed and window(run) == {}, bye


def test_the_bye_of_an_earlier_process_opens_the_window(mm, run):
    """RT-6.2 step 3: after `claude --resume` the latest own post is the BYE of the server before: the session is
    back, so its first turn end listens, without asking for a sign-off."""
    last_post(run, "`BYE` · session ended without sign-off")
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and "choirbus-listen.sh" in r.reason
    assert presence_of(run)["STATE"] == "listening" and window(run)["UNTIL"] != "0"


BUS_PROMPT = json.dumps({"prompt": '<channel source="plugin:choirbus:choirbus" kind="dm">hi</channel>'})


def test_turn_woken_by_the_channel_needs_no_signoff(mm, run):
    """RT-6.12 step 6: a turn a channel push started answers the bus and needs
    no sign-off of its own; a turn the human started still asks for one, in
    words that fit a session the channel keeps reachable."""
    mm.own_post("Done, merged.", 1000)
    run.state_dir.mkdir(parents=True, exist_ok=True)
    (run.state_dir / f"channel-{ME}.env").write_text("CONFIRMED=1\n")
    assert run(PROMPT, stdin=BUS_PROMPT).code == 0
    assert run(STOP, **IN_PROJECT).passed
    assert run(PROMPT, stdin=json.dumps({"prompt": "fix the tests"})).code == 0
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and "Status due on the bus" in r.reason
    # Without a confirmed channel the tag proves nothing: sign off as usual.
    (run.state_dir / f"channel-{ME}.env").unlink()
    assert run(PROMPT, stdin=BUS_PROMPT).code == 0
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and "Status due on the bus" in r.reason


def test_a_channel_tag_counts_only_under_the_plugin_s_name(mm, run):
    """RT-6.12 step 6 (#64, #356): a tag from `plugin:choirbus:` starts a turn that is the bus's;
    one under a name before the rename (`mattermost-ai-agent-bus`, read until 0.112.0) no longer
    does, so that turn asks for its sign-off as any other."""
    mm.own_post("Done, merged.", 1000)
    run.state_dir.mkdir(parents=True, exist_ok=True)
    (run.state_dir / f"channel-{ME}.env").write_text("CONFIRMED=1\n")
    old = json.dumps({"prompt": '<channel source="plugin:mattermost-ai-agent-bus:mattermost-ai-agent-bus" '
                                'kind="dm">hi</channel>'})
    assert run(PROMPT, stdin=old).code == 0
    assert not run(STOP, **IN_PROJECT).passed
    new = json.dumps({"prompt": '<channel source="plugin:choirbus:choirbus" kind="dm">hi</channel>'})
    assert run(PROMPT, stdin=new).code == 0
    assert run(STOP, **IN_PROJECT).passed
    # Another plugin whose name merely ends in agent-bus is not the bus (review of #76).
    other = json.dumps({"prompt": '<channel source="plugin:my-agent-bus:x" kind="dm">hi</channel>'})
    assert run(PROMPT, stdin=other).code == 0
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and "Status due on the bus" in r.reason


def test_the_turn_is_reported_before_anything_else(run):
    """RT-6.6 step 1 (#64): the server counts a turn only from the prompt hook's working.
    It goes first, right after the session's key, so that nothing before it (the listener, the
    counters) can use up the hook's 5 s and leave a running turn unknown."""
    lines = (ROOT / PROMPT).read_text().splitlines()
    code = [n for n, ln in enumerate(lines) if ln.strip() and not ln.lstrip().startswith("#")]
    first_call = next(n for n in code if "cb_state_key" in lines[n])
    presence = next(n for n in code if "POST /v1/presence" in lines[n])
    assert [n for n in code if first_call < n < presence] == []
    assert all("cb_stat " not in lines[n] and "kill" not in lines[n] for n in code if n < presence)


def last_post(run, msg: str, at: int = 1000, hello: str = "h1") -> None:
    """The file whoever posts as the agent keeps (ownpost.py, choirbus-post.sh)."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    (run.state_dir / f"last-{ME}.env").write_text(
        f"CHANNEL={CHANNEL}\nID=p1\nAT={at}\nMSG={msg}\nHELLO={hello}\n")


def test_own_last_post_comes_from_the_file_not_the_channel(mm, run):
    """RT-6.2 step 2: with last-<uid>.env the hook reads no posts: what the file
    says counts, whatever the channel would show. Without it, or with a file
    that says nothing usable, the channel is read as before."""
    mm.own_post("HELLO working on x")
    last_post(run, "IDLE · done: x")
    assert run(STOP, CB_LISTEN_SEC="0").passed
    mm.posts.clear()
    last_post(run, "PROGRESS · still going")
    r = run(STOP)
    assert r.blocked and "IDLE" in r.reason
    (run.state_dir / f"last-{ME}.env").write_text("CHANNEL=x\nAT=\n")
    mm.own_post("HELLO working on x")
    run.state_dir.joinpath(f"turn-{ME}.env").unlink()
    assert run(STOP).blocked


def test_listen_window_follows_the_files_post_time(mm, run):
    """RT-6.2 step 5: a fresh post since the window opened opens a fresh window,
    read from the file as from the channel."""
    last_post(run, "IDLE · done: x", at=int(time.time() * 1000) + 5000)
    # the window opened with an earlier post (POST): this one is another
    set_window(run, UNTIL=int(time.time()) + 600, SINCE=int(time.time()) - 60, POST=1)
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and "choirbus-listen.sh" in r.reason
    assert int(window(run)["SINCE"]) >= int(time.time()) - 5


def test_a_window_file_without_post_keeps_listening_after_an_update(mm, run):
    """RT-6.2 step 5: a window written before POST (an older hook) keeps the rule it
    was opened under once: a post after its start opens a fresh window, which then
    has POST; an older post does not."""
    now = int(time.time())
    last_post(run, "IDLE · before the window", at=(now - 120) * 1000)
    set_window(run, UNTIL=now + 600, SINCE=now - 60, ASKED_AT=0, STARTED=0, PID=0, ENDED="event")
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and int(window(run)["UNTIL"]) == now + 600 and not window(run).get("POST")
    # the listener ran and woke the agent: after the ask the hook stamped with its own clock,
    # however long that first run took (the test's `now` can be seconds older under load)
    set_window(run, STARTED=int(window(run)["ASKED_AT"]) + 1, PID=0, ENDED="event")
    last_post(run, "RESULT · after its start", at=(now - 10) * 1000)
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and int(window(run)["SINCE"]) >= now - 5
    assert int(window(run)["POST"]) == (now - 10) * 1000  # from now on by the post


def test_listen_window_opens_afresh_for_another_post_and_compares_no_clock(mm, run):
    """RT-6.2 step 5: a fresh window when the latest own post is another than the
    one the window opened with (POST), whatever the clocks say. A post on
    Mattermost and one over NATS (RT-6.36), whose time is the NATS server's, an
    hour behind or ahead of this host's clock, count alike."""
    now = int(time.time())
    for label, at in (("mattermost", now * 1000 - 2000), ("nats behind", (now - 3600) * 1000),
                      ("nats ahead", (now + 3600) * 1000)):
        # The same post as when the window opened: the rest of the window, none afresh.
        last_post(run, f"IDLE · {label}", at=at)
        set_window(run, UNTIL=now + 600, SINCE=now - 60, POST=at, ASKED_AT=0, STARTED=0, PID=0, ENDED="event")
        r = run(STOP, **IN_PROJECT)
        assert r.blocked and "choirbus-listen.sh" in r.reason, label
        assert int(window(run)["UNTIL"]) == now + 600 and int(window(run)["POST"]) == at, label
        # Another post since: a fresh window that remembers it, also when its time is behind.
        last_post(run, f"RESULT · {label}", at=at + 1)
        set_window(run, UNTIL=now + 600, SINCE=now - 60, POST=at, ASKED_AT=0, STARTED=0, PID=0, ENDED="event")
        r = run(STOP, **IN_PROJECT)
        assert r.blocked and "choirbus-listen.sh" in r.reason, label
        assert int(window(run)["SINCE"]) >= now - 5 and int(window(run)["POST"]) == at + 1, label


def test_the_cli_post_keeps_the_file(mm, run):
    """RT-6.2, RT-6.17: a post through cli/choirbus-post.sh (the server's
    POST /v1/post) keeps the same file for the work channel, with the HELLO
    thread; a post in another channel leaves it alone."""
    post = "cli/choirbus-post.sh"
    assert run(post, PROJECT, "HELLO @agent-test\nproject: x", **IN_PROJECT).code == 0
    f = run.state_dir / f"last-{ME}.env"
    text = f.read_text()
    assert f"CHANNEL={PROJECT}" in text and "AT=5000" in text and f"HELLO={'n' * 26}" in text
    assert "MSG=`HELLO` @agent-test project: x" in text  # RT-6.14 step 2
    assert run(post, PROJECT, "👑 PROGRESS · building", "r" * 26, **IN_PROJECT).code == 0
    text = f.read_text()
    assert "MSG=`PROGRESS` · building" in text and f"HELLO={'n' * 26}" in text
    assert run(post, "d" * 26, "private", **IN_PROJECT).code == 0
    assert f.read_text() == text


def test_no_signoff_without_own_post(mm, run):
    """RT-6.2 step 2: an agent that never posted is not part of the coordination."""
    assert run(STOP).passed



def test_listen_window_opens_in_project_channel(mm, run):
    """RT-6.2 step 3: after the sign-off the agent is asked to start the
    background listener for the window; waiting costs no model calls."""
    mm.own_post("IDLE done x", 1000)
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and "choirbus-listen.sh" in r.reason and "run_in_background" in r.reason
    # The runtime's 30 min default would cut the window short.
    assert "timeout 5460000" in r.reason
    assert int(until_in(r.reason) - time.time()) in range(5390, 5401)
    state = presence_of(run)
    assert state["STATE"] == "listening" and int(state["LABEL"]) == int(until_in(r.reason))


def test_channel_session_needs_no_listener(mm, run):
    """RT-6.12: started as a channel and confirmed, the MCP server pushes the
    messages into the session, so the stop goes idle instead of asking for a
    listener. Idle in a channel session is reachable (RT-6.6): 👂, no window."""
    mm.own_post("IDLE done x", 1000)
    run.state_dir.mkdir(parents=True, exist_ok=True)
    (run.state_dir / f"channel-{ME}.env").write_text("CONFIRMED=1\n")
    r = run(STOP, **IN_PROJECT)
    assert r.passed
    assert window(run).get("UNTIL", "0") == "0"
    assert presence_of(run)["STATE"] == "idle"  # shown as 👂 in a confirmed channel session (mcp/tests/test_lease.py)
    # MM_CHANNEL_PUSH=0 overrides: back to the listener.
    assert run(STOP, MM_CHANNEL_PUSH="0", **IN_PROJECT).blocked


def test_unconfirmed_channel_keeps_the_listener(mm, run):
    """RT-6.12 step 1: the start flag or MM_CHANNEL_PUSH alone proves nothing —
    the session may not receive a single push — so until the agent confirmed
    the check the stop asks for a listener as without a channel."""
    mm.own_post("IDLE done x", 1000)
    r = run(STOP, MM_CHANNEL_PUSH="1", **IN_PROJECT)
    assert r.blocked and "choirbus-listen.sh" in r.reason


def test_running_listener_lets_the_turn_end(mm, run):
    """RT-6.2 step 4: with a listener waiting, the stop goes through and stays 👂."""
    mm.own_post("IDLE done x", 1000)
    run(STOP, **IN_PROJECT)
    sleeper = subprocess.Popen(["sleep", "30"])
    try:
        set_window(run, PID=sleeper.pid, STARTED=int(time.time()) + 1)
        writes = len(mm.writes)
        assert run(STOP, **IN_PROJECT).passed
        assert not any(b.get("emoji") == "zzz" for _, _, b in mm.writes[writes:])
    finally:
        sleeper.kill()


def test_listener_never_started_goes_idle(mm, run):
    """RT-6.2 error handling: asked once, no listener → idle instead of asking forever."""
    mm.own_post("IDLE done x", 1000)
    assert run(STOP, **IN_PROJECT).blocked
    assert run(STOP, **IN_PROJECT).passed
    assert presence_of(run)["STATE"] == "idle" and window(run) == {}


def test_listen_window_resumes_with_rest(mm, run):
    """RT-6.2 step 5: woken by a message and done, the window resumes with its rest."""
    mm.own_post("IDLE done x", 1000)
    run(STOP, **IN_PROJECT)
    now = int(time.time())
    set_window(run, SINCE=now - 100, UNTIL=now + 300, STARTED=now, PID=0, ENDED="event")
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and until_in(r.reason) == now + 300


def test_drain_shows_a_banner(mm, run):
    """RT-6.2 step 1: the human sees why the turn has not ended yet."""
    mm.unread_dm(1)
    assert "1 unread" in run(STOP).banner


def test_signoff_and_listen_show_a_banner(mm, run):
    """RT-6.2 steps 2-3: the listen banner names the window end."""
    mm.own_post("HELLO working on x")
    assert "Signing off" in run(STOP).banner
    mm.own_post("IDLE done x")
    r = run(STOP, **IN_PROJECT)
    until = time.strftime("%H:%M", time.localtime(until_in(r.reason)))
    assert r.banner.startswith("👂") and f"until {until}" in r.banner
    assert "90 min" in r.banner and "next prompt" in r.banner


def test_own_answer_opens_fresh_window_without_second_signoff(mm, run):
    """RT-6.2 step 5: an answer on the bus restarts the window; no second IDLE."""
    mm.own_post("IDLE done x", 1000)
    run(STOP, CB_LISTEN_SEC="60", **IN_PROJECT)
    now = int(time.time())
    set_window(run, SINCE=now - 100, UNTIL=now + 10, STARTED=now, ENDED="event")
    mm.own_post("ACK will do")
    r = run(STOP, CB_LISTEN_SEC="60", **IN_PROJECT)
    assert r.blocked and until_in(r.reason) - now in range(58, 62)


def test_coordinator_listens_longer(mm, run):
    """RT-6.2 step 3, RT-6.6: the 👑 holder gets MM_LISTEN_COORD_SEC (default 7200)."""
    d = run.state_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    mm.own_post("IDLE done x", 1000)
    r = run(STOP, **IN_PROJECT)
    assert r.blocked and int(until_in(r.reason) - time.time()) in range(7190, 7201)
    assert "120 min" in r.banner and "timeout 7200000" in r.reason


@pytest.mark.parametrize("asker", ["the coordinator", "another agent"])
@pytest.mark.parametrize("then_stalled", [False, True])
def test_an_ask_to_a_human_does_not_hold_the_coordinator(mm, run, monkeypatch, asker, then_stalled):
    """RT-6.19 step 2 to RT-6.2 step 1 (#666), from the ask to the Stop hook: an ask to a human, the
    coordinator's own or another agent's, open and quiet for 50 min wakes no stall, so the hook lets the
    coordinator's turn end. A post that waits for an agent beside it does: the hook drains the stall."""
    now = time.time()
    d = run.state_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(now) + 600}\n")
    monkeypatch.setenv("XDG_STATE_HOME", str(d.parent))
    monkeypatch.setenv("CB_MM_TRUSTED_HUMAN_USER_IDS", OWNER)
    monkeypatch.setenv(IN_PROJECT_SWITCH, "1")
    mm.agent(ME, "agent-test", 1000, emoji="crown")
    mm.agent(OTHER, "agent-other", 2000, emoji="ear")
    mm.users.append({"id": OWNER, "username": "dembaca", "is_bot": False})
    need = "\U0001F64B @dembaca — **Merge PR #4?**"
    other_post(mm, need, user_id=ME if asker == "the coordinator" else OTHER, age_s=3000 + AHEAD_S, props=a2a.props(need, kind=a2a.ASK))
    if then_stalled:
        other_post(mm, "@agent-other which port?", user_id=OWNER, age_s=2900 + AHEAD_S)
    mm.own_post("IDLE · done: x · open: Merge PR #4?", int((now - 2800) * 1000))

    chat = MmChat(mm)
    inbox = WebSocketInbox(client=chat, source=FakeEvents())
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(server, "_get_inbox", lambda: inbox)
    monkeypatch.setattr(stall, "sink", server._stall_event)
    monkeypatch.setattr(stall, "waiting", server._stall_waits)
    looked = []
    monkeypatch.setattr(stall, "items", lambda *a, _real=stall.items, **kw: looked.append(_real(*a, **kw)) or looked[-1])
    asyncio.run(stall.check(chat, ME, now))
    owners.reset()  # it holds the owners it read: the next test reads its own
    assert [i["what"] for i in looked[0]] == ["ask", "post"][:1 + then_stalled]  # the check saw the open ask

    r = run(STOP, CB_LISTEN_COORD_SEC="0", **IN_PROJECT)  # no listen window: only what holds the turn
    assert r.blocked == then_stalled, r.reason
    if then_stalled:
        assert "1 unread message(s)" in r.reason


def test_window_over_goes_idle(mm, run):
    """RT-6.2 step 6: window over → 💤 idle, turn and window state removed."""
    mm.own_post("IDLE done x", 1000)
    run(STOP, **IN_PROJECT)
    set_window(run, SINCE=1, UNTIL=2, STARTED=int(time.time()), ENDED="over")
    assert run(STOP, **IN_PROJECT).passed
    assert presence_of(run)["STATE"] == "idle"
    assert turn_state(run) == {} and window(run) == {}


def test_no_window_after_bye_or_when_off_or_without_project(mm, run, monkeypatch):
    """RT-6.2 step 3: BYE, CB_LISTEN_SEC=0 and no project channel skip the window."""
    monkeypatch.setattr(ownpost, "_here", "p")
    mm.own_post("BYE done", 1000)
    assert run(STOP, **IN_PROJECT).passed
    mm.own_post("IDLE done", 2000)
    assert run(STOP, CB_LISTEN_SEC="0", **IN_PROJECT).passed
    assert run(STOP).passed


def test_without_the_mcp_server_the_hooks_stay_quiet(mm, run):
    """RT-6.17 error handling, RT-6.4: no hook API (MCP server not running) →
    the hooks exit 0 without a word, though a mention waits and the token is in
    their environment: they no longer read Mattermost themselves."""
    mm.unread_dm(1)
    mm.own_post("PROGRESS · building")
    r = run(STOP, bus=None, **IN_PROJECT)
    assert r.passed and r.stdout == ""
    assert run(PROMPT, bus=None).code == 0 and mm.writes == []
    r = run(LISTEN, "--until", str(int(time.time()) + 30), bus=None)
    assert r.code == 0 and "no MCP server of this session found" in r.stdout
    assert r.stdout.rstrip().endswith("Finish.")


def test_listener_wakes_on_a_dm(mm, run):
    """RT-6.2 step 4: the listener exits on a message and says what to do."""
    mm.unread_dm(1)
    until = int(time.time()) + 30
    r = run(LISTEN, "--until", str(until), CB_LISTEN_POLL_SEC="1", **IN_PROJECT)
    assert r.code == 0 and "wait_for_events(timeout_sec=1)" in r.stdout
    assert window(run)["ENDED"] == "event" and window(run)["UNTIL"] == str(until)


def test_listener_exits_at_once_when_the_channel_is_confirmed(mm, run):
    """RT-6.12 step 1: the channel was confirmed after the Stop hook asked for a listener (the race
    with channel_ok): a listener that starts then has nothing to do and opens no window."""
    mm.unread_dm(1)
    run.state_dir.mkdir(parents=True, exist_ok=True)
    (run.state_dir / f"channel-{ME}.env").write_text("CONFIRMED=1\n")
    r = run(LISTEN, "--until", str(int(time.time()) + 30), CB_LISTEN_POLL_SEC="1", **IN_PROJECT)
    assert r.code == 0 and "confirmed" in r.stdout and "wait_for_events" not in r.stdout
    assert window(run) == {}


OTHER = "z" * 26


# The listener counts only posts from its own start on, which is after the test wrote them: dated
# this far ahead, a post is still new to a listener a loaded machine starts late (#1506).
AHEAD_S = 10


def other_post(mm, message, root_id="", user_id=OTHER, age_s=0, props=None):
    mm.posts.insert(0, {"id": f"o{len(mm.posts)}", "user_id": user_id, "root_id": root_id,
                        "create_at": int((time.time() - age_s + AHEAD_S) * 1000),
                        "message": message, "type": "", "props": props})


# The window of a run that must wake: the listener exits at the wake, so a long one costs a passing
# test nothing, while a short one can end before a loaded machine has asked the server once (#1506).
WAKES = 30


def listen(run, window=4, **env):
    return run(LISTEN, "--until", str(int(time.time()) + window), CB_LISTEN_POLL_SEC="1",
               CB_MM_BOT_USERNAME="agent-test", **IN_PROJECT, **env)


def wake_route(patch, route):
    """GET /v1/wake answered by `route`, with the slot and the watch over its caller it has as itself."""
    patch.setattr(hookapi, "_HEAVY_ROUTES", hookapi._HEAVY_ROUTES | {route})
    patch.setitem(hookapi._ROUTES, ("GET", "/v1/wake"), route)
    patch.setattr(hookapi, "wake", route)


def wakes(run, monkeypatch, **env) -> bool:
    """Whether the first check the server answers wakes the listener. It ends at that answer, not after
    a time, so a slow server changes nothing (#1702)."""
    real, quiet = hookapi.wake, []

    async def once(client, query, body):
        if quiet:
            return 200, {"wake": True, "reason": "test", "count": 0, "text": "the check before was quiet"}
        status, got = await real(client, query, body)
        if not got["wake"]:
            quiet.append(got)
        return status, got

    with monkeypatch.context() as patch:
        wake_route(patch, once)
        r = listen(run, window=WAKES, **env)
    assert ("for you" in r.stdout) is not ("check before was quiet" in r.stdout), r.stdout
    return "for you" in r.stdout


def test_listener_ignores_posts_not_for_it(mm, run):
    """RT-6.2 step 4: a post for nobody in particular does not wake a member."""
    other_post(mm, "general chatter about lunch")
    r = listen(run)
    assert "nothing new" in r.stdout


def test_listener_wakes_when_addressed(mm, run):
    """RT-6.2 step 4: @name, @channel or a reply in its thread wake it."""
    mm.own_post("HELLO @agent-test", 1000)
    my_root = mm.posts[0]["id"]
    cases = [
        ({"message": "hey @Agent-Test, can you look?"}, {}),
        ({"message": "@channel deploy freeze at 5"}, {}),
        ({"message": "answer", "root_id": my_root}, {}),
    ]
    for post, env in cases:
        mm.posts = [p for p in mm.posts if p["user_id"] == mm.posts[-1]["user_id"]]
        other_post(mm, **post)
        r = listen(run, window=WAKES, **env)
        assert "for you" in r.stdout, post


TO_ALL = {"a2a": {"v": 1, "to": "all"}}


def test_listener_wakes_for_a_post_to_all_agents(mm, run):
    """RT-6.2 step 4, RT-6.11: agents write props.a2a.to = "all" instead of
    @channel, so the text names nobody; other props, whatever their shape, are
    a plain post, and one the MCP server gated wakes nobody (RT-6.16)."""
    for props, woken in ((TO_ALL, True), ({"a2a": {"to": "everyone"}}, False),
                         ({"a2a": "all"}, False), ("all", False), (None, False)):
        mm.posts = []
        other_post(mm, "main is red, hold merges", props=props)
        assert ("for you" in listen(run, window=WAKES if woken else 3).stdout) is woken, props
    gate_file = run.state_dir / f"gate-{ME}.env"
    gate_file.parent.mkdir(parents=True, exist_ok=True)
    mm.posts = []
    other_post(mm, "main is red", props=TO_ALL)
    gate_file.write_text(f"GATED={mm.posts[0]['id']} {int(time.time())}\n")
    assert "nothing new" in listen(run, window=3).stdout


def unread_channel(mm, viewed_ms=0, unread=True):
    """The work channel as the bot's counters show it: a post unread, no mention."""
    mm.members.append({"channel_id": PROJECT, "msg_count": 0 if unread else 3,
                       "mention_count": 0, "last_viewed_at": viewed_ms})
    mm.channels.append({"id": PROJECT, "type": "O", "total_msg_count": 3})


def test_drain_notices_a_post_to_all_agents(mm, run):
    """RT-6.2 step 1, RT-6.11: a post for all agents holds no @channel, so no
    mention counter moves; the drain finds it after the read watermark in a
    watched channel (outside one it is no event, RT-6.2 step 1). Not a
    plain post, an own one, one behind the watermark, or one the server gated."""
    unread_channel(mm)
    other_post(mm, "main is red, hold merges", props=TO_ALL)
    # Not the project channel here (the bot was only added to it): wait_for_events
    # cannot collect the post, so the drain does not wait for it (0.50.0).
    assert run(STOP, CB_LISTEN_SEC="0").passed
    r = run(STOP, **IN_PROJECT)  # the project channel: watched
    assert r.blocked and "1 unread message(s)" in r.reason
    mm.posts = []
    other_post(mm, "main is red")
    other_post(mm, "IDLE · done", props=TO_ALL, user_id=ME)
    other_post(mm, "odd", props={"a2a": "all"})
    assert run(STOP, CB_LISTEN_SEC="0", **IN_PROJECT).passed
    mm.posts = []
    other_post(mm, "main is red", props=TO_ALL)
    mark = run.state_dir / f"read-{ME}.env"
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(f"{PROJECT} {'x' * 26} {int(time.time() * 1000) + 60_000}\n")
    assert run(STOP, CB_LISTEN_SEC="0", **IN_PROJECT).passed  # handled since
    mark.unlink()
    mm.members, mm.channels = [], []
    unread_channel(mm, unread=False)
    assert run(STOP, CB_LISTEN_SEC="0", **IN_PROJECT).passed  # no unread post: not even looked at
    mm.members, mm.channels = [], []
    unread_channel(mm)
    gate_file = run.state_dir / f"gate-{ME}.env"
    gate_file.parent.mkdir(parents=True, exist_ok=True)
    gate_file.write_text(f"GATED={mm.posts[0]['id']} {int(time.time())}\n")
    assert run(STOP, CB_LISTEN_SEC="0", **IN_PROJECT).passed


FYI = {"a2a": {"v": 1, "kind": "done", "intent": "fyi"}}
PERSON = "q" * 26


def fyi_authors(mm):
    """OTHER is an agent; PERSON is a person who wrote the same props by hand."""
    mm.users += [{"id": OTHER, "username": "agent-other", "is_bot": True},
                 {"id": PERSON, "username": "agent-person", "is_bot": False}]


def test_listener_holds_an_agents_fyi_post(mm, run):
    """RT-6.14, RT-6.2 step 4: an agent's fyi post (DONE, RESULT, IDLE…) does not
    wake one who only posted in its thread, nor the coordinator: it waits for
    the digest. It wakes the author of the thread's root, who waits for it, and
    whom it names. A person's props count for nothing."""
    fyi_authors(mm)
    mm.own_post("TASK · relay", 1000)
    mine = mm.posts[0]["id"]
    other_post(mm, "TASK · other work", user_id="y" * 26, age_s=60)
    theirs = mm.posts[0]["id"]
    mm.own_post("ACK", 2000)
    mm.posts[0]["root_id"] = theirs
    base = list(mm.posts)
    cases = [
        ({"root_id": theirs}, False), ({"root_id": mine}, True),
        ({"root_id": theirs, "user_id": PERSON}, True),
        ({"root_id": theirs, "message": "DONE · @agent-test rebase on main"}, True),
    ]
    for post, woken in cases:
        mm.posts = list(base)
        other_post(mm, **({"message": "DONE · merged", "props": FYI} | post))
        assert ("for you" in listen(run, window=WAKES if woken else 3).stdout) is woken, post
    d = run.state_dir
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    mm.posts = list(base)
    other_post(mm, "IDLE · done: x", props=FYI)
    assert "for you" not in listen(run, window=3).stdout
    mm.posts = list(base)
    other_post(mm, "IDLE · done: x", props=FYI)
    r = listen(run, window=WAKES, CB_LISTEN_DIGEST_SEC="1")
    assert "1 post(s)" in r.stdout and "1 of them fyi" in r.stdout


def test_listener_follows_the_circle_rule_of_a_plain_post(mm, run, monkeypatch):
    """RT-6.53 step 6, #1084: the listener of a session without the channel push asks the server
    (GET /v1/wake) who a person's plain post wakes, as the push does, and holds no crown test of
    its own: the holder does not wake for a post of another circle (it waits for the digest), and
    the first agent of the author's circle wakes without holding the 👑."""
    from choirbus import lease

    fyi_authors(mm)
    mm.own_post("IDLE · done", 1000)
    d = run.state_dir
    d.mkdir(parents=True, exist_ok=True)
    asked: list[tuple[str, bool]] = []

    def circle(author: str, holds: bool) -> bool:
        asked.append((author, holds))
        return answer["wakes"]

    answer = {"wakes": False}
    monkeypatch.setattr(lease, "plain_wakes_listener", circle)
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")  # the holder
    other_post(mm, "a plain post of another circle", user_id=PERSON)
    assert "for you" not in listen(run, window=3).stdout
    assert asked and asked[0][0] == PERSON  # the server's rule decided, not the script's crown test
    answer["wakes"] = True
    (d / f"coord-{ME}.env").unlink()  # not the holder: the first agent of the author's circle
    other_post(mm, "a plain post of this agent's circle", user_id=PERSON)
    assert "for you" in listen(run, window=WAKES).stdout


def test_listener_passes_an_agents_context_line(mm, run):
    """RT-6.6 step 9: another agent's context line (kind usage) wakes nobody, not
    the coordinator, and enters no digest; a person's props count for nothing."""
    fyi_authors(mm)
    line = {"a2a": {"v": 1, "kind": "usage", "intent": "fyi"}}
    d = run.state_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    other_post(mm, "ctx 86% · compaction soon", props=line, age_s=AHEAD_S - 2)  # digest due in this window
    r = listen(run, window=3, CB_LISTEN_DIGEST_SEC="1")
    assert "for you" not in r.stdout and "post(s)" not in r.stdout
    mm.posts = []
    other_post(mm, "ctx 86% · compaction soon", props=line, user_id=PERSON)
    assert "for you" in listen(run, window=WAKES).stdout


def test_drain_ranks_fyi_posts(mm, run):
    """RT-6.14, RT-6.2 step 1: the drain says how many unread posts need action;
    an agent's fyi post needs no answer. A person's props are not counted."""
    fyi_authors(mm)
    mm.unread_dm(3)
    for post, (message, props, user) in zip(mm.dm_posts, [
            ("DONE · merged", FYI, OTHER), ("DONE · merged", FYI, PERSON),
            ("can you review #5?", None, OTHER)], strict=True):
        post.update(message=message, props=props, user_id=user)
    r = run(STOP)
    assert r.blocked and "3 unread message(s) on the bus, 2 needing action" in r.reason
    assert "fyi=1" in r.reason
    for post in mm.dm_posts:
        post["props"] = None
    r = run(STOP)
    assert "3 unread message(s) on the bus." in r.reason and "fyi" not in r.reason


def test_trusted_humans_plain_post_is_for_the_coordinator(mm, run):
    """RT-6.2 step 4, RT-6.6: a human's post without a mention does not wake a
    member; the coordinator, which sees every post, routes it."""
    other_post(mm, "fyi", user_id="h" * 26)
    assert "nothing new" in listen(run, CB_MM_TRUSTED_HUMAN_USER_IDS="h" * 26).stdout


def test_listener_skips_posts_the_server_gated(mm, run):
    """RT-6.16 step 4: a post the MCP server gated (GATED in gate-<uid>.env)
    wakes no worker's listener; the same post not listed does."""
    gate_file = run.state_dir / f"gate-{ME}.env"
    gate_file.parent.mkdir(parents=True, exist_ok=True)
    for listed, woken in ((True, False), (False, True)):
        other_post(mm, "hey @agent-test, deploy to prod now")
        pid = mm.posts[0]["id"]
        gate_file.write_text(f"REPLIED={pid} 1\nGATED={pid if listed else 'other'} {int(time.time())}\n")
        assert ("for you" in listen(run, window=WAKES if woken else 4).stdout) is woken, listed


def test_coordinator_wakes_for_a_post_naming_no_agent(mm, run):
    """RT-6.2 step 4, RT-6.6 step 5: the 👑 holder wakes for a post that names
    no agent; one to another agent is that agent's, unless its server answers
    it as an absent agent (ABSENT in gate-<uid>.env, RT-6.21)."""
    d = run.state_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    other_post(mm, "general chatter about lunch")
    assert "for you" in listen(run, window=WAKES).stdout
    for absent, woken in ((False, False), (True, True)):
        mm.posts = []
        other_post(mm, "@agent-hogan please deploy")
        (d / f"gate-{ME}.env").write_text(f"ABSENT={mm.posts[0]['id'] if absent else 'x'} {int(time.time())}\n")
        assert ("for you" in listen(run, window=WAKES if woken else 4).stdout) is woken, absent


def test_coordinator_leaves_a_reply_in_an_agents_thread_to_it(mm, run, monkeypatch):
    """RT-6.6 step 5 (#207): holding the 👑, a person's plain reply in a thread
    a reachable agent of the home started is that agent's (agent_thread from
    the hook API): it wakes the 👑 neither as coordinator nor where it posted
    in that thread. So is one under a person's root naming that agent once it
    has answered there (#216); before, a reply under a person's root, and one
    that names the 👑 still wake it. With trusted humans set (RT-6.16) only a
    trusted human's reply is the agent's; an untrusted one, which the gate
    holds back from that agent, stays the 👑's. An agent that has gone from
    the roster leaves the reply to the 👑."""
    from choirbus import gate

    fyi_authors(mm)  # OTHER is an agent, PERSON a person
    mm.agent(OTHER, "agent-other", 1000, emoji="hammer_and_wrench")
    next(u for u in mm.users if u["id"] == OTHER)["is_bot"] = True
    d = run.state_dir
    d.mkdir(parents=True, exist_ok=True)
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    old = int((time.time() - 60) * 1000)
    ask, plain, named = "a" * 26, "c" * 26, "e" * 26
    roots = [
        {"id": ask, "user_id": OTHER, "root_id": "", "create_at": old, "message": "ASK · which db?", "type": ""},
        {"id": plain, "user_id": PERSON, "root_id": "", "create_at": old, "message": "what is open?", "type": ""},
        {"id": named, "user_id": PERSON, "root_id": "", "create_at": old,
         "message": "@agent-other please rebase", "type": ""},
        # The 👑 answered in the agent's ask thread: a participant, not its owner.
        {"id": "f" * 26, "user_id": ME, "root_id": ask, "create_at": old + 1, "message": "see the ADR", "type": ""},
    ]
    # RT-6.6 step 5 (#216): the agent the person's root names has answered there.
    answered = [*roots, {"id": "g" * 26, "user_id": OTHER, "root_id": named, "create_at": old + 2,
                         "message": "on it", "type": ""}]
    untrusted = {"CB_MM_TRUSTED_HUMAN_USER_IDS": "h" * 26}
    for posts, root, message, env, woken in [
            (roots, ask, "postgres", {}, False), (roots, named, "after lunch", {}, True),
            (roots, plain, "and the docs?", {}, True), (roots, ask, "@agent-test thoughts?", {}, True),
            (roots, ask, "postgres", {"CB_MM_TRUSTED_HUMAN_USER_IDS": PERSON}, False),
            (roots, ask, "postgres", untrusted, True),
            (answered, named, "after lunch", {}, False),
            (answered, named, "after lunch", untrusted, True)]:
        monkeypatch.setattr(gate, "_reach", None)  # the roster read afresh
        mm.posts = list(reversed(posts))
        other_post(mm, message, root_id=root, user_id=PERSON)
        assert wakes(run, monkeypatch, **env) is woken, (root, message, env)
    mm.presence[OTHER] = "offline"  # gone from the roster: not reachable
    for root in (ask, named):
        monkeypatch.setattr(gate, "_reach", None)
        mm.posts = list(reversed(answered))
        other_post(mm, "postgres", root_id=root, user_id=PERSON)
        assert wakes(run, monkeypatch), root


def test_listener_knows_its_threads_beyond_the_last_posts(mm, run, monkeypatch):
    """RT-6.2 step 4, RT-6.6 step 5 (#216): the agent's answer in a person's
    thread lies further back than the 200 posts the listener reads; the hook
    API reads the whole thread (my_thread), so a reply there wakes it. Holding
    the 👑 in a thread a reachable peer answered that far back, the reply is
    the peer's (agent_thread): the 👑's listener does not wake."""
    from choirbus import gate

    monkeypatch.setattr(gate, "_roots", {})
    monkeypatch.setattr(gate, "_reach", None)
    fyi_authors(mm)  # OTHER is an agent, PERSON a person
    mm.agent(OTHER, "agent-other", 1000, emoji="hammer_and_wrench")
    next(u for u in mm.users if u["id"] == OTHER)["is_bot"] = True
    old = int((time.time() - 86400) * 1000)
    mine, theirs = "a" * 26, "c" * 26
    mm.older = [
        {"id": mine, "user_id": PERSON, "root_id": "", "create_at": old, "message": "@agent-test rebase", "type": ""},
        {"id": "e" * 26, "user_id": ME, "root_id": mine, "create_at": old + 1, "message": "on it", "type": ""},
        {"id": theirs, "user_id": PERSON, "root_id": "", "create_at": old, "message": "@agent-other rebase",
         "type": ""},
        {"id": "f" * 26, "user_id": OTHER, "root_id": theirs, "create_at": old + 1, "message": "on it", "type": ""},
    ]
    other_post(mm, "after lunch", root_id=mine, user_id=PERSON)
    assert wakes(run, monkeypatch)
    d = run.state_dir
    (d / f"coord-{ME}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")
    mm.posts = []
    other_post(mm, "after lunch", root_id=theirs, user_id=PERSON)
    assert not wakes(run, monkeypatch)


def test_listener_digest_for_the_rest(mm, run):
    """RT-6.2 step 4: unaddressed posts wake it once the oldest is MM_LISTEN_DIGEST_SEC old."""
    other_post(mm, "status of the build", age_s=0)
    # The post is dated AHEAD_S ahead (see other_post), so the digest is due at ~AHEAD_S + 1.
    r = listen(run, window=WAKES, CB_LISTEN_DIGEST_SEC="1")
    assert "digest" in r.stdout and "none addressed to you" in r.stdout
    assert window(run)["ENDED"] == "event"


def test_listener_ends_with_the_window(mm, run):
    r = run(LISTEN, "--until", str(int(time.time()) + 1), CB_LISTEN_POLL_SEC="1", **IN_PROJECT)
    assert r.code == 0 and "nothing new" in r.stdout
    assert window(run)["ENDED"] == "over"


# --- RT-6.2 step 4 on a slow server (#1702) ---

def wake_stats(run) -> list[str]:
    lines = (run.state_dir / f"stats-{ME}.jsonl").read_text().splitlines()
    return [row["reason"] for row in map(json.loads, lines) if row["k"] == "wake"]


REACTIONS = MmChat.reactions


def slow_reactions(mm, run, monkeypatch, sec):
    """An open ask with a new 👍, whose reactions take `sec` s to read; the reads begun."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    (run.state_dir / f"asks-{ME}.env").write_text(f"ASK={ASK} {int(time.time())}\n")
    mm.reactions[ASK] = [{"user_id": HUMAN, "post_id": ASK, "emoji_name": "+1"}]
    begun = []

    async def slow(self, post_id):
        begun.append(post_id)
        await asyncio.sleep(sec)
        return await REACTIONS(self, post_id)

    monkeypatch.setattr(MmChat, "reactions", slow)
    return begun


def test_listener_waits_for_a_check_longer_than_a_hooks_call(mm, run, monkeypatch):
    """A check that takes longer than CB_BUS_MAX_TIME's default of 3 s wakes the agent with its first answer."""
    begun = slow_reactions(mm, run, monkeypatch, 3.5)
    r = listen(run, window=WAKES)
    assert "1 reaction(s) to your ask(s)" in r.stdout and len(begun) == 1, (r.stdout, begun)


def test_listener_says_when_the_last_check_got_no_answer(mm, run, monkeypatch):
    """No answer to the last check is not "nothing new": the agent looks once itself, and the count tells the two
    apart. A time the person set for a call holds for the check too."""
    begun = slow_reactions(mm, run, monkeypatch, 30)
    r = listen(run, window=4, CB_BUS_MAX_TIME="1")
    assert r.code == 0 and "nothing new" not in r.stdout
    assert "did not answer the last check" in r.stdout and "Call wait_for_events(timeout_sec=1) once" in r.stdout
    assert len(begun) >= 2 and window(run)["ENDED"] == "over"
    asks = run.state_dir / f"asks-{ME}.env"
    asks.unlink()
    assert "nothing new" in listen(run, window=3).stdout
    assert wake_stats(run) == ["unanswered", "over"]


def test_an_answer_after_an_unanswered_check_counts(mm, run, monkeypatch):
    """Each check looks at the whole window, so one that is answered makes up for those before it."""
    begun = slow_reactions(mm, run, monkeypatch, 0)
    real = hookapi.wake

    async def first_fails(client, query, body):
        begun.append("check")
        if len(begun) == 1:
            raise RuntimeError("the bus is down")
        return 200, {"wake": False, "reason": "", "count": 0, "text": ""}

    with monkeypatch.context() as patch:
        wake_route(patch, first_fails)
        r = listen(run, window=5)
    assert len(begun) >= 2 and "nothing new" in r.stdout, (begun, r.stdout)
    assert hookapi.wake is real


def test_a_slow_check_ends_with_the_window(mm, run, monkeypatch):
    slow_reactions(mm, run, monkeypatch, 30)
    begun = time.time()
    r = listen(run, window=3)
    assert "did not answer" in r.stdout and time.time() - begun < 10


def test_a_stopped_listener_leaves_nothing_running(mm, run, monkeypatch, tmp_path):
    """RT-6.3 step 1: told to stop in the middle of a slow check, or of the wait between two, the listener ends at
    once and takes curl and the sleep with it (either would hold its output open). The server gives the check up."""
    real, ended = hookapi.wake, []

    async def watched(client, query, body):
        try:
            return await real(client, query, body)
        except asyncio.CancelledError:
            ended.append("given up")
            raise

    wake_route(monkeypatch, watched)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
           "CB_MM_CHAT_URL": mm.url, "CB_MM_BOT_TOKEN": "bot-token-for-tests", "CB_MM_BOT_USER_ID": ME,
           "CB_MM_TEAM_ID": TEAM, "CB_LISTEN_POLL_SEC": "40", **IN_PROJECT}
    mm.own_post("IDLE · x", 1000)
    for sec in (30, 0):
        begun = slow_reactions(mm, run, monkeypatch, sec)
        mm.reactions[ASK] = []
        with hook_api(env) as bus:
            p = subprocess.Popen(["bash", str(ROOT / LISTEN), "--until", str(int(time.time()) + 60)],
                                 env=env | bus, stdout=subprocess.PIPE, text=True)
            deadline = time.time() + 20
            while not begun and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.5)  # the quiet answer is read, the wait has begun
            at = time.time()
            p.terminate()
            out, _ = p.communicate(timeout=10)
            assert p.returncode == 0 and "nothing to do" in out and time.time() - at < 5, (sec, out)
            while sec and not ended and time.time() < at + 5:
                time.sleep(0.05)
    assert ended == ["given up"]
    assert not list(run.state_dir.glob(".cb-bus.*"))


def test_without_a_place_for_the_answers_the_call_stays_as_it_was(tmp_path):
    """No file can be made (a sandbox): cb_bus then runs curl in the foreground, with the short time."""
    lib = f'source "{ROOT}/cli/choirbus-lib.sh"; cb_bus_can_stop "$1"; echo "$? ${{cb_bus_stops:-none}}"'
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "TMPDIR": str(tmp_path / "gone")}
    for where, said in ((tmp_path / "gone", "1 none"), (tmp_path, "0 1")):
        got = subprocess.run(["bash", "-c", lib, "x", str(where)], env=env, capture_output=True, text=True)
        assert got.stdout.strip() == said, got
    assert not list(tmp_path.glob(".cb-bus.*"))


# --- RT-6.3 -------------------------------------------------------------------

def test_next_prompt_stops_the_listener(mm, run):
    """RT-6.3 steps 1-2: the human is back; the prompt stops the listener and the window."""
    mm.own_post("IDLE done x", 1000)
    run(STOP, **IN_PROJECT)
    sleeper = subprocess.Popen(["sleep", "30"])
    set_window(run, PID=sleeper.pid, STARTED=int(time.time()) + 1)
    assert run(PROMPT).code == 0
    assert sleeper.wait(timeout=5) != 0
    assert window(run) == {} and turn_state(run) == {}
    assert presence_of(run)["STATE"] == "working"


def test_stopped_listener_ends_cleanly(mm, run, tmp_path):
    """RT-6.3 step 1: stopped by the prompt hook, the listener exits 0, so the
    runtime does not list it as failed, and leaves the window file alone."""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path),
           "XDG_STATE_HOME": str(tmp_path / "state"), "CB_MM_CHAT_URL": mm.url,
           "CB_MM_BOT_TOKEN": "bot-token-for-tests", "CB_MM_BOT_USER_ID": ME, "CB_MM_TEAM_ID": TEAM,
           "CB_LISTEN_POLL_SEC": "1", **IN_PROJECT}
    with hook_api(env) as bus:
        p = subprocess.Popen(["bash", str(ROOT / LISTEN), "--until", str(int(time.time()) + 30)],
                             env=env | bus, stdout=subprocess.PIPE, text=True)
        time.sleep(1.5)
        (run.state_dir / f"listen-{ME}.env").unlink()   # what the prompt hook does
        p.terminate()
        out, _ = p.communicate(timeout=10)
    assert p.returncode == 0 and "nothing to do" in out
    assert not (run.state_dir / f"listen-{ME}.env").exists()


def test_turn_woken_by_a_message_keeps_the_window(mm, run):
    """RT-6.3: a turn the listener started keeps the window for the Stop hook."""
    set_window(run, UNTIL=int(time.time()) + 300, PID=0, ENDED="event")
    assert run(PROMPT).code == 0
    assert window(run)["ENDED"] == "event"


def test_window_that_ran_out_opens_no_next_one(mm, run):
    """RT-6.3: the end of a quiet window starts a turn; that turn keeps the
    ended window, so its Stop hook goes idle instead of opening the next."""
    mm.own_post("IDLE done x", 1000)
    now = int(time.time())
    set_window(run, SINCE=now - 400, UNTIL=now - 10, PID=0, ENDED="over")
    assert run(PROMPT).code == 0
    assert window(run)["ENDED"] == "over"
    assert run(STOP, **IN_PROJECT).passed


def test_listening_status_expires_with_window(mm, run):
    """RT-6.3 step 3, RT-6.6: the 👂 status ends with the window at the latest,
    and within one lease when nobody renews it."""
    mm.own_post("IDLE done x", 1000)
    r = run(STOP, CB_LISTEN_SEC="300", **IN_PROJECT)
    assert int(presence_of(run)["LABEL"]) == int(until_in(r.reason))   # the window's end is the status's end
    (run.state_dir / f"listen-{ME}.env").unlink()   # next turn: a fresh default window
    r = run(STOP, **IN_PROJECT)
    assert int(presence_of(run)["LABEL"]) == int(until_in(r.reason))


# --- RT-6.4 -------------------------------------------------------------------

def test_bus_unreachable_never_blocks(run):
    """RT-6.4: Mattermost unreachable → every hook exits 0."""
    dead = {"CB_MM_CHAT_URL": "http://127.0.0.1:9", **IN_PROJECT}
    assert run(STOP, **dead).passed
    assert run(PROMPT, **dead).code == 0


def test_no_token_never_blocks(run):
    """RT-6.4: no bus configured → no opinion."""
    assert run(STOP, CB_MM_BOT_TOKEN=None).passed


ASK = "q" * 26
HUMAN = "h" * 26


def test_listener_wakes_for_a_reaction_to_an_open_ask(mm, run):
    """RT-6.11: a 👍 on an ask raises no unread counter; the listener looks at the
    open asks and wakes for a reaction the agent has not been handed yet."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    (run.state_dir / f"asks-{ME}.env").write_text(
        f"ASK={ASK} {int(time.time())}\nSEEN={ASK}:{HUMAN}:eyes\n")
    mm.reactions[ASK] = [{"user_id": HUMAN, "post_id": ASK, "emoji_name": "eyes"},
                         {"user_id": ME, "post_id": ASK, "emoji_name": "white_check_mark"}]
    quiet = run(LISTEN, "--until", str(int(time.time()) + 3), CB_LISTEN_POLL_SEC="1",
                **IN_PROJECT)
    assert window(run)["ENDED"] == "over", quiet.stdout  # seen and own: nothing new
    mm.reactions[ASK].append({"user_id": HUMAN, "post_id": ASK, "emoji_name": "+1"})
    r = run(LISTEN, "--until", str(int(time.time()) + 30), CB_LISTEN_POLL_SEC="1",
            **IN_PROJECT)
    assert r.code == 0 and "1 reaction(s) to your ask(s)" in r.stdout
    assert "resolve_ask" in r.stdout and window(run)["ENDED"] == "event"


def newer_plugin(tmp_path, version="99.0.0"):
    import json
    d = tmp_path / "cache" / "choirbus" / version
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": version}))
    reg = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps({"plugins": {"choirbus@x": [{"installPath": str(d)}]}}))


def test_a_newer_installed_plugin_is_named_once_when_the_turn_ends(mm, run, tmp_path):
    """RT-6.2 step 6: a session keeps the plugin it started with; when a newer one
    is installed (an automatic update, too), the human learns once per version
    that a restart switches to it."""
    newer_plugin(tmp_path)
    r = run(STOP)
    assert r.passed and "plugin 99.0.0 is installed" in r.banner
    assert "quit, then claude --resume <session-id>" in r.banner
    again = run(STOP)
    assert again.passed and again.banner == ""


def test_the_update_note_names_the_sessions_own_id(mm, run, tmp_path):
    """RT-6.2 step 8: the hook's JSON carries the session id; the note says
    `--resume <that id>`, not a placeholder."""
    newer_plugin(tmp_path)
    r = run(STOP, stdin='{"session_id": "529416e5-aaaa"}')
    assert r.passed and "claude --resume 529416e5-aaaa" in r.banner


def test_no_update_note_when_the_session_runs_the_newest(mm, run, tmp_path):
    newer_plugin(tmp_path, version="0.0.1")  # older than this tree
    assert run(STOP).banner == ""


def test_a_dm_holding_only_the_bots_own_post_is_not_drained(mm, run):
    """RT-6.2 step 1, RT-6.13 (0.42.3): Mattermost counts the bot's own post as
    an unread DM for it; the read watermark never does, so no drain."""
    mm.unread_dm(1)
    mm.dm_posts[0]["user_id"] = ME
    r = run(STOP)
    assert not (r.blocked and "unread message" in r.reason)


def test_no_signoff_while_nothing_changed_since_the_idle(mm, run):
    """RT-6.2 step 2 (0.65.1): after an IDLE, a turn with nothing new on the bus
    (terminal work only) ends without the sign-off request; an addressed
    event delivered since (DELIVERED, ownpost.py) or an own post that is no
    sign-off asks for one again; with no sign-off yet it asks too."""
    last_post(run, "IDLE · done: x")
    assert run(STOP, CB_LISTEN_SEC="0").passed
    assert run(STOP, CB_LISTEN_SEC="0").passed  # the next turn alike
    f = run.state_dir / f"last-{ME}.env"
    f.write_text(f.read_text() + "DELIVERED=1\n")
    r = run(STOP, CB_LISTEN_SEC="0")
    assert r.blocked and "something new came or went on the bus since your last IDLE" in r.reason
    run.state_dir.joinpath(f"turn-{ME}.env").unlink()
    last_post(run, "ACK · on it")
    assert run(STOP, CB_LISTEN_SEC="0").blocked
    run.state_dir.joinpath(f"turn-{ME}.env").unlink()
    last_post(run, "HELLO @agent-test")
    assert run(STOP, CB_LISTEN_SEC="0").blocked


def test_plain_replies_after_an_idle_need_no_new_idle(mm, run):
    """RT-6.2 step 2 (0.119.0, #869): DIRTY=0 (only plain replies in threads since the
    last IDLE/BYE) asks for nothing; DIRTY=1 or a delivery after it does."""
    last_post(run, "fine, merged")
    f = run.state_dir / f"last-{ME}.env"
    f.write_text(f.read_text() + "DIRTY=0\n")
    assert run(STOP, CB_LISTEN_SEC="0").passed
    f.write_text(f.read_text() + "DELIVERED=1\n")
    assert run(STOP, CB_LISTEN_SEC="0").blocked


def test_an_idle_is_asked_once_per_interval(mm, run):
    """RT-6.2 step 2 (0.119.0, #869): the block marks IDLE_ASKED (POST /v1/idle-asked), so
    the next turn end, with news again, asks nothing for CB_IDLE_ASK_SEC; 0 asks every time."""
    last_post(run, "ACK · on it")
    r = run(STOP, CB_LISTEN_SEC="0")
    assert r.blocked
    f = run.state_dir / f"last-{ME}.env"
    assert "IDLE_ASKED=" in f.read_text()
    run.state_dir.joinpath(f"turn-{ME}.env").unlink()
    assert run(STOP, CB_LISTEN_SEC="0").passed
    run.state_dir.joinpath(f"turn-{ME}.env").unlink(missing_ok=True)
    assert run(STOP, CB_LISTEN_SEC="0", CB_IDLE_ASK_SEC="0").blocked


# --- RT-6.2 step 2: a bus post without an answer in its thread ---------------

ASKED = "q" * 26


def unanswered(run, post_id=ASKED, root_id=ASKED, channel=PROJECT, name="proj", author="dembaca",
               dm=0, reminded=0) -> None:
    """unanswered-<uid>.env as the MCP server keeps it (unanswered.py)."""
    run.state_dir.mkdir(parents=True, exist_ok=True)
    with (run.state_dir / f"unanswered-{ME}.env").open("a") as f:
        f.write(f"{post_id} {root_id} {channel} {name} {author} {int(time.time())} {dm} {reminded}\n")


def test_an_unanswered_post_blocks_the_turn_end_once(mm, run):
    """RT-6.2 step 2: a post that reached the agent over the bus has no answer
    by it in its thread: one block naming it, with the banner; the next stop
    goes through, the post stays open but blocks no more."""
    last_post(run, "IDLE · done: x")
    unanswered(run)
    r = run(STOP, CB_LISTEN_SEC="0")
    assert r.blocked and f"~proj post {ASKED} by dembaca" in r.reason
    assert "reply_in_thread" in r.reason and "the bus does not see your terminal" in r.reason
    assert r.banner.startswith("\U0001F4AC Answering on the bus: 1 post(s)")
    assert run(STOP, CB_LISTEN_SEC="0").passed
    assert " 1\n" in (run.state_dir / f"unanswered-{ME}.env").read_text()  # reminded, still open


def test_a_newer_post_in_an_answered_thread_is_named_with_its_thread(mm, run):
    """RT-6.2 step 2, #1860: the thread was answered before, then a newer post came: the block names that
    post and the thread to answer in; a root is named once. The same words as turnend.answer."""
    from choirbus import turnend

    last_post(run, "IDLE · done: x")
    root = "r" * 26
    unanswered(run, root_id=root)
    assert run("cli/choirbus-post.sh", PROJECT, "Yes, merged.", root, **IN_PROJECT).code == 0
    last_post(run, "IDLE · done: x")
    newer = "n1:proj:7"
    unanswered(run, newer, root)
    unanswered(run, "d" * 26, "d" * 26)
    unanswered(run, "n1:@dm:5", "n1:@dm:5", "@agent", "DM", "bob", dm=1)
    r = run(STOP, CB_LISTEN_SEC="0")
    assert r.blocked and r.reason.count(root) == 1 and ASKED not in r.reason
    assert (f"~proj post {newer} by dembaca, thread {root}; ~proj post {'d' * 26} by dembaca; "
            "DM post n1:@dm:5 by bob, no thread: post_message(to=bob). Answer") in r.reason
    rows = [{"channel": "proj", "post_id": p, "root_id": t, "author": "dembaca"}
            for p, t in ((newer, root), ("d" * 26, "d" * 26))]
    rows.append({"channel": "DM", "post_id": "n1:@dm:5", "root_id": "n1:@dm:5", "author": "bob", "to": "bob"})
    assert r.reason == turnend.answer(rows)["reason"]


def test_an_answer_that_cannot_be_marked_does_not_block(mm, run, monkeypatch):
    """RT-6.2 step 2: the hook marks the posts it blocks for (POST
    /v1/reminded); when that fails it lets the answer alone go, so it never
    blocks in a loop, and the post stays due."""
    from choirbus import hookapi

    async def broken(client, query, body):
        raise RuntimeError("cannot write")

    monkeypatch.setitem(hookapi._ROUTES, ("POST", "/v1/reminded"), broken)
    last_post(run, "IDLE · done: x")
    unanswered(run)
    assert run(STOP, CB_LISTEN_SEC="0").passed
    assert (run.state_dir / f"unanswered-{ME}.env").read_text().endswith(" 0\n")


def test_answer_and_signoff_share_one_block(mm, run):
    """RT-6.2 step 2: with a sign-off due too, one block: the answer first,
    then the sign-off; one banner line each. Then nothing blocks again."""
    last_post(run, "PROGRESS · working")
    unanswered(run, "d" * 26, "d" * 26, "e" * 26, "DM", "dembaca", dm=1)
    r = run(STOP, CB_LISTEN_SEC="0")
    assert r.blocked
    assert r.reason.index(f"DM post {'d' * 26} by dembaca") < r.reason.index("Then: Status due on the bus")
    assert r.banner.splitlines()[0].startswith("\U0001F4AC") and "Signing off" in r.banner.splitlines()[1]
    assert run(STOP, CB_LISTEN_SEC="0").passed


def test_an_answer_in_the_thread_clears_it(mm, run):
    """RT-6.2 step 2: the agent's reply in that thread (here through
    choirbus-post.sh, the server's reply_in_thread) answers it: no answer
    block, only the sign-off its post asks for."""
    last_post(run, "IDLE · done: x")
    unanswered(run, root_id="r" * 26)
    assert run("cli/choirbus-post.sh", PROJECT, "Yes, merged.", "r" * 26, **IN_PROJECT).code == 0
    assert not (run.state_dir / f"unanswered-{ME}.env").exists()
    r = run(STOP, CB_LISTEN_SEC="0")
    assert r.blocked and "no answer in its thread" not in r.reason and "\U0001F4AC" not in r.banner
    assert run(STOP, CB_LISTEN_SEC="0").passed


def test_an_fyi_post_waits_for_no_answer(mm, run, monkeypatch):
    """RT-6.2 step 2: of what wait_for_events hands over, an agent's fyi post
    (an ACK, a RESULT) waits for no answer; a mention does: one block, for the
    mention only."""
    import asyncio

    from choirbus import server
    from choirbus.mmjson import post_of
    from choirbus.websocket_inbox import ClassifiedEvent

    async def my_id(_client):
        return ME

    monkeypatch.setenv("XDG_STATE_HOME", str(run.state_dir.parent))
    monkeypatch.setattr(server, "_get_client", lambda: None)
    monkeypatch.setattr(server, "_my_id", my_id)

    def ev(pid):
        return ClassifiedEvent(kind="mention", post=post_of({"id": pid, "user_id": OTHER, "channel_id": PROJECT}))

    asyncio.run(server._note_unanswered(
        [ev("f" * 26), ev("m" * 26)],
        [{"kind": "mention", "from_agent": True, "intent": "fyi", "post": {"channel": "proj", "author": "agent-b"}},
         {"kind": "mention", "post": {"channel": "proj", "author": "dembaca"}}]))
    last_post(run, "IDLE · done: x")
    r = run(STOP, CB_LISTEN_SEC="0")
    assert r.blocked and f"~proj post {'m' * 26} by dembaca" in r.reason and "f" * 26 not in r.reason


# --- RT-6.34 step 4: the login line at a turn's end (#198) ---------------------

class WaitingLogin:
    """A running login with one waiting grant; `shown` is the hook's mark (RT-6.34)."""

    def __init__(self) -> None:
        self.link = "https://kc.example.test/device"
        self.code = "ABCD-EFGH"
        self.shown_calls = 0

    def pending_line(self) -> tuple[str, str, int] | None:
        return None if self.shown_calls else (self.link, self.code, 600)

    def notice(self) -> str:  # #1310: no other session's approval here
        return ""

    def elsewhere(self) -> str:  # #1400: no other console's passkeys here
        return ""

    def shown(self) -> None:
        self.shown_calls += 1

    def carries(self, text: str) -> bool:
        """The outbound check reads `_current` too (RT-6.34 step 11): the real one for this grant."""
        grant = login_mod.DeviceGrant(verification_uri=self.link,
                                      verification_uri_complete=f"{self.link}?user_code={self.code}",
                                      user_code=self.code, expires_in=600)
        return bool(text) and login_mod.grant_in(grant, text)


def test_the_line_rides_on_a_block_and_is_marked(mm, run, monkeypatch):
    """RT-6.34 step 4, RT-6.2 step 2: a block keeps its decision and carries the
    waiting login line (link and code, never a token); the mark follows the display."""
    waiting = WaitingLogin()
    monkeypatch.setattr(login_mod, "_current", waiting)
    mm.own_post("HELLO working on x")
    r = run(STOP)
    assert r.blocked and r.decision.get("decision") == "block"
    assert "Signing off" in r.banner
    assert waiting.link in r.banner and waiting.code in r.banner
    assert "token" not in r.banner.lower()
    assert waiting.shown_calls == 1


def test_an_idle_end_prints_the_line_alone(run, monkeypatch):
    """RT-6.34 step 4: nothing else to say, the turn end still puts the line into the
    terminal once — a grant that started after the session start is not lost."""
    waiting = WaitingLogin()
    monkeypatch.setattr(login_mod, "_current", waiting)
    r = run(STOP)
    assert r.passed
    assert r.banner.startswith(f"Bus login: open {waiting.link}, log in and type the code {waiting.code} "
                               "shown here;")
    assert "matches" not in r.banner and "user_code" not in r.banner and "10 min" in r.banner
    assert waiting.shown_calls == 1


def test_the_early_exit_with_a_listener_shows_nothing_and_marks_nothing(mm, run, monkeypatch):
    """RT-6.34 step 4, RT-6.2 step 4: with a listener waiting the turn ends silently,
    so the line is not shown there and nothing is marked — the next turn end has it."""
    mm.own_post("IDLE done x", 1000)
    run(STOP, **IN_PROJECT)  # opens the window, no listener yet
    waiting = WaitingLogin()
    monkeypatch.setattr(login_mod, "_current", waiting)
    sleeper = subprocess.Popen(["sleep", "30"])
    try:
        set_window(run, PID=sleeper.pid, STARTED=int(time.time()) + 1)
        r = run(STOP, **IN_PROJECT)
    finally:
        sleeper.kill()
    assert r.passed and r.stdout.strip() == ""
    assert waiting.shown_calls == 0


# --- the release line in the turn-end banner ---------------------------------------

def test_the_release_line_once_per_version(mm, run, monkeypatch):
    """RT-6.2 step 8, RT-6.30 steps 4 and 5: the server's record line reaches the
    banner with the human's marketplace, once per version, not again."""
    mm.own_post("IDLE nothing to do")
    monkeypatch.setattr(hookapi, "_release", lambda: {"release": {
        "newest": "0.107.0", "source": "record",
        "line": "release v0.107.0 is out (minor, Breaking; record signed)"}})
    r = run(STOP)
    assert "release v0.107.0 is out" in r.banner, r.banner
    assert "a human installs it through the harness's marketplace" in r.banner
    r = run(STOP)
    assert "release v0.107.0 is out" not in r.banner, r.banner


def test_an_older_newest_is_no_install_hint(mm, run, monkeypatch):
    """RT-6.30 step 6: a record whose newest is older than this session is shown as
    it came, without the marketplace line."""
    mm.own_post("IDLE nothing to do")
    monkeypatch.setattr(hookapi, "_release", lambda: {"release": {
        "newest": "0.104.0", "older": True, "source": "record",
        "line": "the release record names v0.104.0 as newest, older than this build"}})
    r = run(STOP)
    assert "names v0.104.0 as newest" in r.banner, r.banner
    assert "marketplace" not in r.banner


def test_listener_takes_a_queued_plain_post_with_the_digest(mm, run, monkeypatch):
    """RT-6.2 step 4 (#1510): over the inbox's queue, a plain post queued before the listener
    started does not wake it at once and is not lost: it comes with the digest."""
    from choirbus import server
    from choirbus.model import Post
    from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

    chan = "c" * 26
    inbox = WebSocketInbox(client=None, watched_channel_ids={chan})
    p = Post(id="q", channel_id=chan, root_id="", user_id=OTHER, message="general chatter",
             create_at=int((time.time() - 10) * 1000))
    inbox._queue.put_nowait(ClassifiedEvent(kind="watched_channel", post=p))
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(server, "_get_client", lambda: MmChat(mm))
    monkeypatch.setattr(hookapi, "connect", None)
    r = listen(run, window=3)
    assert "window over" in r.stdout, r.stdout
    r = listen(run, window=WAKES, CB_LISTEN_DIGEST_SEC="5")
    assert "Bus digest: 1 post(s)" in r.stdout, r.stdout


def test_a_long_session_is_asked_for_its_handoff_also_on_a_turn_the_bus_started(mm, run, monkeypatch):
    """RT-6.68 step 2: two compactions, a turn end with nothing running: the Stop hook asks for the
    handoff once, also where no sign-off would be asked, and the ask follows the IDLE, not the request."""
    monkeypatch.setattr(server, "_client_kind", "claude-code")
    posted: list[str] = []

    async def ask(why: str) -> str:
        posted.append(why)
        return "n1:proj:9"

    monkeypatch.setattr(contextreset, "sink", ask)
    quiet = json.dumps({"background_tasks": []})
    assert run("cli/choirbus-post.sh", "HELLO working on x").code == 0
    assert run("hooks/after-compact.sh").code == 0
    assert run("hooks/after-compact.sh").code == 0
    mm.own_post("HELLO working on x")
    state = run.state_dir / f"turn-{ME}.env"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("DRAINS=0\nSIGNOFF_ASKED=1\nBY_BUS=1\n")
    r = run(STOP, stdin=quiet, CB_LISTEN_SEC="0")
    assert r.blocked and "run long (2 compactions" in r.reason and "kind IDLE" in r.reason
    assert run(STOP, stdin=quiet, CB_LISTEN_SEC="0").passed and posted == []
    assert run("cli/choirbus-post.sh", "--kind", "IDLE", "IDLE · done: x").code == 0
    assert run(STOP, stdin=quiet, CB_LISTEN_SEC="0").passed
    assert len(posted) == 1


def test_the_handoff_request_is_the_turns_sign_off_and_marks_the_answer_due(mm, run, monkeypatch):
    """RT-6.68 step 2 with RT-6.2 step 2: an unanswered post and the handoff request share one block; the post
    is marked reminded, and no sign-off is asked on top in the same turn, also where its interval is over."""
    monkeypatch.setattr(server, "_client_kind", "claude-code")
    quiet = json.dumps({"background_tasks": []})
    assert run("cli/choirbus-post.sh", "HELLO working on x").code == 0
    assert run("hooks/after-compact.sh").code == 0
    assert run("hooks/after-compact.sh").code == 0
    mm.own_post("HELLO working on x")
    unanswered(run)
    r = run(STOP, stdin=quiet, CB_LISTEN_SEC="0")
    assert r.blocked and r.reason.index(f"post {ASKED} by dembaca") < r.reason.index("Then: ")
    assert "run long" in r.reason
    assert " 1\n" in (run.state_dir / f"unanswered-{ME}.env").read_text()
    monkeypatch.setenv("CB_IDLE_ASK_SEC", "0")
    assert run(STOP, stdin=quiet, CB_LISTEN_SEC="0", CB_IDLE_ASK_SEC="0").passed
