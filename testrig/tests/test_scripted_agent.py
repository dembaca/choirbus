"""Scripted agents (#1810): a real MCP server driven without a model, ended and resumed as the
same session, against a real nats-server on 127.0.0.1 and the stand-ins of `scripted.LocalLab`.

Lab Test 8 (`test_lab8_what_came_while_off_arrives_once_and_nothing_had_comes_again`): while
the agent's process is off, a person answers its ask, writes in the ask's thread and DMs it;
the resumed session gets each once with the right `replayed`/`stale` marks, and no post it had
in its first process comes again, neither from NATS nor as the bridge's Mattermost copy
(#1807, the guard of #1809: `@first.<channel>` in the marks file, RT-6.36 step 4). Then the
person takes the answer back while the session is off again (a SIGKILL this time) and an agent
posts; the third process gets the withdrawal and the post once, and nothing earlier.
`test_lab8_catches_the_copies_without_the_guard` runs the first half with `watermark.first`
disabled in the session processes and requires the copies to come: the row sees the bug.
The copy of the session's own open ask arrives once after a resume (RT-6.36 step 4, RT-6.11
step 7); the copy of an ask answered before the end does not come again.
Lab Test 9 (`test_lab9_...`): a person's DM to the agent while it is ended (bye or SIGKILL)
arrives once after the resume, `replayed` and `stale`, not trusted; a DM after it arrives as live.

The bridge here is `scripted.BridgeStandIn`: it carries the person's events onto NATS as the
bridge does and answers the history read with copies of the home's NATS posts under each
agent's bridge bot. The compose version (`dev/compose`) runs the same rows against the real
bridge and Mattermost: real copies, real people's posts, the bridge's own `since` handling.

The live tests need a nats-server (CB_NATS_SERVER or PATH) and `uv sync --directory mcp`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from bus_testrig import natsrig, scripted
from bus_testrig.bus import MCP, REPO, interpreter
from bus_testrig.scripted import Arrival, LocalLab, ScriptedAgent

#: backlog.SKEW_SEC: an event stored within this before a login counts as new (a local clock
#: ahead), so the rows wait it out after what happens while the session is off
SKEW_SEC = 5.0


def _live() -> None:
    if natsrig.server_binary() is None:
        pytest.skip("no nats-server: set CB_NATS_SERVER to run scripted agents live")
    try:
        interpreter()
    except RuntimeError as exc:
        pytest.skip(str(exc))


# --- the block, without a server -----------------------------------------------------------


def test_ids_and_times_the_stand_in_writes():
    assert scripted.mm_id("k", 7) == "k" + "0" * 24 + "7" and len(scripted.mm_id("h", 10**6)) == 26
    assert scripted._ms("2026-12-28T16:45:01.123456789Z") == 1798476301123
    assert scripted._ms("2026-12-28T16:45:01Z") == 1798476301000


def test_the_people_consumer_starts_after_the_hellos_position():
    cfg = scripted.people_consumer("a", "agents", 41)
    assert cfg["deliver_policy"] == "by_start_sequence" and cfg["opt_start_seq"] == 42
    assert cfg["filter_subjects"] == ["bus.hu.agents.*", "bus.ans.agents.*", "bus.remark.agents.*"]
    assert scripted.people_consumer("a", "agents")["deliver_policy"] == "new"


async def test_an_agent_refuses_a_second_process_and_a_call_without_one():
    agent = ScriptedAgent("x", lambda _d: None, "/nonexistent")  # type: ignore[arg-type,return-value]
    with pytest.raises(RuntimeError, match="no process runs"):
        await agent.call("get_me")
    agent.proc = object()  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="still runs"):
        await agent.start()


def test_alive_tells_a_reaped_child():
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert scripted.alive(os.getpid()) and not scripted.alive(child.pid)


async def test_the_history_pages_a_millisecond_s_posts_whole():
    """Rows of one `create_at` at a page's end are never split: `next` is exclusive, so the rest of
    a split run would never be answered. Walked as the host walks (since=next), every row comes."""
    bridge = scripted.BridgeStandIn(admin=None, agents=[], copies=False)  # type: ignore[arg-type]
    bridge.people = [scripted.PersonPost(scripted.mm_id("h", n), n, f"p{n}", at)
                     for n, at in enumerate([10, 20, 20, 20, 30, 40], 1)]
    seen, since, pages = [], 0, 0
    while True:
        out = await bridge.history({"channel": natsrig.HOME, "since": since, "limit": 2})
        seen += [r["message"] for r in out["posts"]]
        pages += 1
        if not out.get("more"):
            break
        assert out["next"] > since
        since = out["next"]
    assert seen == ["p1", "p2", "p3", "p4", "p5", "p6"] and pages == 2  # the first page carries the run of 20 whole: four rows


def test_the_lab_repeat_tally_counts_each_run_once():
    """A passed call with an error in its teardown is one run with an error, not a pass and one."""
    from types import SimpleNamespace

    import conftest

    def rep(run: int, when: str, message: str = "") -> SimpleNamespace:
        crash = SimpleNamespace(message=message)
        return SimpleNamespace(nodeid=f"t.py::row[a-run{run}]", when=when,
                               longrepr=SimpleNamespace(reprcrash=crash), longreprtext=message)

    stats = {"passed": [rep(1, "call"), rep(2, "call"), rep(2, "setup")],
             "error": [rep(1, "teardown", "AssertionError: the stand-in failed")]}
    tally, why = conftest.lab_tally(stats)
    assert tally == {"[a]": {"error": 1, "passed": 1}}
    assert why == {"[a]": ["AssertionError: the stand-in failed"]}


# --- lab Test 8 ----------------------------------------------------------------------------


_NATS_POST = re.compile(rf"n1:{natsrig.HOME}:\d+")  # a home's NATS post (ids.NATS_POST)


def _seq(post_id: str) -> int:
    return int(post_id.rsplit(":", 1)[-1])


def _had_again(arrivals: list[Arrival], had: dict[str, str]) -> list[str]:
    """Arrivals that are a post the session had: its NATS id, the bridge's copy of it (its
    Mattermost id names the sequence, `k<seq>`), or the same text from another post."""
    copies = {scripted.mm_id("k", _seq(pid)): pid for pid in had if _NATS_POST.fullmatch(pid)}
    texts = set(had.values())
    return [f"{a.process}:{a.post_id}:{a.text[:40]!r}" for a in arrivals
            if a.post_id in had or a.post_id in copies or (a.text and a.text in texts)]


def _one(arrivals: list[Arrival], what: str, test: Any) -> Arrival:
    got = [a for a in arrivals if test(a)]
    assert len(got) == 1, f"{what}: {len(got)} arrival(s), not one: {[a.item for a in arrivals]}"
    return got[0]


async def _first_process(lab: LocalLab) -> tuple[ScriptedAgent, ScriptedAgent, dict[str, str], int]:
    """Process 1 of agent a: b posts three, a posts one and asks its person; a reads b's posts.
    Returns both agents, what a had (post id -> text) and its ask's sequence."""
    a, b = lab.agent("a"), lab.agent("b")
    await a.start()
    await b.start()
    await a.call("wait_for_events", timeout_sec=0.5)  # the inbox opens: from here a reads
    had: dict[str, str] = {}
    for n in range(3):
        post = await b.call("post_message", message=f"lab8 from b {n}")
        had[post["id"]] = f"lab8 from b {n}"
    own = await a.call("post_message", message="lab8 from a")
    had[own["id"]] = "lab8 from a"
    ask = await a.call("ask_human", need="may I deploy lab8?", context="lab Test 8")
    got = await a.drain(quiet_sec=3)
    assert sorted(x.post_id for x in got) == sorted(p for p in had if p != own["id"]), [x.item for x in got]
    return a, b, had, _seq(ask["id"])


