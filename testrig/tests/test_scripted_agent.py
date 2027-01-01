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
disabled in the session processes and requires the copies to come: without the guard they do.
The copy of the session's own open ask arrives once after a resume (RT-6.36 step 4, RT-6.11
step 7); after a resume that reads no history, the copy of an ask answered before the end does not
come again.
Lab Test 9 (`test_lab9_...`): a person's DM to the agent while it is ended (bye or SIGKILL)
arrives once after the resume, `replayed` and `stale`, not trusted; a DM after it arrives as live.
Lab Test 17 (`test_lab17_...`): x, P's agent and the home's crown, DMs y, Q's agent; by Q's unsigned
setting (RT-6.64) it comes as a foreign request (no record), `request_ok` ("Home members"), or held back
with its text withheld ("Nobody"; "People I approve" with the server's ask to Q), also after y resumes, whose new
process closes the old ask and tells x to write anew (RT-6.63 step 7).
Lab Test 14, unsigned (`test_lab14_...`): q, Q's agent, wears the crown of Q's home; by P's unsigned follow (RT-6.64)
q's TASK root and its replies in that thread arrive at a, P's agent, `followed` and still `foreign` (RT-6.54), and
no other post of q's, nor a TASK of q2, Q's agent without the crown, nor one after the record ran out or with no record.
The two rows without a lab number: `test_lab_the_crown_moves_between_sessions` (three sessions: x
releases the crown with a HANDOVER naming y, y's take makes it the taker over z's older claim, and
the `bus_info` views and the two crown logs agree) and
`test_lab_an_answer_in_the_first_seconds_after_a_start` (a person's yes goes onto the bus after a
start, before the new process has read anything, and arrives once).

The bridge here is `scripted.BridgeStandIn`: it carries the person's events onto NATS as the
bridge does and answers the history read with copies of the home's NATS posts under each
agent's bridge bot. The compose version (`dev/compose`) runs the same rows against the real
bridge and Mattermost: real copies, real people's posts, the bridge's own `since` handling.
The rows that take their lab as an argument (`lab_provider`) run there too: with `CB_STACK_LAB=1`
their lab is `dev/compose/stack_lab.py`, and `dev/compose/ci.sh` names them (`-k first_seconds`).
Lab Test 8 is not among them: it rests on two things only the stand-ins answer - `person_handled`,
the file a process notes the person's events in (`natsserver.observe_people`), and `_answered`, the
bridge's history answer, which is what the row shows - and its second half SIGKILLs a process, which a
stack session keeps no pid for. The kill and those two waits stay with the lab.

The live tests need a nats-server (CB_NATS_SERVER or PATH) and `uv sync --directory mcp`.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from bus_testrig import natsrig, scripted
from bus_testrig.bus import MCP, REPO, interpreter
from bus_testrig.scripted import Arrival, LocalLab, ScriptedAgent

#: the rows' provider: the testrig's lab, or - with CB_STACK_LAB=1 - the dev/compose stack's real services
#: (dev/compose/stack_lab.py, the same surface: agent, unbound, chosen, bridge, home)
STACK_LAB = REPO / "dev" / "compose" / "stack_lab.py"


def _stack_lab_class() -> Any:
    """`StackLab` from dev/compose/stack_lab.py, loaded by path: the stack's file is no package of ours."""
    spec = importlib.util.spec_from_file_location("stack_lab", STACK_LAB)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {STACK_LAB}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.StackLab


@pytest.fixture
def lab_provider() -> Any:
    """The rows' lab: `LocalLab` unless CB_STACK_LAB=1 names the stack, whose stack must be up."""
    return _stack_lab_class() if os.environ.get("CB_STACK_LAB") == "1" else LocalLab


#: backlog.SKEW_SEC: an event stored within this before a login counts as new (a local clock
#: ahead), so the rows wait it out after what happens while the session is off
SKEW_SEC = 5.0


@pytest.fixture(autouse=True)
def _nothing_outlives_the_row(monkeypatch: pytest.MonkeyPatch) -> Any:
    """After every row, passed or failed: each process a lab of the row started (its agents' processes, its
    nats-servers) is gone. Checked in the teardown, so a row's own failure is not masked."""
    labs: list[LocalLab] = []
    enter = LocalLab.__aenter__

    async def noted(self: LocalLab) -> LocalLab:
        labs.append(self)
        return await enter(self)

    monkeypatch.setattr(LocalLab, "__aenter__", noted)
    yield
    left = [p for lab in labs for p in lab.pids() if scripted.alive(p)]
    assert not left, f"processes outlived the row: {left}"


def _live() -> None:
    if os.environ.get("CB_STACK_LAB") == "1":
        return  # the stack is the server: ci.sh has brought it up
    if natsrig.server_binary() is None:
        pytest.skip("no nats-server: set CB_NATS_SERVER to run scripted agents live")
    try:
        interpreter()
    except RuntimeError as exc:
        pytest.skip(str(exc))


def _step(name: str) -> None:
    """A fixed word for a point a row reached: where a row of the stack fails, its log is read by people, and
    pytest shows this capture with the failure. The word carries no value (7dw7, n1:ai-agent-bus-dev:76549)."""
    print(f"STEP {name}", flush=True)


# --- the block, without a server -----------------------------------------------------------


def test_ids_and_times_the_stand_in_writes():
    assert scripted.mm_id("k", 7) == "k" + "0" * 24 + "7" and len(scripted.mm_id("h", 10**6)) == 26
    assert scripted._ms("2026-12-28T16:45:01.123456789Z") == 1798476301123
    assert scripted._ms("2026-12-28T16:45:01Z") == 1798476301000


def test_the_people_consumer_starts_after_the_hellos_position():
    cfg = scripted.people_consumer("a", "agents", 41)
    assert cfg["deliver_policy"] == "by_start_sequence" and cfg["opt_start_seq"] == 42
    assert cfg["filter_subjects"] == ["bus.hu.agents.*", "bus.ans.agents.*", "bus.note.agents.*"]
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


async def test_each_person_and_each_owner_has_an_account_of_its_own():
    """The bridge stand-in's bot records name each agent's own owner's account (`owner_account`), and a person's
    history row their own account: two owners never share one, so a row with two owners (lab Tests 14 and 17)
    would notice a check by account."""
    from types import SimpleNamespace

    sent: dict[str, dict[str, Any]] = {}

    async def publish(subject: str, data: bytes) -> None:
        sent[subject] = json.loads(data)

    async def flush(timeout: float = 0) -> None:
        return None

    p, q = natsrig.identity("p", "paula"), natsrig.identity("q", "quentin")
    admin = SimpleNamespace(nc=SimpleNamespace(publish=publish, flush=flush))
    bridge = scripted.BridgeStandIn(admin=admin, agents=[p, q], anchor="paula",  # type: ignore[arg-type]
                                    persons=("paula", "quentin"))
    await bridge.write_records()
    owners = {who.owner: sent[f"presence.bot.{who.name}.v1"]["owner_account"] for who in (p, q)}
    assert owners == bridge.accounts and len(set(owners.values())) == 2, owners
    assert all(len(a) == 26 for a in owners.values()), owners
    row = bridge._person_row(scripted.PersonPost(scripted.mm_id("h", 1), 2, "hi", 10))
    assert row["user_id"] == row["account"]["account"] == owners["paula"], row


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


def _copies_of_had(arrivals: list[Arrival], had: dict[str, str]) -> list[str]:
    """Arrivals that are the bridge's copy of a NATS post the session had: a Mattermost id `k<seq>` that names
    that post's sequence (BridgeStandIn's copy of it, `x_nats_id`), by an agent's bridge bot (`agent-<name>`).
    Neither the same text nor the NATS id coming again is a copy."""
    copies = {scripted.mm_id("k", _seq(pid)) for pid in had if _NATS_POST.fullmatch(pid)}
    return [f"{a.process}:{a.post_id}:{a.text[:40]!r}" for a in arrivals
            if a.post_id in copies and str(a.post.get("author") or "").startswith(scripted.BOT_PREFIX)]


def _one(arrivals: list[Arrival], what: str, test: Any) -> Arrival:
    got = [a for a in arrivals if test(a)]
    assert len(got) == 1, f"{what}: {len(got)} arrival(s), not one: {[a.item for a in arrivals]}"
    return got[0]


async def _first_process(lab: LocalLab) -> tuple[ScriptedAgent, ScriptedAgent, dict[str, str], int]:
    """Process 1 of agent a: b posts three, a posts one and asks its person, b posts once more; a
    reads b's posts, so the marks on disk pass the ask. Returns both agents, what a had (post id ->
    text) and its ask's sequence."""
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
    after = await b.call("post_message", message="lab8 from b after the ask")  # the marks pass the ask
    had[after["id"]] = "lab8 from b after the ask"
    bs = {p for p in had if p != own["id"]}
    got = await a.drain(quiet_sec=3, until=lambda g: bs <= {x.post_id for x in g})
    assert sorted(x.post_id for x in got) == sorted(bs), [x.item for x in got]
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


def _answered(bridge: scripted.BridgeStandIn, since: float,
              copies: set[str] | None = None) -> tuple[str, Callable[[], float | None]]:
    """For `ScriptedAgent.drain(after=...)`: the bridge's answer to a history read after `since`
    (`time.monotonic()`) whose answers hold `copies` (the Mattermost ids of the copies)."""
    what = f"the bridge's answer to a history read with the copies {sorted(copies)}" if copies \
        else "the bridge's answer to a history read"
    return what, lambda: bridge.answered(since, copies or ())


def _ask_answer(ask: int, emoji: str = "+1", home: str = natsrig.HOME) -> Any:
    return lambda x: x.item.get("kind") == "reaction" and x.item.get("ask") == f"n1:{home}:{ask}" \
        and x.item.get("emoji") == emoji


async def _lab8(lab: LocalLab) -> dict[str, Any]:
    a, b, had, ask = await _first_process(lab)
    await a.end()  # a clean end: `bye`
    bridge, login = lab.bridge, lab.login
    assert bridge is not None and login is not None
    # the person's events are pushed once nothing holds the ended process's interest (#213)
    await login.unbound(a.name, [f"hu_{natsrig.HOME}", "dm"])
    reply_mm, dm_text = await _off_events(lab, a, ask)
    since = time.monotonic()
    await a.resume()
    # the person's reply is what makes the first wait_for_events read the history (RT-6.36 step 4): in the process first
    await a.person_handled(reply_mm)
    # what a had comes back in the history read as the bridge's copies: the quiet counts from the answer
    second = await a.drain(quiet_sec=5, after=_answered(bridge, since, {scripted.mm_id("k", _seq(p)) for p in had}))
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
    # The copy of the own open ask arrives once: of the copies of posts the session had by its marks the
    # reads keep an open ask's alone (RT-6.36 step 4, RT-6.11 step 7). The marks are past the ask and
    # nothing goes onto the home while a is off, so its original does not come again in this row.
    _one(second, "the copy of the own open ask", _own_ask_copy(ask))
    assert len(second) == 4, [x.item for x in second]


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
        assert lab.login is not None
        await lab.login.unbound(a.name, [f"hu_{natsrig.HOME}", f"ch_{natsrig.HOME}"])
        await bridge.react(run["ask"], "+1", undo=True)
        late = await b.call("post_message", message="lab8 from b while a was killed")
        await asyncio.sleep(SKEW_SEC + 1)
        since = time.monotonic()
        await a.resume()
        await _holds(a, late["id"])  # b's post makes the first wait_for_events read the history: in the process first
        third = await a.drain(quiet_sec=5, after=_answered(bridge, since))
        assert not _had_again(third, had), _had_again(third, had)
        back = _one(third, "the withdrawal", _ask_answer(run["ask"]))
        assert back.flag("withdrawn") and back.flag("from_trusted_human"), back.item
        _one(third, "b's post while a was off", lambda x: x.post_id == late["id"])
        assert len(third) == 2, [x.item for x in third]
        assert len(a.pids) == 3


#: get_thread's refusal of a bus id the session's NATS memory does not hold (nats_port._NOT_HELD)
NOT_HELD = "is not in this session's NATS memory"


async def _holds(a: ScriptedAgent, post_id: str, timeout: float = 30.0) -> None:
    """Until get_thread on the NATS post `post_id` shows it: the running process holds it. At most
    `timeout` s; a refusal other than the post not being held is raised at once."""
    deadline = time.monotonic() + timeout
    while not await _shows(a, post_id):
        if time.monotonic() >= deadline:
            raise AssertionError(f"{a.label}: process {a.processes} does not hold {post_id} after {timeout:.0f} s")
        await asyncio.sleep(0.2)


async def _shows(a: ScriptedAgent, post_id: str) -> bool:
    """Whether get_thread on `post_id` shows that post; False while the session's NATS memory lacks it."""
    try:
        thread = await a.call("get_thread", post_id=post_id)
    except scripted.McpError as exc:
        if NOT_HELD not in str(exc):
            raise
        return False
    return any(p.get("id") == post_id for p in thread.get("posts") or () if isinstance(p, dict))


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
    copies = _copies_of_had(run["second"], run["had"])
    assert copies, f"without @first the copies of what a had come again: {[x.item for x in run['second']]}"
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
        assert lab.login is not None
        await lab.login.unbound(a.name, ["dm"])  # the DM is pushed once nothing holds the ended process's interest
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
        assert len(a.pids) == 2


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
    await a.person_handled(reply.mm)  # the reply makes the first wait_for_events read the history (RT-6.36 step 4)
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
async def test_without_a_history_read_the_copy_of_an_ask_answered_before_the_end_does_not_come_again(close):
    """An ask whose answer the session had in its first process (and, in the second row, closed
    with resolve_ask), and a resume with nothing after the session's marks: no process sends a
    history request, and neither the ask's copy nor the answer comes again."""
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
    assert bridge.asked == [], bridge.asked  # the row met its situation: no history read
    assert [x.item for x in second if _own_ask_copy(ask)(x)] == [], [x.item for x in second]
    assert second == [], [x.item for x in second]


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

#: lab Test 8c's row without an outage: a yes the session took, then a no that reaches its inbox while
#: the attestation holds and is read only after it ran out (RT-6.42 step 9a)
QUEUED_8C = "yes-then-queued-no"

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


async def _chosen_after(lab: Any, agent: str, ask: int, want: str, wait_sec: float = 5.0) -> dict[str, Any]:
    """The ask's entry once it names `want` as chosen, or as it stands after `wait_sec`: the lab answers it from
    the ask record on NATS, the stack from the ask's card in the session's own `get_thread`."""
    return await lab.chosen(agent, ask, want, wait_sec)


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
    assert a.processes == 1, "the session's process was not to end"
    assert new, "the stand-in login service wrote no attestation after the outage"
    if after:  # the row met its situation: the events were stored before the new attestation
        assert new[0][1] > sent, (new, sent)
    _check_8c(got, kind, wanted, entry)


async def _attestation(a: ScriptedAgent, valid: bool, wait_sec: float) -> str:
    """`bus_info`'s `attestation` once it says valid (`valid`) or not, or as it stands after `wait_sec`."""
    deadline = time.monotonic() + wait_sec
    while (label := str((await a.call("bus_info")).get("attestation") or "")).startswith("valid") != valid \
            and time.monotonic() < deadline:
        await asyncio.sleep(0.5)
    return label


async def _people_delivered(lab: LocalLab, agent: str, seq: int, wait_sec: float = 5.0) -> int:
    """The newest BUS sequence the agent's people consumer of the home delivered to its process, once it
    reaches `seq` or after `wait_sec`."""
    login = lab.login
    assert login is not None
    deadline = time.monotonic() + wait_sec
    while True:
        info = await login.api(f"$JS.API.CONSUMER.INFO.BUS.{agent}_hu_{natsrig.HOME}")
        got = int((info.get("delivered") or {}).get("stream_seq") or 0)
        if got >= seq or time.monotonic() > deadline:
            return got
        await asyncio.sleep(0.25)


def _card(thread: Any) -> dict[str, Any]:
    """The `ask_card` get_thread shows on the ask, {} for none."""
    posts = thread.get("posts") if isinstance(thread, dict) else thread
    for post in posts if isinstance(posts, list) else [thread]:
        if isinstance(post, dict) and isinstance(post.get("ask_card"), dict):
            return post["ask_card"]
    return {}


@pytest.mark.bus
@pytest.mark.skipif(not REPEAT, reason="lab Test 8c runs with LAB_REPEAT=<n>: n runs per variant, about 35 s each")
@pytest.mark.parametrize("run", range(1, max(REPEAT, 1) + 1), ids=lambda n: f"run{n}")
@pytest.mark.parametrize("after", [ATTEST_AFTER["attest-8s-later"]], ids=["attest-8s-later"])
@pytest.mark.parametrize("kind", [QUEUED_8C])
async def test_lab8c_a_no_queued_unread_as_the_attestation_runs_out_counts_once_the_new_one_is_there(
        kind: str, after: float, run: int) -> None:
    """RT-6.42 step 9a, the connection up all along: the person answers yes and the session takes it;
    then the person says no on the same ask, and the no reaches the session's process while its
    attestation holds, but the agent reads nothing. The attestation runs out; only then does the agent
    read, and the login service attests the session anew 8 s later. What is queued in the inbox, not
    read, when the attestation runs out stays there: a result says in a hint that it waits, and the no
    comes once the new attestation is there, once, as the trusted human's (from_trusted_human, not
    expired, unsigned, not_approver or gated). The yes no longer holds: the ask record names the no as
    `chosen`, and the ask's card in get_thread answers no."""
    _live()
    async with LocalLab(["a"], attest_sec=ATTEST_OUTAGE) as lab:
        a, bridge, login = lab.agent("a"), lab.bridge, lab.login
        assert bridge is not None and login is not None
        await a.start()
        await a.call("wait_for_events", timeout_sec=0.5)
        ask = _seq((await a.call("ask_human", need="may I deploy lab8c?", context="lab Test 8c",
                                 answers=GO_HOLD))["id"])
        await bridge.react(ask, "+1")
        yes = _one(await a.drain(quiet_sec=2), "the yes while the attestation holds", _ask_answer(ask))
        took = await _chosen_after(lab, a.name, ask, GO_HOLD[0])
        no_seq = await bridge.react(ask, "-1")
        delivered = await _people_delivered(lab, a.name, no_seq)
        held = await _attestation(a, True, 0)
        written = len(login.attested)
        gone = await _attestation(a, False, 60)
        login.attest_later(a.name, natsrig.HOME, after)

        def attested_a_while_ago(_got: list[Arrival]) -> bool:
            return len(login.attested) > written and time.monotonic() - login.attested[-1][1] >= 4

        controls = len(a.controls)
        got = await a.drain(quiet_sec=4, most_sec=60, until=attested_a_while_ago)
        hints = a.controls[controls:]
        entry = await _chosen_after(lab, a.name, ask, GO_HOLD[1])
        card = _card(await a.call("get_thread", post_id=f"n1:{natsrig.HOME}:{ask}"))
        new = login.attested[written:]
    # the row met its situation: the yes counted, the no reached the process while the attestation
    # held, the agent read only once it had run out, and a new one came after that
    assert not _not_counted(yes, "yes") and took.get("chosen") == GO_HOLD[0], (yes.item, took)
    assert delivered >= no_seq and held.startswith("valid"), (delivered, no_seq, held)
    assert not gone.startswith("valid"), f"the attestation did not run out: {gone}"
    assert a.processes == 1 and new, ("one process all along, a new attestation", a.processes, new)
    _check_queued_8c(got, hints, ask, new[0][1], entry, card)


def _check_queued_8c(events: list[Arrival], hints: list[Arrival], ask: int, attested: float,
                     entry: dict[str, Any], card: dict[str, Any]) -> None:
    """The no arrives once, after the new attestation (`attested`, monotonic), a result before it said
    that people's events wait (`hints`, the drain's items that are no event), nothing else arrives,
    and it counts; the ask record and the ask's card name the no. One message names every check that
    does not hold."""
    no = _one(events, f"the person's no ({QUEUED_8C})", _ask_answer(ask, "-1"))
    why = _when_the_no_came(no, hints, attested) + _what_names_the_no(entry, card)
    if len(events) != 1:
        why.append(f"more arrived: {[x.item for x in events if x is not no]}")
    assert not why, f"{QUEUED_8C}: " + "; ".join(why)


def _when_the_no_came(no: Arrival, hints: list[Arrival], attested: float) -> list[str]:
    """Why the no does not count, came before the new attestation, or had no hint before it that it waits."""
    why = [f"the no does not count: {', '.join(w)}"] if (w := _not_counted(no, "no")) else []
    if no.at < attested:
        why.append(f"the no came {attested - no.at:.1f} s before the new attestation")
    if not [x for x in hints if x.item.get("kind") == "hint" and x.at < no.at and "waits" in str(x.item.get("text"))]:
        why.append("no result before the no said in a hint that it waits")
    return why


def _what_names_the_no(entry: dict[str, Any], card: dict[str, Any]) -> list[str]:
    """Why the ask record's entry or the ask's card does not name the no as the answer."""
    why: list[str] = []
    if not (entry.get("answered") is True and entry.get("chosen") == GO_HOLD[1]):
        why.append(f"the ask record's answer is not the no: answered={entry.get('answered')!r}, "
                   f"chosen={entry.get('chosen')!r}")
    if not (card.get("answer") == "no" and card.get("chosen") == GO_HOLD[1]):
        why.append(f"the ask's card does not answer no: {card}")
    return why


# --- lab Test 17: a DM to another person's agent -------------------------------------------

#: the two persons of lab Test 17: x is P's agent, y is Q's; the home is P's, so only P's agent may wear its
#: crown (lease.standing: a claimant stands only where its owner is the home's owner, ADR-030 part C)
P, Q = "paula", "quentin"
#: Q's "Accept foreign requests from" for the home, unsigned (RT-6.64): None for no record (today's rule)
LEVELS_17 = {"no-record": None, "home-members": "members", "nobody": "nobody", "people-i-approve": "approved"}


async def _crown_of(a: ScriptedAgent, wait_sec: float = 90) -> Any:
    """`bus_info`'s crown once it names the home, or as it stands after `wait_sec` (smoke_rows_foreign.py
    `_row24_first_agent`: the first session of a home takes its crown within a tick)."""
    end = time.monotonic() + wait_sec
    while (crown := (await a.call("bus_info")).get("crown")) != f"~{natsrig.HOME}" and time.monotonic() < end:
        await asyncio.sleep(1)
    return crown


async def _setting_of(a: ScriptedAgent, level: str, wait_sec: float = 30) -> dict[str, Any]:
    """`bus_info`'s `foreign_requests` once it names `level`, or as it stands after `wait_sec`."""
    end = time.monotonic() + wait_sec
    while (got := (await a.call("bus_info")).get("foreign_requests") or {}).get("level") != level \
            and time.monotonic() < end:
        await asyncio.sleep(0.5)
    return got


#: the answers of the server's ask about a held request, in their order (foreignmark.ANSWERS)
ASK_ANSWERS = ["Yes, and here", "Once", "No"]
#: the card's last context line before the mark's JSON, and the card's scope (foreignmark.MARK_PREFIX, MARK_SCOPE)
MARK_PREFIX, MARK_SCOPE = "foreign_request: ", "foreign_request/1"
#: the system reply to the requester (foreignask.ASKED_TEXT), and the one when a new process cannot read the held
#: post again (foreignask.WRITE_AGAIN_TEXT)
ASKED_TEXT = "This agent asked its person about this request."
WRITE_AGAIN_TEXT = "This agent could not read your request again after a restart: please write it again."
#: the server's mark on an ask it closed (a2a.done_reaction)
DONE = "white_check_mark"


class _Tap:
    """Every message the agents publish on the bus, the ask records and the ask cards, as the admin hears them:
    (subject, body)."""

    def __init__(self) -> None:
        self.heard: list[tuple[str, Any]] = []

    async def on(self, login: scripted.LabLogin) -> None:
        for subject in ("bus.>", "askcards.>", "presence.ask.>"):
            await login.nc.subscribe(subject, cb=self._take)
        await login.nc.flush(timeout=5)

    async def _take(self, msg: Any) -> None:
        try:
            self.heard.append((msg.subject, json.loads(msg.data)))
        except ValueError:
            self.heard.append((msg.subject, msg.data.decode(errors="replace")))

    def of(self, prefix: str) -> list[Any]:
        return [body for subject, body in self.heard if subject.startswith(prefix)]


async def _lab17_up(lab: LocalLab, level: str | None, tap: _Tap) -> tuple[ScriptedAgent, ScriptedAgent]:
    """Q's setting on the carrier (none for no record), then x, which takes the home's crown, then y: y never
    wears it (a coordinator is not gated, RT-6.16 step 2). y's bus_info names the level the record sets."""
    x, y, console, login = lab.agent("x"), lab.agent("y"), lab.console, lab.login
    assert console is not None and login is not None
    await tap.on(login)
    if level:
        await console.foreign_requests(Q, level)
    await x.start()
    await x.call("wait_for_events", timeout_sec=0.5)
    assert await _crown_of(x) == f"~{natsrig.HOME}", "x, the first session of the home, holds no crown"
    await y.start()
    await y.call("wait_for_events", timeout_sec=0.5)
    setting = await _setting_of(y, level or "as-today")
    assert setting.get("level") == (level or "as-today"), setting
    if level:  # RT-6.64 step 3: bus_info says that an unsigned record counts
        assert setting.get("unsigned") == "not signed: no passkey yet", setting
    assert (await y.call("bus_info")).get("crown") is False, "y wears the crown"
    assert (await x.call("bus_info")).get("crown") == f"~{natsrig.HOME}", "x lost the crown"
    return x, y


def _carries(marker: str, what: Any) -> bool:
    return marker in (what if isinstance(what, str) else json.dumps(what, ensure_ascii=False))


async def _dm_from_x(x: ScriptedAgent, y: ScriptedAgent, marker: str) -> list[Arrival]:
    """x DMs y a text with `marker`; what y's wait_for_events hands over until it is quiet."""
    sent = await x.call("post_message", message=f"{marker}: what is in it?", to=y.name)
    assert isinstance(sent, dict) and sent.get("posted") is True, sent
    return await y.drain(quiet_sec=6)


def _the_dm(got: list[Arrival], x: ScriptedAgent) -> Arrival:
    """The one arrival of x's DM: kind `dm`, a NATS DM's id, by x, of a foreign agent whose owner is P (RT-6.16
    step 1: P is not among the humans y trusts)."""
    dm = _one(got, "x's DM", lambda a: a.item.get("kind") == "dm" and a.post.get("author") == x.name)
    assert dm.post_id.startswith("n1:@dm:"), dm.item
    assert dm.flag("foreign") and dm.flag("from_agent") and dm.item.get("owner") == P, dm.item
    assert not (dm.flag("from_trusted_human") or dm.item.get("mandated") or dm.item.get("followed")), dm.item
    return dm


def _delivered(dm: Arrival, marker: str, *, request_ok: bool) -> None:
    """Handed over with its text, as a request (RT-6.16 step 5), `request_ok` where the setting accepts it
    (RT-6.63 step 5), never held back or gated."""
    assert _carries(marker, dm.text), dm.item
    assert dm.flag("request_ok") is request_ok, dm.item
    assert not (dm.item.get("held_back") or dm.item.get("gated")), dm.item


def _held(dm: Arrival, marker: str, x: ScriptedAgent) -> None:
    """RT-6.63 step 5: held back, `held_back` and `gated`, the post reads only "held back, from <who>"."""
    assert dm.flag("held_back") and dm.item.get("gated"), dm.item
    assert dm.text == f"held back, from {x.name}", dm.item
    assert not (dm.flag("request_ok") or _carries(marker, dm.item)), dm.item


def _asks_of(tap: _Tap, y: ScriptedAgent) -> list[Any]:
    """y's asks: its posts in the home marked as an ask, and its ask cards."""
    posts = [b for b in tap.of(f"bus.ch.{natsrig.HOME}.{y.name}")
             if isinstance(b, dict) and (b.get("props") or {}).get("x_a2a_kind") == "ask"]
    return posts + tap.of(f"askcards.{natsrig.HOME}.{y.name}.")


#: how long a row waits for y's ask about a held request, and how long one that must raise none watches for it
ASK_WAIT_SEC = 30.0


async def _until_asked(tap: _Tap, y: ScriptedAgent, wait_sec: float = ASK_WAIT_SEC) -> None:
    end = time.monotonic() + wait_sec
    while len(_asks_of(tap, y)) < 2 and time.monotonic() < end:
        await asyncio.sleep(0.25)


async def _none_asked(tap: _Tap, x: ScriptedAgent, y: ScriptedAgent, wait_sec: float = ASK_WAIT_SEC) -> None:
    """For as long as the asking row waits for an ask: y posts no ask and no card, and no system reply to x, the
    requester (RT-6.63 steps 5 and 6: "Nobody" asks nobody)."""
    end = time.monotonic() + wait_sec
    while time.monotonic() < end:
        told = [b for s, b in tap.heard if s == f"bus.dm.{x.name}.{y.name}"]
        assert not (_asks_of(tap, y) or told), f"y asked or told the requester: {_asks_of(tap, y)} {told}"
        await asyncio.sleep(0.25)


def _cards_of(tap: _Tap, y: ScriptedAgent) -> dict[str, list[Any]]:
    """y's ask cards by subject (`askcards.<home>.<agent>.<ask's sequence>`), each with every body heard on it."""
    out: dict[str, list[Any]] = {}
    for subject, body in tap.heard:
        if subject.startswith(f"askcards.{natsrig.HOME}.{y.name}."):
            out.setdefault(subject, []).append(body)
    return out


def _one_card(tap: _Tap, y: ScriptedAgent) -> tuple[str, Any]:
    """y's one ask card, (subject, body): one subject, every body on it the same (a later process of y may
    publish that same card again, never another)."""
    cards = _cards_of(tap, y)
    assert len(cards) == 1, f"one ask card expected, {len(cards)}: {cards}"
    (subject, bodies), = cards.items()
    assert all(b == bodies[0] for b in bodies), f"the card {subject} changed: {bodies}"
    return subject, bodies[0]


def _the_ask(tap: _Tap, y: ScriptedAgent, dm: Arrival, marker: str) -> int:
    """RT-6.63 step 6: one ask of kind question, class approach, to y's attested owner Q, in the home; its card
    has scope foreign_request/1, the held post as its object, the three answers and the mark as its context's last
    line, which for a DM carries no text; neither the post, the card nor the ask record holds the DM's text, and
    the post has no `ask_request` (none for a DM). Returns the ask's sequence."""
    posts = [b for b in _asks_of(tap, y) if "props" in b]
    assert len(posts) == 1, f"one ask post expected, {len(posts)}: {posts}"
    subject, card = _one_card(tap, y)
    post = posts[0]
    assert post["text"].startswith("🙋 @" + Q), post
    assert json.loads(post["props"]["x_ask_answers"]) == ASK_ANSWERS, post
    assert not any(k.endswith("ask_request") for k in post["props"]), post
    assert (card.get("kind"), card.get("class"), card.get("scope"), card.get("object")) == \
        ("question", "approach", MARK_SCOPE, dm.post_id), card
    assert card.get("answers") == ASK_ANSWERS, card
    last = str(card.get("context") or "").rsplit("\n", 1)[-1]
    assert last.startswith(MARK_PREFIX), card
    mark = json.loads(last[len(MARK_PREFIX):])
    assert (mark.get("post"), mark.get("home"), mark.get("text")) == (dm.post_id, natsrig.HOME, ""), mark
    records = [a for r in tap.of(f"presence.ask.{natsrig.HOME}.{y.name}") for a in r.get("asks") or ()]
    assert {a.get("human") for a in records} == {Q}, records
    assert not _carries(marker, [post, card, records]), "the ask holds the DM's text"
    return int(subject.rsplit(".", 1)[-1])


async def _told_asked(x: ScriptedAgent, y: ScriptedAgent) -> None:
    """RT-6.63 step 6: one system reply to the requester, for a DM as a DM back."""
    got = await x.drain(quiet_sec=4)
    told = [a for a in x.arrivals if a.item.get("kind") == "dm" and a.post.get("author") == y.name]
    assert len(told) == 1 and told[0].text == ASKED_TEXT, [a.item for a in got]


def _bodies(tap: _Tap, subject: str) -> list[dict[str, Any]]:
    """The bodies heard on exactly `subject` that are JSON objects."""
    return [b for s, b in tap.heard if s == subject and isinstance(b, dict)]


def _published_by(tap: _Tap, y: ScriptedAgent) -> list[tuple[str, Any, str]]:
    """In short, what y published in a channel or as a DM: (subject, kind, emoji or the text's start)."""
    return [(s, b.get("kind"), b.get("emoji") or str(b.get("text"))[:60]) for s, b in tap.heard
            if s.startswith(("bus.ch.", "bus.dm.")) and s.endswith(y.name) and isinstance(b, dict)]


def _closed(tap: _Tap, y: ScriptedAgent, ask: int) -> list[Any]:
    """y's reactions that close the ask `ask` with the server's ✅."""
    return [b for b in _bodies(tap, f"bus.ch.{natsrig.HOME}.{y.name}")
            if (b.get("kind"), b.get("ref"), b.get("emoji")) == ("reaction", ask, DONE)]


def _write_again(tap: _Tap, x: ScriptedAgent, y: ScriptedAgent) -> list[Any]:
    """y's DMs to x, the requester, that tell it to write anew."""
    return [b for b in _bodies(tap, f"bus.dm.{x.name}.{y.name}") if b.get("text") == WRITE_AGAIN_TEXT]


def _newest_asks(tap: _Tap, y: ScriptedAgent) -> Any:
    """The asks y's newest ask record names; None before any record."""
    records = tap.of(f"presence.ask.{natsrig.HOME}.{y.name}")
    return records[-1].get("asks") if records else None


def _rejudge_seen(tap: _Tap, x: ScriptedAgent, y: ScriptedAgent, ask: int) -> bool:
    """Whether y closed the old ask, told the requester to write anew, and its newest ask record names no ask."""
    return bool(_closed(tap, y, ask) and _write_again(tap, x, y)) and _newest_asks(tap, y) == []


def _rejudged_once(tap: _Tap, x: ScriptedAgent, y: ScriptedAgent, ask: int) -> None:
    """The old ask closed exactly once, the requester told exactly once to write anew, and y's newest ask record
    names no ask."""
    mine = _published_by(tap, y)
    assert len(_closed(tap, y, ask)) == 1, f"the old ask closed {len(_closed(tap, y, ask))} times, not once; y published {mine}"
    told = len(_write_again(tap, x, y))
    assert told == 1, f"the requester told {told} times to write anew; y published {mine}"
    assert _newest_asks(tap, y) == [], tap.of(f"presence.ask.{natsrig.HOME}.{y.name}")[-1:]


async def _rejudged(tap: _Tap, x: ScriptedAgent, y: ScriptedAgent, ask: int, wait_sec: float = 60) -> None:
    """RT-6.63 step 7, after y's resume: the new process judges the held entry once more. The ask the earlier
    process sent is closed with the server's ✅ (only the process that asked knows what its card carries, so an
    answer counts there alone). A held DM is not in the new process's memory and has no thread to read it from,
    so it is not asked about again: the requester is told once to write anew, and y's newest ask record names no
    ask. Waits for all three, at most `wait_sec`."""
    end = time.monotonic() + wait_sec
    while not _rejudge_seen(tap, x, y, ask) and time.monotonic() < end:
        await asyncio.sleep(0.25)
    _rejudged_once(tap, x, y, ask)


async def _not_handed_again(tap: _Tap, x: ScriptedAgent, y: ScriptedAgent, dm: Arrival, ask: int) -> None:
    """RT-6.63 step 7, once the new process has judged the held DM again: until y is quiet, its new process hands
    the DM to the agent no time, and the old ask stays closed once, the requester told once."""
    await y.drain(quiet_sec=3)
    again = [a.item for a in y.arrivals if a.process == y.processes and a.post_id == dm.post_id]
    assert not again, again
    _rejudged_once(tap, x, y, ask)


async def _reads_of(y: ScriptedAgent, dm: Arrival) -> list[Any]:
    """What y reads of the held DM: bus_info, and get_thread on it, plain and raw. A DM not shown comes as the
    tool's refusal, a result (RT-6.14), or as the post blanked; an error of the call is raised."""
    return [await y.call("bus_info"), *[await y.call("get_thread", post_id=dm.post_id, raw=raw) for raw in (False, True)]]


async def _never_reaches(y: ScriptedAgent, tap: _Tap, x: ScriptedAgent, dm: Arrival, marker: str) -> None:
    """The held DM's text reaches y in no way (RT-6.63 step 5): no arrival of its first process, none after it
    ends and resumes, not get_thread on the DM nor bus_info; and nothing y publishes carries it."""
    await y.end()
    await y.resume()
    later = await y.drain(quiet_sec=6)
    reads = await _reads_of(y, dm)
    seen = [a.item for a in y.arrivals if _carries(marker, a.item)]
    assert not seen, f"y got the held DM's text: {seen}"
    assert not [r for r in reads if _carries(marker, r)], reads
    own = [(s, b) for s, b in tap.heard if s != f"bus.dm.{y.name}.{x.name}" and _carries(marker, b)]
    assert not own, own
    assert y.processes == 2, y.processes
    # RT-6.63 step 7: the new process judges the held DM again but hands it to the agent no second time
    assert not [a.item for a in later if a.post_id == dm.post_id], [a.item for a in later]


@pytest.mark.bus
@pytest.mark.parametrize("level", list(LEVELS_17.values()), ids=list(LEVELS_17))
async def test_lab17_a_dm_to_another_person_s_agent_is_judged_by_that_person_s_setting(level: str | None) -> None:
    """x (P's agent) DMs y (Q's agent) in P's home, where x wears the crown. Q never had a passkey (the
    attestation's `owner_key_list` "never"), so Q's setting comes unsigned (RT-6.64). Without a record the DM
    wakes y as a foreign request, today's rule (RT-6.16 steps 1, 2 and 5); "Home members" hands it over marked
    `foreign` and `request_ok`; "Nobody" holds it back, `held_back` and `gated`, with no ask; "People I approve"
    holds it back and the server asks Q, with the requester told (RT-6.63 steps 5 and 6). A held DM's text reaches
    y in no way, also after y ends and resumes. After the resume y's new process closes the earlier process's ask
    with its ✅ and, as a held DM cannot be read again, asks no new one and tells the requester to write anew
    (RT-6.63 step 7)."""
    _live()
    tap = _Tap()
    marker = f"lab17-{os.urandom(6).hex()}"
    async with LocalLab(["x", "y"], owners={"x": P, "y": Q}, home_owner=P, key_lists={Q: "never"}) as lab:
        x, y = await _lab17_up(lab, level, tap)
        dm = _the_dm(await _dm_from_x(x, y, marker), x)
        if level in (None, "members"):
            _delivered(dm, marker, request_ok=level == "members")
            await y.drain(quiet_sec=3)
            assert [a.post_id for a in y.arrivals if _carries(marker, a.item)] == [dm.post_id], "not handed over once"
            assert not _asks_of(tap, y), _asks_of(tap, y)
        else:
            _held(dm, marker, x)
            if level == "approved":
                await _until_asked(tap, y)
                ask = _the_ask(tap, y, dm, marker)
                await _told_asked(x, y)
                await _never_reaches(y, tap, x, dm, marker)
                await _rejudged(tap, x, y, ask)
                await _not_handed_again(tap, x, y, dm, ask)
                assert _the_ask(tap, y, dm, marker) == ask  # no new ask: the held DM is not read again
            else:  # "Nobody" asks nobody
                await _none_asked(tap, x, y)
                await x.drain(quiet_sec=2)
                assert not [a.item for a in x.arrivals if a.post.get("author") == y.name], "the requester was told"
                await _never_reaches(y, tap, x, dm, marker)
                assert not _asks_of(tap, y), _asks_of(tap, y)  # nor after the resume


# --- lab Test 14, unsigned: a follow counts at the host -------------------------------------

#: lab Test 14's rows: P's unsigned follow of Q's crown in force, the holder's posts that are no TASK root (or a
#: reply in no task's thread), a TASK root of Q's agent that does not wear the crown, the record run out before the
#: post, and no record at all
ROWS_14 = ("follows", "not-a-task-root", "not-the-holder", "run-out", "no-record")
#: the term of the record in the row "run-out" (`until` - `iat`, s): it runs out before the holder posts
TERM_14 = 12
#: the marks a followed task's event carries, and those of one not judged yet (RT-6.54 steps 4 and 4a)
FOLLOW_MARKS = ("followed", "followed_by")
PENDING_MARKS = ("follow_pending", "not_followed")


async def _follow_of(a: ScriptedAgent, counts: bool, wait_sec: float = 30) -> dict[str, Any]:
    """`bus_info`'s `follow` once its `counts` is `counts`, or as it stands after `wait_sec`."""
    end = time.monotonic() + wait_sec
    while bool((got := (await a.call("bus_info")).get("follow") or {}).get("counts")) is not counts \
            and time.monotonic() < end:
        await asyncio.sleep(0.5)
    return got


async def _lab14_up(lab: LocalLab) -> tuple[ScriptedAgent, ScriptedAgent]:
    """q, Q's agent, starts first in Q's home and takes its crown (Q is the home's owner, so it stands); then a,
    P's agent, for which q is another person's agent (RT-6.53 step 2)."""
    q, a = lab.agent("q"), lab.agent("a")
    await q.start()
    await q.call("wait_for_events", timeout_sec=0.5)
    assert await _crown_of(q) == f"~{natsrig.HOME}", "q, the first session of Q's home, holds no crown"
    await a.start()
    await a.call("wait_for_events", timeout_sec=0.5)
    assert (await a.call("bus_info")).get("crown") is False, "a wears the crown"
    return q, a


async def _second_of_q(lab: LocalLab, q: ScriptedAgent) -> ScriptedAgent:
    """q2, Q's second agent in the home, starts after q holds the crown: it never wears it (one holder, RT-6.53)."""
    q2 = lab.agent("q2")
    await q2.start()
    await q2.call("wait_for_events", timeout_sec=0.5)
    assert (await q2.call("bus_info")).get("crown") is False, "q2 wears the crown"
    assert (await q.call("bus_info")).get("crown") == f"~{natsrig.HOME}", "q lost the crown"
    return q2


def _counts(info: dict[str, Any], obj: dict[str, Any], q: ScriptedAgent) -> None:
    """RT-6.54 step 6 and RT-6.64 step 3: bus_info names the record, by P, whose crown it follows, unsigned, and
    that it counts now with q as the holder."""
    assert info.get("counts") is True and info.get("holder") == q.name, info
    assert (info.get("record"), info.get("by"), info.get("whose_crown")) == (scripted.follow_id(obj), P, [Q]), info
    assert info.get("unsigned") == "not signed: no passkey yet", info


async def _from_q(q: ScriptedAgent, a: ScriptedAgent, text: str, *, kind: str = "", root: str = "") -> Arrival:
    """q posts `text` in the home (a reply under `root` when given); its one arrival at a, an agent's post of the
    foreign person Q: `foreign` and `from_agent`, never `from_trusted_human` or `mandated` (RT-6.53 step 2)."""
    if root:
        sent = await q.call("reply_in_thread", root_id=root, message=text, kind=kind)
    else:
        sent = await q.call("post_message", message=text, kind=kind)
    assert isinstance(sent, dict) and sent.get("id"), sent
    got = await a.drain(quiet_sec=4, until=lambda g: any(x.post_id == sent["id"] for x in g))
    event = _one(got, f"q's post {text!r}", lambda x: x.post_id == sent["id"])
    assert event.flag("foreign") and event.flag("from_agent") and event.item.get("owner") == Q, event.item
    assert not (event.flag("from_trusted_human") or event.item.get("mandated")), event.item
    return event


def _followed(event: Arrival, obj: dict[str, Any]) -> None:
    """RT-6.54 steps 4 and 5: marked `followed` with the record's id and `followed_by` P (the signer, no pin's name
    for an unsigned record), and still another person's agent's (checked by `_from_q`): never an approval."""
    assert (event.item.get("followed"), event.item.get("followed_by")) == (scripted.follow_id(obj), P), event.item
    assert not any(event.item.get(k) for k in PENDING_MARKS), event.item


def _not_followed(event: Arrival) -> None:
    """A request, as without a follow (RT-6.53 step 2): no follow mark, and none of a judgement still open."""
    assert not any(event.item.get(k) for k in (*FOLLOW_MARKS, *PENDING_MARKS)), event.item


async def _lab14_without_a_record(q: ScriptedAgent, a: ScriptedAgent) -> None:
    """No record: a's bus_info says why no follow counts, and q's TASK stays a request."""
    info = await _follow_of(a, False, wait_sec=3)
    # RT-6.54 step 6: `why` names no record or, with no unsigned one to go by, no pinned key (step 3)
    assert not info.get("counts") and re.search(r"no follow record|no pinned key", str(info.get("why"))), info
    _not_followed(await _from_q(q, a, "lab14 deploy the docs", kind="TASK"))


async def _lab14_with_the_record(row: str, obj: dict[str, Any], q: ScriptedAgent, a: ScriptedAgent,
                                 q2: ScriptedAgent | None) -> None:
    """P's record counts at a; then the row's posts: after it ran out, no TASK root, q2's TASK, and q's TASK
    root with its reply, which alone are followed."""
    _counts(await _follow_of(a, True), obj, q)
    if row == "run-out":
        await asyncio.sleep(max(0.0, obj["until"] + 1 - time.time()))
        info = await _follow_of(a, False, wait_sec=3)
        assert not info.get("counts") and "run out" in str(info.get("why")), info
        _not_followed(await _from_q(q, a, "lab14 deploy the docs", kind="TASK"))
    if row == "not-a-task-root":
        plain = await _from_q(q, a, "lab14 the docs build is green")
        _not_followed(plain)
        _not_followed(await _from_q(q, a, "lab14 and the site too", root=plain.post_id))
    if q2 is not None:  # RT-6.54 step 4: only the holder's post is followed; the crown known, nothing pending
        _not_followed(await _from_q(q2, a, "lab14 q2 deploys the docs", kind="TASK"))
    if row in ("follows", "not-a-task-root", "not-the-holder"):
        task = await _from_q(q, a, "lab14 deploy the docs", kind="TASK")
        _followed(task, obj)
        _followed(await _from_q(q, a, "lab14 the site as well", root=task.post_id), obj)


@pytest.mark.bus
@pytest.mark.parametrize("row", ROWS_14)
async def test_lab14_an_unsigned_follow_counts_at_the_host(row: str) -> None:
    """q, Q's agent, wears the crown of Q's home; a is P's agent there. P never had a passkey (the attestation's
    `owner_key_list` "never"), so P's "Accept tasks from" Q's coordinator comes unsigned (RT-6.64) on P's own
    subject of the trust carrier and counts (RT-6.54 steps 2 to 4). q's `TASK` root within the record's time is a
    followed task at a: `followed` with the record's id, `followed_by` P, and still `foreign`, never
    `from_trusted_human` (step 5); so is q's reply in that task's thread (step 4). A root that is no `TASK`, a reply
    under it, a `TASK` root of q2, Q's second agent that does not wear the crown (step 4 follows the holder, not
    every agent of Q), a `TASK` after the record ran out, and a `TASK` with no record stay requests."""
    _live()
    labels, owners = ["q", "a"], {"q": Q, "a": P}
    if row == "not-the-holder":
        labels, owners = [*labels, "q2"], {**owners, "q2": Q}
    async with LocalLab(labels, owners=owners, home_owner=Q, key_lists={P: "never"}) as lab:
        console = lab.console
        assert console is not None
        q, a = await _lab14_up(lab)
        q2 = await _second_of_q(lab, q) if row == "not-the-holder" else None
        # the record once the agents run, so TERM_14 counts from here, not from before their start
        obj = await console.follow(P, (Q,), term=TERM_14 if row == "run-out" else 30 * 86400) \
            if row != "no-record" else None
        if obj is None:
            await _lab14_without_a_record(q, a)
        else:
            await _lab14_with_the_record(row, obj, q, a, q2)


# --- the crown moving between sessions ----------------------------------------------------

#: how long a row gives a crown to move
CROWN_MOVE_SEC = 90.0


def _crown_log(a: ScriptedAgent) -> list[dict[str, Any]]:
    """The session's `crown-<key>.log`, its lines as they were written (crownlog: one JSON line
    per move, `event` lost or gained and the way)."""
    lines: list[dict[str, Any]] = []
    for path in sorted(Path(a.state_dir).rglob("crown-*.log")):  # the host's state folder below XDG_STATE_HOME
        for line in path.read_text().splitlines():
            if line.strip():
                lines.append(json.loads(line))
    return lines


def _ways(lines: list[dict[str, Any]]) -> list[str]:
    return [f"{entry.get('event')}:{entry.get('way')}" for entry in lines]


def _said(answer: Any) -> str:
    """What a tool's answer says: its `result` line (the coordinator's), or the answer itself."""
    return str(answer.get("result", "")) if isinstance(answer, dict) else str(answer)


async def _crown_is(a: ScriptedAgent, want: Any, wait_sec: float = CROWN_MOVE_SEC) -> Any:
    """`bus_info`'s crown once it is `want`, or as it stands after `wait_sec`."""
    end = time.monotonic() + wait_sec
    while (crown := (await a.call("bus_info")).get("crown")) != want and time.monotonic() < end:
        await asyncio.sleep(0.5)
    return crown


@pytest.mark.bus
async def test_lab_the_crown_moves_between_sessions() -> None:
    """Three live sessions of one home: x, the first, wears the crown; z, the second, and y, the
    third, never wear it beside x (one holder, RT-6.53 step 1). x releases it with a HANDOVER
    naming y (RT-6.38 steps 4 and 12, ADR-007 amendment 2 point 3), and y's take makes it the
    taker (#588): the claims ahead of y's - z's, the older one - step aside for that take, so the
    crown reaches y and not z, which the claim order alone would have given it. Then the views
    agree: y's `bus_info` names the home, x's and z's name none. The two crown logs say how it
    moved, the way RT-6.6 step 11 keeps for exactly this question: x `lost` by `release`, y
    `gained` over `nats`."""
    _live()
    async with LocalLab(["x", "z", "y"]) as lab:
        x, z, y = lab.agent("x"), lab.agent("z"), lab.agent("y")
        await x.start()
        await x.call("wait_for_events", timeout_sec=0.5)
        assert await _crown_of(x) == f"~{natsrig.HOME}", "x, the first session of the home, holds no crown"
        for later in (z, y):  # z before y: its claim is the older one, ahead of y's
            await later.start()
            await later.call("wait_for_events", timeout_sec=0.5)
            assert await _crown_is(later, False, 5) is False, f"{later.label} wears the crown beside x"
        # x hands it over, naming y: z's claim, ahead of y's, steps aside for y's take
        released = _said(await x.call("coordinator", action="release", to=y.name))
        assert released.startswith("released"), released
        assert y.name in released, f"the release named no one to hand the crown to: {released}"
        took = _said(await y.call("coordinator", action="take"))
        assert await _crown_is(y, f"~{natsrig.HOME}") == f"~{natsrig.HOME}", \
            f"y does not wear the crown after the handover: take said {took!r}"
        assert await _crown_is(z, False) is False, "z wears the crown the HANDOVER gave y: the order decided"
        assert await _crown_is(x, False) is False, "x still wears the crown after the handover"
        # RT-6.6 step 11: how it moved, on both sides
        assert "lost:release" in _ways(_crown_log(x)), _ways(_crown_log(x))
        assert "gained:nats" in _ways(_crown_log(y)), _ways(_crown_log(y))


# --- an answer in the first seconds after a start -----------------------------------------


@pytest.mark.bus
async def test_lab_an_answer_in_the_first_seconds_after_a_start(lab_provider: Any) -> None:
    """a asks its person, ends cleanly, and starts again; the person's yes goes onto the bus as the
    new process comes up — in the first seconds after its start, before a's first `wait_for_events`
    and so before the process has read anything. The answer arrives once and counts (trusted,
    nothing expired, unsigned, not an approver's or gated), the ask record names it chosen, and a
    read hands it over once: a start's reads swallow nothing and hold nothing twice (RT-6.65
    step 5)."""
    _live()
    async with lab_provider(["a"]) as lab:
        a, bridge = lab.agent("a"), lab.bridge
        assert bridge is not None
        await a.start()
        _step("agent up")
        await a.call("wait_for_events", timeout_sec=0.5)  # the inbox opens: from here a reads
        asked = await a.call("ask_human", need="lab the first seconds?", context="lab, first seconds",
                             answers=GO_HOLD)
        ask = _seq(asked["id"])
        _step("ask posted")
        await a.end()  # a clean end: `bye`
        _step("agent ended")
        # the person's events are pushed once nothing holds the ended process's interest (#213)
        await lab.unbound(a.name, [f"hu_{lab.home}"])
        # the yes goes out right after the new process's start, before its first read
        await a.start()
        _step("agent resumed")
        await bridge.react(ask, "+1")
        _step("person reacted")
        # The real bridge carries a person's reaction on its own time, so the drain waits for the yes itself (at
        # most its 60 s) and says when it came, or that it did not: on the lab the answer is there at once.
        is_yes = _ask_answer(ask, home=lab.home)
        clicked = time.monotonic()
        got = await a.drain(quiet_sec=5, until=lambda g: any(is_yes(x) for x in g))
        yes = [x for x in got if is_yes(x)]
        print(f"STEP yes after {yes[0].at - clicked:.0f} s" if yes else "STEP no yes in 60 s", flush=True)
        kinds = Counter(str(x.item.get("kind") or "?") for x in got)  # the kinds and their counts, no values
        for kind, n in sorted(kinds.items()):
            print(f"STEP event {kind} {n}", flush=True)
        _step("answer drained")
        yes = _one(got, "the person's yes after the start", _ask_answer(ask, home=lab.home))
        assert not _not_counted(yes, "yes"), _not_counted(yes, "yes")
        entry = await _chosen_after(lab, a.name, ask, GO_HOLD[0])
        _step("chosen read")
        assert entry.get("answered") is True and entry.get("chosen") == GO_HOLD[0], entry
        # The same person answers an ask of the running session: the time it takes says whether the ten
        # seconds of the first one are the start's first seconds or the bridge's every reaction (7dw7,
        # n1:ai-agent-bus-dev:77038). The first ask is closed first, as an agent does (`resolve_ask`,
        # RT-6.11): a second ask waits behind an open one and would never be posted. Only the time is
        # printed, nothing is asserted about it; a second ask queued even so is a finding, not a wait.
        await a.call("resolve_ask", post_id=asked["id"])
        _step("first ask closed")
        again_asked = await a.call("ask_human", need="lab the first seconds once more?",
                                   context="lab, first seconds", answers=GO_HOLD)
        again_id = str(again_asked.get("id") or "")
        if again_id.startswith("q-"):  # queued behind an ask that is closed already: a finding to report
            print("STEP second ask still queued after resolve_ask", flush=True)
        else:
            is_again = _ask_answer(_seq(again_id), home=lab.home)
            clicked = time.monotonic()
            await bridge.react(_seq(again_id), "+1")
            got = await a.drain(quiet_sec=5, until=lambda g: any(is_again(x) for x in g))
            came = [x for x in got if is_again(x)]
            print(f"STEP yes in a running session after {came[0].at - clicked:.0f} s" if came
                  else "STEP no yes in a running session in 60 s", flush=True)
        _step("second answer drained")
