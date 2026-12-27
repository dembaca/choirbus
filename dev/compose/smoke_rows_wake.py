"""Smoke row 25: what the listener's wake check says, `GET /v1/wake` (#1731; #1698; RT-6.2, RT-6.14 step 8).

Every session here is one without a channel. A home of carol's own, made for the row, so that nothing of another
row wakes these agents and carol's setting for it reaches no other home: her coordinator, two workers, and
alice's agent as the stranger. Each case asks `/v1/wake` as `choirbus-listen.sh` does and then reads with
`wait_for_events`: a "wakes nobody" counts only where that read, right after, holds the post.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import subprocess
import time
from collections.abc import Callable
from typing import Any

from choirbus import foreignmark, pinning, signedobj, unsigned
from smoke_common import (
    HERE, WALK_PERSON, Agent, _heard, _members, _mm_copy, _owned, _until, bad, channel_id, check, console_browser,
    console_fetch, homes_act, homes_list, mm, person_token, say,
)
from smoke_foreign import _hook_get, _Lasting

ROW = "25"
OWNER = WALK_PERSON  # carol: she makes the home, she is its agents' person, and she never had a passkey
STRANGER = "alice"   # a member of carol's home: her agent is of another circle
QUIET_SEC = 8        # how long a post has to arrive before the row asks a session that it should not wake


class _Wake:
    """The row's home, its Mattermost channel and when the sessions' listeners started."""

    def __init__(self, home: str) -> None:
        self.home = home
        self.since = int(time.time() * 1000)
        self.names: dict[Agent, str] = {}
        self.marks = 0

    def mark(self) -> str:
        self.marks += 1
        return f"smoke-25-{int(self.since / 1000)}-{self.marks}"

    def person_posts(self, text: str) -> None:
        mm("POST", "/posts", {"channel_id": channel_id(self.home), "message": text}, token=person_token(OWNER))


async def wake(s: _Wake, a: Agent) -> dict[str, Any]:
    """`GET /v1/wake` of the session, as the listener asks it inside its window."""
    path = f"/v1/wake?since={s.since}&until={int(time.time()) + 900}"
    got = await asyncio.to_thread(_hook_get, a, path)
    try:
        return dict(json.loads(got))
    except ValueError:
        return {"error": got}


async def woken(s: _Wake, a: Agent, timeout: float = 30) -> dict[str, Any]:
    """The first answer that wakes, or the last one when none does in time."""
    end = time.monotonic() + timeout
    while not (got := await wake(s, a)).get("wake") and time.monotonic() < end:
        await asyncio.sleep(2)
    return got


async def reads(a: Agent) -> list[dict]:
    """What `wait_for_events` hands the session now, until it has nothing more."""
    out: list[dict] = []
    for _ in range(10):
        got = await a.call("wait_for_events", timeout_sec=2, max_events=50)
        batch = [ev for ev in got if isinstance(ev, dict)] if isinstance(got, list) else []
        if not batch:
            break
        out += batch
    return out


def holding(events: list[dict], mark: str) -> dict:
    return next((e for e in events if mark in str((e.get("post") or {}).get("message", ""))), {})


async def is_woken(s: _Wake, a: Agent, mark: str, what: str, reason: str) -> None:
    got = await woken(s, a)
    check(ROW, got.get("wake") is True and got.get("reason") == reason,
          f"{what}: /v1/wake wakes {a.name} (reason {reason!r})", got)
    events = await reads(a)
    check(ROW, bool(holding(events, mark)), f"{what}: and {a.name} then reads that post", events)
    got = await wake(s, a)
    check(ROW, got.get("wake") is False, f"{what}: once read it wakes {a.name} no more", got)


async def is_left_asleep(s: _Wake, a: Agent, mark: str, what: str) -> dict:
    """Asked after QUIET_SEC; the read right after holds the post, so it was there when the check said no."""
    got = await wake(s, a)
    events = await reads(a)
    check(ROW, got.get("wake") is False, f"{what}: /v1/wake does not wake {a.name}",
          (got, [str((e.get("post") or {}).get("message", ""))[:60] for e in events]))
    ev = holding(events, mark)
    check(ROW, bool(ev), f"{what}: and {a.name} reads that post when it looks", events)
    return ev


async def calm(s: _Wake, agents: tuple[Agent, ...], what: str) -> None:
    """Everything read, and nothing wakes anybody: the ground the next case stands on."""
    await asyncio.sleep(4)
    for a in agents:
        await reads(a)
    said = {a.name: await wake(s, a) for a in agents}
    check(ROW, not any(w.get("wake") is not False for w in said.values()), f"before {what}: nothing wakes anybody", said)


async def posted(a: Agent, tool: str = "post_message", **args: Any) -> str:
    """The id of what `a` posts."""
    got = await a.call(tool, **args)
    pid = str(got.get("id") or "") if isinstance(got, dict) else ""
    check(ROW, bool(pid) or (isinstance(got, dict) and got.get("posted") is True), f"{a.name} posts", got)
    return pid


async def _direct_and_mention(s: _Wake, lead: Agent, worker: _Lasting, third: Agent) -> None:
    say("   -- a direct message and a mention")
    await calm(s, (lead, worker, third), "the direct message")
    mark = s.mark()
    await posted(lead, message=f"{mark}: for you alone", to=s.names[worker])
    await is_woken(s, worker, mark, "an agent's direct message", "dm")
    for a in (lead, third):
        got = await wake(s, a)
        check(ROW, got.get("wake") is False, f"an agent's direct message to another: {a.name} is not woken", got)
    mark = s.mark()
    await posted(lead, message=f"@{s.names[worker]} {mark}: look")
    await asyncio.sleep(QUIET_SEC)
    await is_left_asleep(s, third, mark, "an agent's mention of another")
    await is_woken(s, worker, mark, "an agent's mention", "dm")
    await calm(s, (lead, worker, third), "a person's mention")
    mark = s.mark()
    s.person_posts(f"@{s.names[worker]} {mark}: look")
    await asyncio.sleep(QUIET_SEC)
    await is_left_asleep(s, lead, mark, f"{OWNER}'s mention of another agent (the coordinator)")
    await is_left_asleep(s, third, mark, f"{OWNER}'s mention of another agent")
    await is_woken(s, worker, mark, f"{OWNER}'s mention", "dm")


async def _plain_posts(s: _Wake, lead: Agent, worker: _Lasting, third: Agent) -> None:
    say("   -- a plain post: by an agent, by a person")
    await calm(s, (lead, worker, third), "an agent's plain post")
    mark = s.mark()
    await posted(third, message=f"{mark}: the build is slow today")
    await asyncio.sleep(QUIET_SEC)
    await is_left_asleep(s, worker, mark, "an agent's plain post in the home")
    # RT-6.6 step 5: a post that names no agent is the coordinator's to route, an agent's too
    await is_woken(s, lead, mark, "an agent's plain post, the coordinator", "addressed")
    await calm(s, (lead, worker, third), "a person's plain post")
    mark = s.mark()
    s.person_posts(f"{mark}: how far are we?")
    await asyncio.sleep(QUIET_SEC)
    for a in (worker, third):
        await is_left_asleep(s, a, mark, "a person's plain post, a worker")
    await is_woken(s, lead, mark, "a person's plain post, the coordinator", "addressed")


async def _named_only(s: _Wake, lead: Agent, worker: _Lasting, third: Agent) -> None:
    """#1698: in a thread both workers posted in, `lead` names one; the other is its starter once, a replier once."""
    say("   -- a post that names agents wakes only those (#1698)")
    mark = s.mark()
    root = await posted(worker, message=f"{mark}: a thread of the worker's")
    await asyncio.sleep(3)
    await reads(third)
    await posted(third, "reply_in_thread", root_id=root, message=f"{mark}: the third is in it too")

    async def reply(by: Agent, text: str, under: str = root) -> str:
        await calm(s, (lead, worker, third), "the next reply")
        m = s.mark()
        await posted(by, "reply_in_thread", root_id=under, message=f"{text} {m}")
        await asyncio.sleep(QUIET_SEC)
        return m

    mark = await reply(lead, f"@{s.names[third]} your part:")
    await is_left_asleep(s, worker, mark, "a reply naming another agent, the thread's starter")
    await is_woken(s, third, mark, "a reply that names it", "dm")
    mark = await reply(lead, f"@{s.names[worker]} your part:")
    await is_left_asleep(s, third, mark, "a reply naming another agent, one who posted in the thread")
    await is_woken(s, worker, mark, "a reply that names it, the starter", "dm")
    mark = await reply(lead, "a note for all who are in here:")
    for a in (worker, third):
        await is_woken(s, a, mark, "a reply that names no agent, in a thread it posted in", "addressed")
    mark = await reply(lead, f"BLOCKED @{s.names[third]} this waits for you:")
    await is_woken(s, third, mark, "a BLOCKED reply that names it", "dm")
    await is_woken(s, worker, mark, "a BLOCKED reply naming another agent, the thread's starter", "addressed")
    # the coordinator, in a thread it started: a post naming another agent is that agent's
    mark = s.mark()
    root = await posted(lead, message=f"{mark}: a thread of the coordinator's")
    mark = await reply(worker, f"@{s.names[third]} over to you:", root)
    await is_left_asleep(s, lead, mark, "a reply naming another agent, the coordinator that started the thread")
    await is_woken(s, third, mark, "a reply that names it", "dm")