async def _off_events(lab: LocalLab, a: ScriptedAgent, ask: int) -> tuple[str, str]:
    """What the person does while a is off: yes on the ask, a reply in its thread, a DM. Their
    post ids, the reply's and the DM's text, as the session names them."""
    bridge = lab.bridge
    assert bridge is not None
    await bridge.react(ask, "+1")
    reply = await bridge.person_post("lab8 yes, go ahead", root_seq=ask)
    dm = await bridge.person_dm(a.name, "lab8 please also check the logs")
    await asyncio.sleep(SKEW_SEC + 1)
    return reply.mm, dm.text


def _ask_answer(ask: int, emoji: str = "+1") -> Any:
    return lambda x: x.item.get("kind") == "reaction" and x.item.get("ask") == f"n1:{natsrig.HOME}:{ask}" \
        and x.item.get("emoji") == emoji


async def _lab8(lab: LocalLab) -> dict[str, Any]:
    a, b, had, ask = await _first_process(lab)
    await a.end()  # a clean end: `bye`
    reply_mm, dm_text = await _off_events(lab, a, ask)
    await a.resume()
    second = await a.drain(quiet_sec=5)
    return {"a": a, "b": b, "had": had, "ask": ask, "second": second, "reply": reply_mm, "dm": dm_text}


def _check_second(run: dict[str, Any]) -> None:
    second, ask = run["second"], run["ask"]
    assert not _had_again(second, run["had"]), _had_again(second, run["had"])
    yes = _one(second, "the yes on the ask", _ask_answer(ask))
    # RT-6.65 step 5: read back, judged as every answer: it counts (trusted, not expired)
    assert yes.flag("replayed") and yes.flag("from_trusted_human") and yes.item.get("answer") == "yes", yes.item
    assert not (yes.flag("expired") or yes.flag("stale")), yes.item
    reply = _one(second, "the reply in the ask's thread", lambda x: x.post_id == run["reply"])
    assert reply.flag("replayed") and not reply.flag("stale"), reply.item  # an open ask's own rules (RT-6.65 step 8)
    dm = _one(second, "the person's DM", lambda x: x.item.get("kind") == "dm")
    assert dm.text == run["dm"] and dm.flag("replayed") and dm.flag("stale"), dm.item  # RT-6.67 step 10
    # The copy of the own open ask is not among them: the resumed process reads the ask itself again
    # from its NATS mark (the mark is on a's own post before it), and the reads drop the copy of a
    # post the session holds (RT-6.36 step 4); an open ask's copy stays only where the session holds
    # no original (test_the_copy_of_the_own_open_ask_arrives_once_after_resume).
    assert len(second) == 3, [x.item for x in second]


@pytest.mark.bus
async def test_lab8_what_came_while_off_arrives_once_and_nothing_had_comes_again():
    _live()
    async with LocalLab(["a", "b"]) as lab:
        run = await _lab8(lab)
        a, b, bridge = run["a"], run["b"], lab.bridge
        assert bridge is not None
        # the history read did answer the copies of what a had: the row met #1807's situation
        assert {scripted.mm_id("k", _seq(p)) for p in run["had"]} <= bridge.answered_copies, bridge.asked
        _check_second(run)
        had = run["had"] | {x.post_id: x.text for x in run["second"]}
        # off again, hard this time: the person takes the yes back, b posts
        await a.kill()
        await bridge.react(run["ask"], "+1", undo=True)
        late = await b.call("post_message", message="lab8 from b while a was killed")
        await asyncio.sleep(SKEW_SEC + 1)
        await a.resume()
        third = await a.drain(quiet_sec=5)
        assert not _had_again(third, had), _had_again(third, had)
        back = _one(third, "the withdrawal", _ask_answer(run["ask"]))
        assert back.flag("withdrawn") and back.flag("from_trusted_human"), back.item
        _one(third, "b's post while a was off", lambda x: x.post_id == late["id"])
        assert len(third) == 2, [x.item for x in third]
        pids = [*a.pids, *b.pids, lab.server.pid]  # type: ignore[union-attr]
        assert len(a.pids) == 3
    assert not [p for p in pids if p and scripted.alive(p)], "a process outlived the lab"


def _no_first_post(tmp_path: Path) -> dict[str, str]:
    """The session processes' environment with #1809's guard off: `watermark.first` writes
    nothing, so no `@first.<channel>` is kept (as a host before the fix)."""
    (tmp_path / "sitecustomize.py").write_text(
        "import choirbus.watermark as w\nw.first = lambda *a, **k: None\n", encoding="utf-8")
    path = os.pathsep.join([str(tmp_path), str(MCP / "src"), str(REPO / "testrig" / "src")])
    return {"PYTHONPATH": path}