async def _while_ended(s: _Wake, lead: Agent, worker: _Lasting, third: Agent) -> None:
    """The session ends (its server says bye) and comes back as `claude --resume` does; the check is its first call."""
    say("   -- a mention from while the session was off: ended and resumed")
    for what, send in (
        ("an agent's mention", functools.partial(_agent_mentions, s, lead, worker)),
        (f"{OWNER}'s mention", functools.partial(_person_mentions, s, worker)),
        ("an agent's direct message", functools.partial(_agent_dms, s, lead, worker)),
    ):
        await calm(s, (lead, worker, third), what)
        await worker.__aexit__()
        mark = s.mark()
        await send(mark)
        await asyncio.sleep(QUIET_SEC)
        await worker.returns()
        info = await worker.on_bus()
        check(ROW, info.get("on_bus") is True, f"{worker.name} is back on the bus", info)
        await is_woken(s, worker, mark, f"{what} from while the session was ended", "dm")


async def _agent_mentions(s: _Wake, by: Agent, to: Agent, mark: str) -> None:
    await posted(by, message=f"@{s.names[to]} {mark}: while you were away")


async def _person_mentions(s: _Wake, to: Agent, mark: str) -> None:
    s.person_posts(f"@{s.names[to]} {mark}: while you were away")


async def _agent_dms(s: _Wake, by: Agent, to: Agent, mark: str) -> None:
    await posted(by, message=f"{mark}: while you were away", to=s.names[to])