@pytest.mark.bus
async def test_lab8_catches_the_copies_without_the_guard(tmp_path):
    _live()
    async with LocalLab(["a", "b"], session_env=_no_first_post(tmp_path)) as lab:
        run = await _lab8(lab)
    again = _had_again(run["second"], run["had"])
    assert again, f"without @first the copies should come again: {[x.item for x in run['second']]}"
    with pytest.raises(AssertionError):
        _check_second(run)


# --- lab Test 9: a DM to an ended agent ----------------------------------------------------


def _a_dm(text: str) -> Callable[[Arrival], bool]:
    return lambda x: x.item.get("kind") == "dm" and x.text == text


def _dm_shape(dm: Arrival) -> None:
    """RT-6.67 step 10: a person's DM is kind `dm` with its channel empty (no `channel_id` on the
    item, `""` on its post), `task_only`, and never `mandated` or `followed`."""
    assert not dm.item.get("channel_id") and dm.post.get("channel") == "" and dm.flag("task_only"), dm.item
    assert not (dm.item.get("mandated") or dm.item.get("followed")), dm.item


@pytest.mark.bus
@pytest.mark.parametrize("stop", ["end", "kill"], ids=["bye", "kill"])
async def test_lab9_a_dm_while_ended_arrives_once_stale_and_a_live_dm_after_once_as_live(stop):
    """The person DMs agent a while a is ended (a clean end with `bye`, or a SIGKILL). After the
    resume the DM arrives once, read back and marked down: `replayed` and `stale`, no
    `from_trusted_human` (RT-6.67 step 10, RT-6.65 step 8, RT-6.16 step 1), and nothing a had
    comes again. A DM after the resume arrives once as live: neither `stale` nor `replayed`, and
    trusted as a mention is (`from_trusted_human` by the anchor, RT-6.67 step 10)."""
    _live()
    async with LocalLab(["a", "b"]) as lab:
        a, b, had, _ask = await _first_process(lab)
        bridge = lab.bridge
        assert bridge is not None
        await getattr(a, stop)()
        # LabLogin keeps a's DM consumer on the new session; the login service remakes it after what it delivered (restartOf).
        off = await bridge.person_dm(a.name, "lab9 while you were off: check the logs")
        await asyncio.sleep(SKEW_SEC + 1)
        await a.resume()
        second = await a.drain(quiet_sec=5)
        assert not _had_again(second, had), _had_again(second, had)
        assert len(second) == 1, [x.item for x in second]
        dm = _one(second, "the DM from while a was ended", _a_dm(off.text))
        _dm_shape(dm)
        assert dm.flag("replayed") and dm.flag("stale") and not dm.flag("from_trusted_human"), dm.item
        live = await bridge.person_dm(a.name, "lab9 now that you are back: check the logs again")
        third = await a.drain(quiet_sec=4)
        now = _one(third, "the DM after the resume", _a_dm(live.text))
        _dm_shape(now)
        assert not (now.flag("stale") or now.flag("replayed")) and now.flag("from_trusted_human"), now.item
        assert len(third) == 1, [x.item for x in third]
        pids = [*a.pids, *b.pids, lab.server.pid]  # type: ignore[union-attr]
        assert len(a.pids) == 2
    assert not [p for p in pids if p and scripted.alive(p)], "a process outlived the lab"


# --- longer off than the attestation holds -------------------------------------------------


async def _asked_then_off(lab: LocalLab, off_sec: float) -> tuple[list[Arrival], int, str]:
    """a asks and ends with nothing else handed over; `off_sec` later its person says yes and
    replies in the ask's thread; then a resumes. What its second process got, the ask's
    sequence and the reply's id."""
    a = lab.agent("a")
    await a.start()
    await a.call("wait_for_events", timeout_sec=0.5)
    ask = _seq((await a.call("ask_human", need="may I deploy lab8b?", context="lab Test 8b"))["id"])
    await a.end()
    await asyncio.sleep(off_sec)
    bridge = lab.bridge
    assert bridge is not None
    await bridge.react(ask, "+1")
    reply = await bridge.person_post("lab8b yes", root_seq=ask)
    await asyncio.sleep(SKEW_SEC + 1)
    await a.resume()
    return await a.drain(quiet_sec=5), ask, reply.mm


def _own_ask_copy(ask: int) -> Any:
    return lambda x: x.post_id == scripted.mm_id("k", ask)


ATTEST_SHORT = 20  # the stand-in's attestation in lab Test 8b, against callout.Lifetime's 15 min


@pytest.mark.bus
async def test_lab8b_answers_after_the_attestation_ran_out_arrive_once_and_count():
    """The agent is off longer than its attestation holds (the stand-in login service writes it
    with ATTEST_SHORT s, as the login service does with `callout.Lifetime` at each login);
    meanwhile its person answers and writes in the ask's thread. The next login attests it anew;
    each answer then arrives once, read back, and counts (trusted, not expired)."""
    _live()
    async with LocalLab(["a"], attest_sec=ATTEST_SHORT) as lab:
        got, ask, reply = await _asked_then_off(lab, ATTEST_SHORT + 1)
    yes = _one(got, "the yes", _ask_answer(ask))
    assert yes.flag("replayed") and yes.flag("from_trusted_human") and yes.item.get("answer") == "yes", yes.item
    assert not (yes.flag("expired") or yes.flag("stale")), yes.item
    answer = _one(got, "the reply", lambda x: x.post_id == reply)
    assert answer.flag("replayed") and answer.flag("from_trusted_human") and not answer.flag("stale"), answer.item
    # The copy comes only because no NATS mark is on disk (a handed nothing over before its ask), so
    # the resumed process holds no original of it; with a mark before the ask it reads the original
    # again and the copy is not shown (lab Test 8, RT-6.36 step 4). No promise of a copy.
    _one(got, "the copy of the own open ask", _own_ask_copy(ask))  # RT-6.36 step 4, RT-6.11 step 7
    assert len(got) == 3, [x.item for x in got]


@pytest.mark.bus
async def test_the_copy_of_the_own_open_ask_arrives_once_after_resume():
    """RT-6.36 step 4 keeps the copy of an open ask of the session in the reads (RT-6.11 step 7):
    a session that handed nothing over before its ask (no NATS mark on disk) holds no original of
    it after the resume and gets the bridge's copy of its own open ask, once. With a mark before
    the ask the process reads the original again and the copy is dropped (lab Test 8)."""
    _live()
    async with LocalLab(["a"]) as lab:
        got, ask, _reply = await _asked_then_off(lab, 0.5)
    _one(got, "the copy of the own open ask", _own_ask_copy(ask))


@pytest.mark.bus
@pytest.mark.parametrize("close", [False, True], ids=["answered", "answered-and-closed"])
async def test_the_copy_of_an_ask_answered_before_the_end_does_not_come_again(close):
    """An ask whose answer the session had in its first process (and, in the second row, closed
    with resolve_ask) is no open ask the reads keep a copy of: after the resume neither its copy
    nor the answer comes again."""
    _live()
    async with LocalLab(["a"]) as lab:
        a, bridge = lab.agent("a"), lab.bridge
        assert bridge is not None
        await a.start()
        await a.call("wait_for_events", timeout_sec=0.5)
        ask = _seq((await a.call("ask_human", need="may I deploy lab8 once answered?", context="lab Test 8"))["id"])
        await bridge.react(ask, "+1")
        first = await a.drain(quiet_sec=3)
        yes = _one(first, "the yes", _ask_answer(ask))
        assert yes.flag("from_trusted_human") and not yes.flag("replayed"), yes.item
        if close:
            assert (await a.call("resolve_ask", post_id=f"n1:{natsrig.HOME}:{ask}"))["was_open"] is True
        await a.end()
        await asyncio.sleep(SKEW_SEC + 1)
        await a.resume()
        second = await a.drain(quiet_sec=5)
        pids = [*a.pids, lab.server.pid]  # type: ignore[union-attr]
    assert [x.item for x in second if _own_ask_copy(ask)(x)] == [], [x.item for x in second]
    assert second == [], [x.item for x in second]
    assert not [p for p in pids if p and scripted.alive(p)], "a process outlived the lab"


# --- the connection gone longer than the attestation holds, the process running ------------