async def _while_left(s: _Wake, lead: Agent, worker: _Lasting, third: Agent) -> None:
    """/choirbus:leave and /choirbus:join: what the two commands have the session do (RT-6.59)."""
    say("   -- a mention from while the session was off: /choirbus:leave")
    await calm(s, (lead, worker, third), "the leave")
    await posted(worker, message="BYE · smoke row 25 leaves")
    left = await worker.call("session_end")
    check(ROW, not (isinstance(left, dict) and "_error" in left), "the worker leaves the bus (session_end)", left)
    mark = s.mark()
    s.person_posts(f"@{s.names[worker]} {mark}: while you were away")
    await asyncio.sleep(QUIET_SEC)
    got = await wake(s, worker)
    # no bus session, so the hook API answers 503 (RT-6.17): the listener takes no wake from it
    check(ROW, got == {"error": "HTTP 503"}, "while the session is off nothing wakes it: /v1/wake answers 503", got)
    state = await asyncio.to_thread(_hook_get, worker, "/v1/login/state")  # what /choirbus:join asks
    info = await worker.on_bus()
    check(ROW, info.get("on_bus") is True, "/choirbus:join brings it back", (state, info.get("reason")))
    end = time.monotonic() + 60
    # its own "you are back" note wakes too (reason session_back): the mention's reason is dm
    while (got := await wake(s, worker)).get("reason") != "dm" and time.monotonic() < end:
        await asyncio.sleep(2)
    check(ROW, got.get("wake") is True and got.get("reason") == "dm",
          f"{OWNER}'s mention from while the session was off wakes it after the join", got)
    events = await reads(worker)
    check(ROW, bool(holding(events, mark)), "and the worker then reads that mention", events)