#: lab Test 8c's attestation (the stand-in's `attest_sec`): shorter than 8b's, so a run is shorter
ATTEST_OUTAGE = 12
#: how long the nats-server is gone in lab Test 8c: longer than the attestation holds
OUTAGE_SEC = ATTEST_OUTAGE + 2
#: when the stand-in login service writes the attestation of the login after the outage: before
#: it answers the login (as the login service does), or that long after it
ATTEST_AFTER = {"attest-at-login": 0.0, "attest-8s-later": 8.0}
#: what the person does as the server comes back: a second answer (no) to the ask, the yes taken
#: back, a post in the ask's thread, or a yes and then a no on a new ask nobody answered yet
EVENTS_8C = ("no", "withdrawal", "post", "yes-then-no")
#: the alternatives of yes-then-no's ask: 👍 picks the first, 👎 the other (RT-6.11)
GO_HOLD = ["deploy now", "hold off"]
#: LAB_REPEAT=<n> runs lab Test 8c n times per variant, and conftest tallies the runs per variant
REPEAT = int(os.environ.get("LAB_REPEAT") or 0)

#: one event the row waits for: what it is (a no, a yes, ...) and the test that finds it
Wanted = tuple[str, Callable[[Arrival], bool]]


async def _ask_for_8c(a: ScriptedAgent, kind: str, ask: int) -> int:
    """The ask the person's events after the outage are on: the one answered yes already, or for
    yes-then-no a new one with GO_HOLD, asked once the first is closed (one open ask at a time)."""
    if kind != "yes-then-no":
        return ask
    assert (await a.call("resolve_ask", post_id=f"n1:{natsrig.HOME}:{ask}"))["was_open"] is True
    return _seq((await a.call("ask_human", need="may I deploy lab8c now?", context="lab Test 8c",
                              answers=GO_HOLD))["id"])


async def _person_does(lab: LocalLab, kind: str, ask: int) -> list[Wanted]:
    """The person's events of `kind` on the ask, in the order they are sent."""
    bridge = lab.bridge
    assert bridge is not None
    if kind == "yes-then-no":
        await bridge.react(ask, "+1")
        await bridge.react(ask, "-1")
        return [("yes", _ask_answer(ask)), ("no", _ask_answer(ask, "-1"))]
    if kind == "no":
        await bridge.react(ask, "-1")
        return [("no", _ask_answer(ask, "-1"))]
    if kind == "withdrawal":
        await bridge.react(ask, "+1", undo=True)
        return [("withdrawal", lambda x: _ask_answer(ask)(x) and x.flag("withdrawn"))]
    post = await bridge.person_post("lab8c a word in your thread", root_seq=ask)
    return [("post", lambda x: x.post_id == post.mm)]


def _not_counted(x: Arrival, what: str) -> list[str]:
    """Why the person's event does not count as theirs (empty: it does): it is from a trusted human
    and nothing marks it expired, unsigned, not an approver's or gated (held from waking the agent
    as its own); a yes says yes and a no says no."""
    why = [] if x.flag("from_trusted_human") else [f"from_trusted_human={x.item.get('from_trusted_human')!r}"]
    why += [f"{k}={x.item[k]!r}" for k in ("expired", "unsigned", "not_approver", "gated") if x.item.get(k)]
    if what in ("yes", "no") and x.item.get("answer") != what:
        why.append(f"answer={x.item.get('answer')!r}")
    return why


async def _ask_record(lab: LocalLab, agent: str, ask: int) -> dict[str, Any]:
    """The ask in the session's newest ask record on NATS (`presence.ask.<home>.<agent>`, RT-6.43
    step 5); {} when the record does not name it."""
    login = lab.login
    assert login is not None
    got = await login.api("$JS.API.STREAM.MSG.GET.PRESENCE",
                          {"last_by_subj": f"presence.ask.{natsrig.HOME}.{agent}"})
    body = json.loads(scripted._b64(got["message"]["data"]))
    return next((x for x in body.get("asks") or () if x.get("mm") == f"n1:{natsrig.HOME}:{ask}"), {})


async def _chosen_after(lab: LocalLab, agent: str, ask: int, want: str, wait_sec: float = 5.0) -> dict[str, Any]:
    """The ask's entry in the ask record once it names `want` as chosen, or as it stands after `wait_sec`."""
    deadline = time.monotonic() + wait_sec
    while True:
        entry = await _ask_record(lab, agent, ask)
        if entry.get("chosen") == want or time.monotonic() > deadline:
            return entry
        await asyncio.sleep(0.25)