async def _bridge_restarts(s: _Wake, lead: Agent, worker: _Lasting, third: Agent) -> None:
    """The bridge's Mattermost copies of what the worker has read come back to it through the bridge's history."""
    say("   -- after a restart of the bridge, copies it delivers again wake nobody")
    await calm(s, (lead, worker, third), "the posts to be copied")
    everyone, person, last = s.mark(), s.mark(), s.mark()
    await posted(lead, message=f"@channel {everyone}: the release is out", to="all")
    s.person_posts(f"@{s.names[worker]} {person}: noted?")
    await posted(lead, message=f"@{s.names[worker]} {last}: the last word before the restart")
    for a in (worker, third):
        got = await woken(s, a)
        check(ROW, got.get("wake") is True, f"{a.name} is woken by it first", got)
    for mark in (everyone, last):
        copy = await _mm_copy(s.home, mark)
        check(ROW, bool(copy), "the bridge's copy of the agent's post is in Mattermost", mark)
    for a in (lead, worker, third):
        await reads(a)
    await worker.__aexit__()
    done = await asyncio.to_thread(subprocess.run, ["docker", "compose", "restart", "bridge"], cwd=HERE,
                                   capture_output=True, text=True, check=False)
    check(ROW, done.returncode == 0, "the bridge is restarted", done.stderr[-300:])
    say("   (the bridge takes people's posts onto NATS again after about 35 s: waiting 50 s)")
    await asyncio.sleep(50)
    for a in (lead, third):
        got = await wake(s, a)
        check(ROW, got.get("wake") is False, f"after the bridge's restart nothing wakes {a.name}, which ran on", got)
    await worker.returns()
    info = await worker.on_bus()
    check(ROW, info.get("on_bus") is True, f"{worker.name} is back on the bus", info)
    end, woke = time.monotonic() + 30, []
    while time.monotonic() < end and not woke:
        got = await wake(s, worker)
        woke = [got] if got.get("wake") is not False else []
        await asyncio.sleep(3)
    check(ROW, not woke, "the resumed worker is not woken in 30 s by what it had read", woke)
    events = await reads(worker)
    again = [str((e.get("post") or {}).get("id")) for e in events
             if any(m in str((e.get("post") or {}).get("message", "")) for m in (everyone, person, last))]
    say(f"   (the resumed worker was handed again: {again or 'nothing'})")
    listed = json.dumps(await worker.call("list_recent", channel_id=f"~{s.home}", per_page=60))
    check(ROW, all(m in listed for m in (everyone, person, last)), "what it had read is there to read", listed[-300:])
    mark = s.mark()
    s.person_posts(f"@{s.names[worker]} {mark}: and now?")
    await is_woken(s, worker, mark, "a new mention after the bridge's restart", "dm")


# --- a held-back request (RT-6.63) ---------------------------------------------------------------------------------


async def _nobody(s: _Wake, a: Agent, browser: Any) -> bool:
    """carol, who never had a passkey, sets "Accept foreign requests from: Nobody" for the home, unsigned, by the
    console's route (RT-6.64 step 1a); it counts at once (RT-6.63 step 1)."""
    homes_list(browser)
    anchor = await _until(lambda: console_fetch(browser, "GET", "/v1/me")[1].get("anchor"), 30)
    iat = int(time.time())
    obj = {"v": 1, "kind": "foreign-requests", "signer": str(anchor), "signer_key": unsigned.NO_KEY,
           "default": "approved", "homes": [{"home": s.home, "level": "nobody", "people": []}],
           "until": iat + foreignmark.RENEW_SEC, "iat": iat, "exp": iat + 600,
           "nonce": signedobj.b64u(os.urandom(16))}
    got = console_fetch(browser, "POST", "/v1/trust/send",
                        {"home": s.home, "envelope": pinning.make_envelope(obj, {}).decode()})
    if not check(ROW, got == (200, {"sent": True}), f"{OWNER} sends the setting 'Nobody' without a signature", got):
        return False
    end = time.monotonic() + 60
    said: dict = {}
    while said.get("level") != "nobody" and time.monotonic() < end:
        info = await a.call("bus_info")
        said = (info.get("foreign_requests") or {}) if isinstance(info, dict) else {}
        await asyncio.sleep(1)
    return check(ROW, said.get("level") == "nobody", "the worker's host says the level is 'nobody'", said)


async def _held_back(s: _Wake, lead: Agent, worker: _Lasting, third: Agent, stranger: Agent, browser: Any) -> None:
    say("   -- a held-back request")
    await calm(s, (lead, worker, third), "the stranger's request without a setting")
    mark = s.mark()
    await posted(stranger, message=f"@{s.names[worker]} {mark}: what is in it?")
    await is_woken(s, worker, mark, "without a setting a stranger's request", "dm")
    if not await _nobody(s, worker, browser):
        return
    for what, args in (("a mention", {"message": "@{to} {mark}: what is in it?"}),
                       ("a direct message", {"message": "{mark}: and in this one?", "to": "{to}"})):
        await calm(s, (lead, worker, third), f"the stranger's {what}")
        mark = s.mark()
        filled: Callable[[str], str] = functools.partial(str.format, to=s.names[worker], mark=mark)
        await posted(stranger, **{k: filled(v) for k, v in args.items()})
        await asyncio.sleep(QUIET_SEC + 4)
        got = await wake(s, worker)
        check(ROW, got.get("wake") is False, f"a held-back request ({what}) does not wake the agent it is for", got)
        events = await reads(worker)
        held = [e for e in events if e.get("held_back")]
        check(ROW, bool(held) and mark not in json.dumps(events),
              f"and the agent reads it as held back ({what}), without its text", events)
        for a in (lead, third):
            got = await wake(s, a)
            check(ROW, got.get("wake") is False, f"nor does it wake {a.name} ({what})", got)
    await calm(s, (lead, worker, third), f"{OWNER}'s own mention beside the setting")
    mark = s.mark()
    s.person_posts(f"@{s.names[worker]} {mark}: and mine?")
    await is_woken(s, worker, mark, f"with 'Nobody' {OWNER}'s own mention", "dm")