def _check_8c(got: list[Arrival], kind: str, wanted: list[Wanted], entry: dict[str, Any]) -> None:
    """Each wanted event arrives once, in the order sent, and counts, and nothing else arrives; after
    yes-then-no the ask record names the no as chosen (`entry`). One message names every event
    that does not count."""
    found = [(what, _one(got, f"the person's {what} after the outage ({kind})", test)) for what, test in wanted]
    why = [f"the {what} does not count: {', '.join(w)}" for what, event in found if (w := _not_counted(event, what))]
    if kind == "yes-then-no" and not (entry.get("answered") is True and entry.get("chosen") == GO_HOLD[1]):
        why.append(f"the ask's answer is not the no: answered={entry.get('answered')!r}, "
                   f"chosen={entry.get('chosen')!r}")
    assert not why, f"{kind}: " + "; ".join(why)
    order = [got.index(event) for _what, event in found]
    assert order == sorted(order), f"not in the order sent: {[x.item for x in got]}"
    assert len(got) == len(wanted), [x.item for x in got]


@pytest.mark.bus
@pytest.mark.skipif(not REPEAT, reason="lab Test 8c runs with LAB_REPEAT=<n>: n runs per variant, about 35 s each")
@pytest.mark.parametrize("run", range(1, max(REPEAT, 1) + 1), ids=lambda n: f"run{n}")
@pytest.mark.parametrize("after", list(ATTEST_AFTER.values()), ids=list(ATTEST_AFTER))
@pytest.mark.parametrize("kind", EVENTS_8C)
async def test_lab8c_a_person_s_event_after_an_outage_longer_than_the_attestation_arrives_once_and_counts(
        kind: str, after: float, run: int) -> None:
    """The session's process keeps running while its NATS connection is gone longer than its
    attestation holds (the nats-server ends and starts again on the same store). As the server
    comes back the person answers the open ask again (no), takes the yes back, writes in its
    thread, or answers a new ask yes and then no; the reconnect's login attests the session anew,
    before it answers the login or 8 s after it, so the events can reach the host before the new
    attestation. Either way each event arrives once, by wait_for_events, and counts as the trusted
    human's: from_trusted_human, not expired, unsigned or gated; after yes-then-no the ask's answer
    is the no (its ask record's `chosen`)."""
    _live()
    async with LocalLab(["a"], attest_sec=ATTEST_OUTAGE) as lab:
        a, bridge, login = lab.agent("a"), lab.bridge, lab.login
        assert bridge is not None and login is not None
        await a.start()
        await a.call("wait_for_events", timeout_sec=0.5)
        ask = _seq((await a.call("ask_human", need="may I deploy lab8c?", context="lab Test 8c"))["id"])
        await bridge.react(ask, "+1")
        yes = _one(await a.drain(quiet_sec=3), "the yes before the outage", _ask_answer(ask))
        assert yes.flag("from_trusted_human") and yes.item.get("answer") == "yes", yes.item
        ask = await _ask_for_8c(a, kind, ask)
        written, login.attest_delay_sec = len(login.attested), after
        await lab.nats_down(OUTAGE_SEC)
        wanted = await _person_does(lab, kind, ask)
        sent = time.monotonic()

        def attested_a_while_ago(_got: list[Arrival]) -> bool:
            return len(login.attested) > written and time.monotonic() - login.attested[-1][1] >= 4

        got = await a.drain(quiet_sec=4, most_sec=60, until=attested_a_while_ago)
        entry = await _chosen_after(lab, a.name, ask, GO_HOLD[1]) if kind == "yes-then-no" else {}
        new = login.attested[written:]
        pids = [*a.pids, lab.server.pid]  # type: ignore[union-attr]
    assert a.processes == 1, "the session's process was not to end"
    assert new, "the stand-in login service wrote no attestation after the outage"
    if after:  # the row met its situation: the events were stored before the new attestation
        assert new[0][1] > sent, (new, sent)
    _check_8c(got, kind, wanted, entry)
    assert not [p for p in pids if p and scripted.alive(p)], "a process outlived the lab"