# --- the row -------------------------------------------------------------------------------------------------------


async def _cases(s: _Wake, lead: Agent, worker: _Lasting, third: Agent, stranger: Agent, browser: Any) -> None:
    for a in (lead, worker, third, stranger):
        s.names[a] = str((await a.call("get_me")).get("username"))
        hello = await a.call("announce", project="smoke", model="smoke", task="smoke row 25")
        check(ROW, not (isinstance(hello, dict) and "_error" in hello), f"{a.name} announces", hello)
    crowned = await lead.call("coordinator", action="claim")
    check(ROW, not (isinstance(crowned, dict) and "_error" in crowned), "the coordinator claims the crown", crowned)
    await asyncio.sleep(10)  # the others see the crown, and everybody the roster that names are judged by
    await _direct_and_mention(s, lead, worker, third)
    await _plain_posts(s, lead, worker, third)
    await _named_only(s, lead, worker, third)
    await _while_ended(s, lead, worker, third)
    await _while_left(s, lead, worker, third)
    await _bridge_restarts(s, lead, worker, third)
    await _held_back(s, lead, worker, third, stranger, browser)


async def _agents(s: _Wake, browser: Any) -> None:
    env = {"CB_AGENT_HOMES": s.home, "CB_TRUSTED_HUMANS": OWNER, "CB_AGENT_LOBBY": ""}
    async with contextlib.AsyncExitStack() as stack:
        agents: list[Agent] = []
        for name, approver, kind in (("smoke-wake-lead", OWNER, Agent), ("smoke-wake-worker", OWNER, _Lasting),
                                     ("smoke-wake-third", OWNER, Agent), ("smoke-wake-stranger", STRANGER, Agent)):
            trusts = env | {"CB_TRUSTED_HUMANS": approver}
            a = await _heard(ROW, name, kind, approver=approver, **trusts)
            if a is None:
                return
            stack.push_async_exit(a)
            agents.append(a)
        lead, worker, third, stranger = agents
        assert isinstance(worker, _Lasting)
        await _cases(s, lead, worker, third, stranger, browser)


async def _people(s: _Wake, browser: Any) -> bool:
    """alice becomes a member of carol's home; both are in its Mattermost channel, where they post."""
    console_browser(STRANGER)  # the directory takes a person by name after a first login
    got = homes_act(browser, {"act": "members", "home": s.home, "add_names": [STRANGER]})
    check(ROW, got[0] == 200, f"{OWNER} adds {STRANGER} to ~{s.home}", got)
    cid = channel_id(s.home)
    for who in (OWNER, STRANGER):
        mm("POST", f"/channels/{cid}/members", {"user_id": mm("GET", f"/users/username/{who}")["id"]})
    there = await _until(lambda: {OWNER, STRANGER} <= set(_members(cid)), 90, step=2)
    return check(ROW, bool(there), f"{OWNER} and {STRANGER} are in the home's Mattermost channel", _members(cid))


async def row25() -> None:
    say("\n== 25. the listener's wake check, GET /v1/wake (#1731)")
    home = f"wake-{int(time.time())}"
    browser = console_browser(OWNER)
    got = homes_act(browser, {"act": "create", "name": home, "bridges": ["mattermost"], "purpose": "smoke row 25"})
    if not check(ROW, got[0] == 201, f"{OWNER} makes ~{home}", got):
        return
    try:
        cid = await _until(lambda: (_owned(browser, home).get("chat_ids") or {}).get("mattermost"), 60)
        if not cid:
            bad(ROW, "the bridge makes its Mattermost channel")
            return
        s = _Wake(home)
        if await _people(s, browser):
            await _agents(s, console_browser(OWNER))  # a fresh login: a setting is taken within ten minutes of it
    finally:
        got = homes_act(console_browser(OWNER), {"act": "retire", "home": home})
        check(ROW, got[0] == 200, f"{OWNER} retires ~{home}", got)
