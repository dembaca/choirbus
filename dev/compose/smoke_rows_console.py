"""Smoke rows 10, 15, 16 and 17: goals, and what the console or the login service's `dir` sets for a home (the
halt, the signed settings, access given late or taken away)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from choirbus import attest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from smoke_common import (
    Agent, BRIDGE, CONSOLE, HERE, HOME_CH, PRIVATE_CH, PROJECT, SECRETS, WALK_PERSON, _heard_until, _mm_channel,
    _names_holding, _posts, _until, alice_token, authd_log, channel_id, check, console_browser, console_fetch,
    dir_cmd, events_until, logged_in, mentions, mm, say,
)


def console_goals(user: str, timeout: float = 45, want: str = "") -> tuple[int, Any]:
    """The console's `/v1/goals?by=home&scope=everyone` for `user`, who logs in at the console as a
    browser would (Keycloak's form), polled until a goal shows (the goal `want`, when named) or the time ends;
    (status, JSON or text)."""
    browser = console_browser(user)
    end = time.monotonic() + timeout
    status, body = 0, None
    while time.monotonic() < end:
        status, _url, text = browser.go("GET", f"{CONSOLE}/v1/goals?by=home&scope=everyone")
        try:
            body = json.loads(text)
        except ValueError:
            body = text[:200]
        shown = [g["id"] for grp in body.get("groups", []) for g in grp["goals"]] if isinstance(body, dict) else []
        if status != 200 or (want in shown if want else bool(shown)):
            break
        time.sleep(2)
    return status, body


# The session of a private home: its home is that channel alone.
PRIVATE_ENV = {"CB_AGENT_HOMES": PRIVATE_CH}


def _goal_ids(body: Any) -> dict[str, dict]:
    """The goals of a /v1/goals answer by id."""
    if not isinstance(body, dict):
        return {}
    return {g["id"]: g for grp in body.get("groups", []) for g in grp["goals"]}


async def _crown_writes(row: str, a: Agent, b: Agent, goal_id: str, home: str) -> tuple[Agent, Agent] | None:
    """Whichever of the two sessions holds the home's crown writes a goal with two steps (the bridge
    reads the crown claims, which settle within a minute); the other is refused, naming the crown."""
    goals = [{"id": goal_id, "title": f"Row 10 goal in {home}", "state": "active", "estimate": {"percent": 40},
              "steps": [{"name": "first step", "state": "done"}, {"name": "second step", "state": "in-progress"}]}]
    writer: Agent | None = None
    other: Agent | None = None
    got: Any = None
    for _ in range(25):
        for x, y in ((a, b), (b, a)):
            got = await x.call("goal", action="write", goals=goals)
            if isinstance(got, dict) and got.get("stored"):
                writer, other = x, y
                break
        if writer is not None:
            break
        await asyncio.sleep(3)
    if not check(row, writer is not None and other is not None,
                 f"{home}: the session that holds the crown writes a goal with two steps: stored", got):
        return None
    assert writer is not None and other is not None
    refused = await other.call("goal", action="write", goals=goals)
    check(row, isinstance(refused, dict) and "crown" in str(refused.get("refused", "")),
          f"{home}: the other session is refused the write, naming the crown", refused)
    return writer, other


async def _peer_reads(row: str, writer: Agent, other: Agent, goal_id: str, home: str) -> None:
    """A second agent of the home reads the record through goal read; the same owner's agents are
    peers (the account records of the seed bind the owner), so neither the writer's ordinary post
    nor its goal record is marked foreign."""
    got: Any = None
    record = None
    for _ in range(30):
        got = await other.call("goal", action="read")
        rec = got.get("record") if isinstance(got, dict) else None
        if rec and any(g.get("id") == goal_id for g in rec.get("goals", [])):
            record = rec
            break
        await asyncio.sleep(1)
    if not check(row, record is not None, f"{home}: a second agent reads it through goal read"):
        return
    g = next(g for g in record["goals"] if g["id"] == goal_id)
    check(row, len(g.get("steps", [])) == 2 and record.get("by"), f"{home}: its two steps and the writer's name", record)
    me_other = await other.call("get_me")
    name_other = ((me_other or {}).get("username") or (me_other or {}).get("name")) if isinstance(me_other, dict) else ""
    tok = f"smoke-10-label-{int(time.time())}"
    await writer.call("post_message", message=f"@{name_other} row 10 {tok}")
    ev = await events_until(other, mentions(tok))
    if check(row, ev is not None, f"{home}: the writer's ordinary post reaches the reader, with its label"):
        check(row, not ev.get("foreign"), f"{home}: a same-owner agent is a peer, not foreign", ev.get("owner"))
    check(row, "written_by_foreign" not in got, f"{home}: a peer's goal record is not marked foreign",
          {k: v for k, v in got.items() if k != "record"})


def _console_checks(row: str, who: str, body: Any, status: int, public_id: str, private_id: str, sees_private: bool) -> None:
    goals = _goal_ids(body)
    shown = goals.get(public_id)
    if check(row, shown is not None, f"{who} at the console: /v1/goals shows web-app's goal (a public channel's)",
             (status, str(body)[:200])):
        # The writers are alice's agents: foreign to bob, an operator of another owner, so his card says so.
        check(row, len(shown["steps"]) == 2 and shown["writtenByName"] and shown.get("foreign") is (who != "alice"),
              f"{who}: with its two steps and the writer, and {'the' if who != 'alice' else 'no'} "
              "'written by an agent of another owner' mark", shown)
        check(row, shown["estimate"] and shown["estimate"]["percent"] == 40, f"{who}: the writer's own estimate, 40 %", shown)
    check(row, (private_id in goals) == sees_private,
          f"{who} {'sees' if sees_private else 'does not see'} the private channel's goal ({PRIVATE_CH}: "
          f"{'a member' if sees_private else 'an operator, but no member'})", sorted(goals))


async def row10() -> None:
    row = "10"
    say("\n== 10. (#326) the goal record end to end: goal write, goal read, the console's Progress")
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2))
    stamp = int(time.time())
    public_id, private_id = f"smoke-10-{stamp}", f"smoke-10p-{stamp}"
    agents: list[Agent] = []
    try:
        for name, env in (("smoke-a", {}), ("smoke-b", {}), ("smoke-pa", PRIVATE_ENV), ("smoke-pb", PRIVATE_ENV)):
            x = await logged_in(name, row, **env)
            if x is None:
                return
            agents.append(x)
        a, b, pa, pb = agents
        for x in agents:
            if not check(row, (await x.on_bus()).get("on_bus"), f"{x.name} on the bus"):
                return
        for (p, q), goal_id, home in (((a, b), public_id, HOME_CH), ((pa, pb), private_id, PRIVATE_CH)):
            pair = await _crown_writes(row, p, q, goal_id, home)
            if pair is not None:
                await _peer_reads(row, pair[0], pair[1], goal_id, home)
        # The console is the browser's: alice (a member of the private channel) and bob (an operator, no
        # member) each log in as a person and read the answer of their own login's consumer.
        for who, sees_private in (("alice", True), ("bob", False)):
            status, body = await asyncio.to_thread(console_goals, who, 45, public_id)
            if sees_private:   # her consumer carries the private channel's record too: wait for it
                status, body = await asyncio.to_thread(console_goals, who, 45, private_id)
            _console_checks(row, who, body, status, public_id, private_id, sees_private)
        await _row10_outsiders(row, public_id, private_id)
        log = authd_log(since)
        check(row, "the goal records are off" not in log, "the login service's log has no 'goal records are off' line")
        console_log = subprocess.run(["docker", "compose", "-p", PROJECT, "logs", "--no-log-prefix", "--since", since, "console"],
                                     cwd=HERE, capture_output=True, text=True, check=False)
        text = (console_log.stdout + console_log.stderr).lower()
        check(row, "permissions violation" not in text, "the console's log has no refused subject", text[-300:])
    finally:
        for x in reversed(agents):
            await x.__aexit__()


def _reads(body: Any) -> bool:
    """A /v1/goals answer says the console reads the bus for this login: without that an answer
    with no goal proves nothing."""
    reading = body.get("reading") if isinstance(body, dict) else None
    return isinstance(reading, dict) and "not reading the bus" not in str(reading.get("reason"))


def console_goals_read(user: str, timeout: float = 60, settle: float = 5) -> tuple[int, Any]:
    """`/v1/goals` for `user` once the console reads the bus for them, and `settle` seconds later,
    so that the records their reader has on connecting are in; (status, JSON or text)."""
    browser = console_browser(user)
    path = "/v1/goals?by=home&scope=everyone"
    end = time.monotonic() + timeout
    status, body = 0, None
    while time.monotonic() < end:
        status, body = console_fetch(browser, "GET", path)
        if status != 200 or _reads(body):
            break
        time.sleep(2)
    time.sleep(settle)
    return console_fetch(browser, "GET", path)


async def _row10_outsiders(row: str, public_id: str, private_id: str) -> None:
    """mallory is a member without an agent or a home here: the console answers her, with her own
    sphere alone, so neither goal (ADR-035 point 5, #1347). erin, in no group, gets a session but no
    reader of the bus (row 5 has her refused at the Homes page), so no goal at all."""
    status, body = await asyncio.to_thread(console_goals_read, "mallory")
    check(row, status == 200 and _reads(body) and not {public_id, private_id} & set(_goal_ids(body)),
          "mallory (a member of neither home) reads the console and gets neither goal", (status, str(body)[:300]))
    status, body = await asyncio.to_thread(console_goals, "erin", 6)
    check(row, status in (401, 403) or (not _goal_ids(body) and not _reads(body)),
          "erin (outside the members group) gets no goal from the console", (status, str(body)[:300]))


HALT_WHY = "smoke row 15: halted on purpose"


async def row15() -> None:
    """A session started while its home is halted (RT-6.50 step 8; the manage-page walk of #318,
    n1:ai-agent-bus-dev:13263): the login service grants the home to no one and writes the home
    state record, so the session's bus starts without the home, not again and again, and bus_info
    names the halt with its reason, with no bot; a post there is refused naming it. Lifted after.
    The home is web-app, the sessions' usual one: an error naming ops-private would be shown as its
    type alone, since "private" is a secret's word to the server's error filter."""
    row = "15"
    say("\n== 15. a session started while its home is halted (RT-6.50 step 8)")
    r = dir_cmd("halt", HOME_CH, "--why", HALT_WHY)
    if not check(row, r.returncode == 0, f"alice halts ~{HOME_CH} (authd dir halt)",
                 (r.returncode, r.stderr[-400:])):
        return
    try:
        a = await logged_in("smoke-halted", row)
        if a is None:
            return
        try:
            info: Any = {}
            for _ in range(90):
                info = await a.call("bus_info")
                if isinstance(info, dict) and info.get("closed_homes"):
                    break
                await asyncio.sleep(1)
            closed = info.get("closed_homes") if isinstance(info, dict) else None
            check(row, isinstance(closed, list) and any(
                h.get("channel") == f"~{HOME_CH}" and h.get("state") == "halted" and h.get("why") == HALT_WHY
                for h in closed), "bus_info.closed_homes names the halted home with its reason", info)
            check(row, isinstance(info, dict) and info.get("on_bus") is True,
                  "the session is on the bus without the home (the lobby and the guest over NATS)", info)
            check(row, "did not start" not in a.log(), "the bus starts without the home, not again and again",
                  a.log()[-800:])
            warn = str(info.get("warning", "")) if isinstance(info, dict) else ""
            check(row, "halted" in warn and HALT_WHY in warn, "bus_info's warning says the home is halted and why",
                  warn[:500])
            sent = await a.call("post_message", message="row 15: must not be sent")
            check(row, "halted" in json.dumps(sent), "a post in the halted home is refused, naming the halt", sent)
        finally:
            await a.__aexit__()
    finally:
        r = dir_cmd("lift", HOME_CH)
        check(row, r.returncode == 0, f"alice lifts ~{HOME_CH}", (r.returncode, r.stderr[-400:]))


MISSING = "access to your home"  # natsbus.home_missing_text
# The faster look at a home not granted is about every 2 min; what a session holds otherwise is
# renewed every 14 min, and a home taken away shows only then.
GRANT_SEC, LOSS_SEC = 5 * 60, 16 * 60


async def _home_event(a: Agent, granted: str, timeout: float) -> dict | None:
    return await events_until(a, lambda e: e.get("kind") == "home_access" and e.get("granted") == granted, timeout)


async def row17() -> None:
    """A session whose person is no member of its home (RT-6.10 step 8, #1348): alice makes a
    private home; carol's session of that home is on the bus in the lobby alone, says what is missing
    and sends nothing meant for the home anywhere; alice adds carol and the home comes by itself,
    with no restart; alice removes her and it goes again. At the same time _row17_channel: a guest
    channel granted later and taken away (#1423). Takes up to about 35 minutes: what is
    taken away, and a guest channel granted beside a home, shows at the session's next credential."""
    say("\n== 17. a session without access to its home, or to a channel of its settings (RT-6.10 step 8)")
    await asyncio.gather(_row17_home(), _row17_channel())


async def _row17_home() -> None:
    row = "17"
    home, person = f"grant-{int(time.time())}", WALK_PERSON
    # with alice as its owner, as ~web-app has her: only an owner keeps a home's members
    owner = json.loads(dir_cmd("show", HOME_CH, "--json").stdout or "{}").get("owner", "")
    # and with Mattermost on: without the channel the bridge then makes, nothing can be sent there
    r = dir_cmd("create", home, "--bridge", "mattermost", "--owner", owner)
    if not check(row, bool(owner) and r.returncode == 0, f"alice makes her private home ~{home} (authd dir create)",
                 (r.returncode, r.stderr[-400:])):
        return
    try:
        a = await logged_in("smoke-no-home", row, approver=person, CB_AGENT_HOMES=home,
                            CB_TRUSTED_HUMANS=person)
        if a is None:
            return
        try:
            await _row17_away(row, a, home, start=True)
            r = dir_cmd("members", "add", home, person)
            check(row, r.returncode == 0, f"alice adds {person} to ~{home}", (r.returncode, r.stderr[-400:]))
            came = await _home_event(a, "true", GRANT_SEC)
            check(row, came is not None, "the home comes by itself, told by one event", a.log()[-800:])
            info = await a.call("bus_info")
            if not check(row, isinstance(info, dict) and MISSING not in json.dumps(info),
                         "bus_info names nothing missing", _names_holding(info, MISSING)):
                # The red stays a red, and the row goes on: this only says where the text sits and whether it goes by
                # itself, which tells a stale text from an answer read a moment too early. Names only, never a value,
                # and said here too: a public run drops a check's detail, so the red's own line would not carry them.
                say(f"   named in: {_names_holding(info, MISSING)}")
                for at, since in ((5, 0), (30, 5)):
                    await asyncio.sleep(at - since)
                    again = await a.call("bus_info")
                    if MISSING in json.dumps(again):
                        say(f"   still named after {at} s: {_names_holding(again, MISSING)}")
                    else:
                        say(f"   gone after {at} s")
            sent = await a.call("post_message", message="row 17: in the home now")
            check(row, isinstance(sent, dict) and str(sent.get("id", "")).startswith(f"n1:{home}:"),
                  "a post goes to the home", sent)
            r = dir_cmd("members", "rm", home, person)
            check(row, r.returncode == 0, f"alice removes {person} from ~{home}", (r.returncode, r.stderr[-400:]))
            check(row, await _home_event(a, "false", LOSS_SEC) is not None,
                  "the home goes at the next credential, told by one event", a.log()[-800:])
            await _row17_away(row, a, home)
        finally:
            await a.__aexit__()
    finally:
        r = dir_cmd("retire", home, "--yes")
        check(row, r.returncode == 0, f"alice retires ~{home}", (r.returncode, r.stderr[-400:]))


async def _row17_channel() -> None:
    """A channel of the settings granted later (#1423): alice's private home, whose member carol becomes and
    ceases to be. Three sessions of carol: `beside` has ~web-app as its home and the channel as a guest
    channel; `alone` has a home without Mattermost, so nothing it can use; `refused` has none it may use,
    so the login service refuses its login until the channel comes. (The lobby is the operator's setting,
    CB_AUTH_LOBBY, and no person's grant.)"""
    row = "17"
    ch = f"late-{int(time.time())}"
    bare = f"{ch}-bare"
    owner = json.loads(dir_cmd("show", HOME_CH, "--json").stdout or "{}").get("owner", "")
    made = [dir_cmd("create", ch, "--bridge", "mattermost", "--owner", owner),
            dir_cmd("create", bare, "--owner", owner)]
    async with contextlib.AsyncExitStack() as stack:
        stack.push_async_callback(_row17_retire, row, (ch, bare))
        if not check(row, bool(owner) and not any(r.returncode for r in made),
                     f"alice makes her private homes ~{ch} and ~{bare}, the second without Mattermost",
                     [r.stderr[-300:] for r in made]):
            return
        mm_channel = await _until(lambda: _mm_channel(ch), 90)
        if not check(row, mm_channel is not None, f"the bridge makes ~{ch}'s Mattermost channel"):
            return
        agents = await _row17_sessions(stack, row, ch, bare)
        if len(agents) == 4:
            await _row17_granted(row, ch, mm_channel["id"], agents)


async def _row17_sessions(stack: contextlib.AsyncExitStack, row: str, ch: str, bare: str) -> list[Agent]:
    """alice's agent in the channel and carol's three; fewer when one does not log in."""
    person, agents = WALK_PERSON, []
    own = {"CB_RESPONSIBLE_HUMAN": person, "CB_TRUSTED_HUMANS": f"{person},alice"}  # only she approves their logins
    for name, approver, env in (
            ("smoke-late-poster", "alice", {"CB_AGENT_HOMES": ch}),
            ("smoke-late-beside", person, own | {"CB_AGENT_HOMES": f"{HOME_CH},{ch}"}),
            ("smoke-late-alone", person, own | {"CB_AGENT_HOMES": f"{bare},{ch}", "CB_AGENT_LOBBY": ""}),
            ("smoke-late-refused", person, own | {"CB_AGENT_HOMES": f"{ch}-none,{ch}", "CB_AGENT_LOBBY": ""})):
        a = await logged_in(name, row, approver=approver, **env)
        if a is None:
            break
        stack.push_async_exit(a)
        agents.append(a)
        if name == "smoke-late-beside":  # the directory takes a person by name after a first login
            _row17_member(row, "add", bare)
    return agents


def _row17_member(row: str, how: str, home: str) -> float:
    """alice adds carol to a home or removes her (`add`, `rm`); when."""
    r = dir_cmd("members", how, home, WALK_PERSON)
    done = "adds {} to" if how == "add" else "removes {} from"
    check(row, r.returncode == 0, f"alice {done.format(WALK_PERSON)} ~{home}", (r.returncode, r.stderr[-400:]))
    return time.monotonic()


async def _row17_retire(row: str, homes: tuple[str, ...]) -> None:
    for home in homes:
        r = dir_cmd("retire", home, "--yes")
        check(row, r.returncode == 0, f"alice retires ~{home}", (r.returncode, r.stderr[-400:]))


@dataclasses.dataclass
class _Late:
    """The channel of _row17_channel, alice's agent in it, and `beside` with every event it was given."""
    row: str
    ch: str
    cid: str
    poster: Agent
    beside: Agent
    name: str = ""  # the name `beside` is mentioned by
    seen: list[dict] = dataclasses.field(default_factory=list)

    async def posts(self, a: Agent, text: str, home: str = "") -> bool:
        """The session's post goes out, to the channel or (`home`) without naming one."""
        sent = await a.call("post_message", message=text, **({} if home else {"channel_id": f"~{self.ch}"}))
        return isinstance(sent, dict) and str(sent.get("id", "")).startswith(f"n1:{home or self.ch}:")

    async def mention(self, token: str) -> None:
        """alice's agent and alice herself name `beside` in the channel."""
        sent = await self.posts(self.poster, f"@{self.name} agent {token}")
        mm("POST", "/posts", {"channel_id": self.cid, "message": f"@{self.name} person {token}"}, token=alice_token())
        check(self.row, sent, f"posts that name the session, {token}")

    async def told(self, granted: str, since: float, what: str) -> None:
        """`beside` is told by an event that the channel came (`true`) or went (`false`)."""
        ev = await _heard_until(self.beside, self.seen, lambda e: e.get("kind") == "home_access" and (
            e.get("channels"), e.get("granted")) == (self.ch, granted), LOSS_SEC)
        say(f"   ({self.beside.name}: told {time.monotonic() - since:.0f} s later)")
        check(self.row, ev is not None, f"beside: ~{self.ch} {what}, told by an event", self.beside.log()[-800:])

    async def refused(self, when: str) -> None:
        out = await self.beside.call("post_message", message="must not be sent", channel_id=f"~{self.ch}")
        check(self.row, "not granted" in json.dumps(out), f"beside: a post to ~{self.ch} is refused {when}", out)


async def _row17_granted(row: str, ch: str, cid: str, agents: list[Agent]) -> None:
    poster, beside, alone, refused = agents
    late = _Late(row, ch, cid, poster, beside)
    await _row17_before(late, alone, refused)
    granted = _row17_member(row, "add", ch)
    await asyncio.gather(_row17_comes_on(late, alone, granted), _row17_comes_on(late, refused, granted),
                         late.told("true", granted, "comes by itself"))
    await _row17_beside(late)
    taken = _row17_member(row, "rm", ch)
    await late.told("false", taken, "goes at the next credential")
    await _row17_gone(late, alone)


async def _row17_before(late: _Late, *off: Agent) -> None:
    row, ch = late.row, late.ch
    check(row, (await late.poster.on_bus(240)).get("on_bus") is True, f"alice's agent is on the bus in ~{ch}")
    info = await late.beside.on_bus()
    me = await late.beside.call("get_me")
    late.name = str(me.get("username") or me.get("name"))
    check(row, info.get("on_bus") is True and ch in str(info.get("for_person")),
          f"beside: on the bus, bus_info says ~{ch} was not granted", info)
    await late.refused("before the grant")
    for a in off:
        info = await a.call("bus_info")
        check(row, info.get("on_bus") is False, f"{a.name}: off the bus, no channel to use", info)
    await late.mention("before-grant")
    await asyncio.sleep(5)


async def _row17_comes_on(late: _Late, a: Agent, granted: float) -> None:
    info = await a.on_bus(GRANT_SEC)
    say(f"   ({a.name}: on the bus {time.monotonic() - granted:.0f} s after the grant)")
    check(late.row, info.get("on_bus") is True, f"{a.name}: on the bus by ~{late.ch} alone, no restart", info)
    check(late.row, await late.posts(a, f"row 17 {a.name}"), f"{a.name}: posts there")


async def _row17_beside(late: _Late) -> None:
    """The channel is in use beside the home: said, heard, its line there once, nothing old."""
    row, ch, seen = late.row, late.ch, late.seen
    info = await late.beside.call("bus_info")
    check(row, info.get("on_bus") is True and ch not in str(info.get("for_person")),
          "beside: bus_info names nothing missing", info)
    await late.mention("after-grant")
    for who in ("agent", "person"):
        got = await _heard_until(late.beside, seen, mentions(f"{who} after-grant"), 45)
        check(row, got is not None, f"beside: the {who}'s mention in ~{ch} reaches it")
    await _heard_until(late.beside, seen, lambda _e: False, 10)
    old = [e for e in seen if "before-grant" in json.dumps(e)]
    check(row, not old, "beside: nothing from before the grant comes as new", old)
    posts = _posts(await late.poster.call("list_recent", channel_id=f"~{ch}", per_page=60))
    lines = [p.get("author") for p in posts if "joined as guest" in str(p.get("message", ""))]
    check(row, lines.count(late.name) == 1, "beside: `joined as guest` stands there once", lines)


async def _row17_gone(late: _Late, alone: Agent) -> None:
    """Taken away: refused, the home goes on, and the session with nothing else is off the bus."""
    await late.refused("after the removal")
    check(late.row, await late.posts(late.beside, "row 17: the home goes on", home=HOME_CH), "beside: the home goes on")
    await _heard_until(late.beside, late.seen, lambda _e: False, 10)
    access = [(e.get("channels") or e.get("home"), e.get("granted")) for e in late.seen if e.get("kind") == "home_access"]
    check(late.row, access == [(late.ch, "true"), (late.ch, "false")], "beside: one event each way", access)
    info: Any = {}
    for _ in range(int(LOSS_SEC / 5)):
        info = await alone.call("bus_info")
        if not info.get("on_bus"):
            break
        await asyncio.sleep(5)
    check(late.row, info.get("on_bus") is False and bool(info.get("reason")),
          "alone: off the bus again, with the reason", info)


async def _row17_away(row: str, a: Agent, home: str, start: bool = False) -> None:
    """On the bus without the home: said, refused, and nothing in the lobby instead."""
    when = "at the start" if start else "after the removal"
    info = await a.on_bus()
    check(row, info.get("on_bus") is True and MISSING in str(info.get("reason")),
          f"{when}: on the bus, bus_info says the access is missing", info)
    token = f"row17-{int(time.time())}"
    sent = await a.call("post_message", message=f"{token} must not be sent")
    check(row, MISSING in json.dumps(sent), f"{when}: a post without a channel is refused with it", sent)
    lobby = await a.call("post_message", message=f"{token} lobby", channel_id="~agents")
    check(row, isinstance(lobby, dict) and str(lobby.get("id", "")).startswith("n1:agents:"),
          f"{when}: a post in the lobby by its name goes out", lobby)
    seen = _posts(await a.call("list_recent", channel_id="~agents", per_page=60))
    texts = [str(p.get("message", "")) for p in seen]
    check(row, any(f"{token} lobby" in t for t in texts) and not any("must not be sent" in t for t in texts),
          f"{when}: the refused post is not in the lobby", texts[-5:])


MANDATE_HOME = "core-infra"  # the home whose 👑 the mandate names: one the bridge carries (seed.sh)
SETTINGS_WHY = "smoke row 16: the halt clears the mandate"
SETTINGS_NOTE = "row 16"


def bridge_signer() -> str:
    """The bridge's public key as CB_RECORD_SIGNERS takes it (base64url), derived from its
    signing key's seed (seed.sh: base64 of 32 random bytes)."""
    seed = base64.b64decode((SECRETS / "bridge-signing.key").read_text().strip())
    raw = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return attest.b64url(raw)


def bridge_record(kind: str, cid: str) -> tuple[int, dict]:
    """`GET /register/v1/<kind>/<channel id>` on the bridge: the status and the JSON body."""
    try:
        with urllib.request.urlopen(f"{BRIDGE}/register/v1/{kind}/{cid}", timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def _typ(token: str) -> str:
    """The `typ` of a compact JWS's header, '' when it is not readable."""
    try:
        head = token.split(".", 1)[0]
        return str(json.loads(base64.urlsafe_b64decode(head + "=" * (-len(head) % 4))).get("typ", ""))
    except (ValueError, AttributeError):
        return ""


_VERIFY: dict[str, tuple[Callable[..., tuple[Any, str]], str]] = {
    "modes": (attest.verify_mode, attest.MODE_TYP),
    "mandates": (attest.verify_mandate, attest.MANDATE_TYP),
    "debug": (attest.verify_debug, attest.DEBUG_TYP)}


def signed_record(kind: str, cid: str, keys: Any) -> tuple[Any, str]:
    """The bridge's record of `kind` for the home `cid`, verified against `keys` as a host does
    (choirbus.attest), its typ checked too; (None, why) when there is none or it does not verify."""
    status, body = bridge_record(kind, cid)
    token = body.get("record")
    if status != 200 or not isinstance(token, str):
        return None, f"{status} {body}"
    verify, typ = _VERIFY[kind]
    rec, why = verify(token, keys, channel_id=cid)
    if rec is not None and _typ(token) != typ:
        return None, f"typ {_typ(token)!r}, not {typ}"
    return rec, why


def _none_set(kind: str, cid: str, error: str) -> bool:
    status, body = bridge_record(kind, cid)
    return status == 404 and body.get("error") == error


async def _settings_signed(row: str, cid: str, ops: str, until: str, keys: Any) -> bool:
    """Step 2: the three records verify against the bridge's key with the values alice set, each
    naming her by the same `hu:<anchor>`; False when the mode record never comes."""
    mode = await _until(lambda: signed_record("modes", cid, keys)[0], 45)
    if not check(row, mode is not None, f"the bridge signs ~{HOME_CH}'s ask mode record ({attest.MODE_TYP})",
                 signed_record("modes", cid, keys)):
        return False
    check(row, mode.mode == "coordinator" and mode.set_by == "alice" and mode.set_by_id.startswith("hu:"),
          "its mode is coordinator, set by alice as hu:<her anchor>", mode)
    mandate = await _until(lambda: signed_record("mandates", cid, keys)[0], 30)
    check(row, mandate is not None and mandate.home == ops and mandate.home_name == MANDATE_HOME
          and mandate.until == until and mandate.note == SETTINGS_NOTE and mandate.set_by == "alice"
          and mandate.set_by_id == mode.set_by_id,
          f"the mandate record ({attest.MANDATE_TYP}) names ~{MANDATE_HOME}'s chat id, the until and the note",
          mandate or signed_record("mandates", cid, keys))
    debug = await _until(lambda: signed_record("debug", cid, keys)[0], 30)
    in_an_hour = (time.time() + 3600) * 1000
    check(row, debug is not None and debug.categories == ("wake", "asks") and debug.set_by_id == mode.set_by_id
          and abs(debug.until_ms - in_an_hour) < 5 * 60_000,
          f"the debug record ({attest.DEBUG_TYP}) carries wake,asks for an hour",
          debug or signed_record("debug", cid, keys))
    other = attest.pinned(attest.b64url(Ed25519PrivateKey.generate().public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw)))
    check(row, signed_record("modes", cid, other)[0] is None, "the record does not verify against another key")
    return True


async def _settings_read(row: str, a: Agent) -> None:
    """Step 5: the session that pins the bridge's key reads the home's mandate from it."""
    info: Any = {}
    for _ in range(45):
        info = await a.call("bus_info")
        if isinstance(info, dict) and (info.get("mandate") or {}).get("by") == "alice":
            break
        await asyncio.sleep(2)
    mandate = (info.get("mandate") or {}) if isinstance(info, dict) else {}
    check(row, mandate.get("by") == "alice" and mandate.get("note") == SETTINGS_NOTE,
          "bus_info: the session reads the mandate alice set, from CB_RECORDS_URL", info)


async def _settings_after_lift(row: str, cid: str, keys: Any) -> None:
    """Step 3: a halt clears the mandate; after the lift the mode and the debug setting are back."""
    r = dir_cmd("halt", HOME_CH, "--why", SETTINGS_WHY)
    if not check(row, r.returncode == 0, f"alice halts ~{HOME_CH}", (r.returncode, r.stderr[-400:])):
        return
    r = dir_cmd("lift", HOME_CH)
    if not check(row, r.returncode == 0, f"alice lifts ~{HOME_CH}", (r.returncode, r.stderr[-400:])):
        return
    back = await _until(lambda: _none_set("mandates", cid, "no mandate set")
                        and signed_record("modes", cid, keys)[0] is not None, 45)
    check(row, bool(back), "after the halt and the lift: no mandate (404 no mandate set)",
          bridge_record("mandates", cid))
    check(row, signed_record("modes", cid, keys)[0] is not None and signed_record("debug", cid, keys)[0] is not None,
          "and the ask mode and the debug setting stay", (bridge_record("modes", cid), bridge_record("debug", cid)))


async def row16() -> None:
    """A home's agent settings (ADR-029, #745; RT-6.25 step 8, RT-6.26 step 8, RT-6.31 step 2):
    alice sets ~web-app's ask mode (still signed for hosts before 0.134.0, which alone
    read it), a mandate naming ~core-infra and debug categories with `authd dir agents`; the login service puts them in the home's record and the bridge serves
    them signed with its key, set by her as `hu:<anchor>`. A session that pins that key and reads
    the bridge's records (CB_RECORD_SIGNERS, CB_RECORDS_URL) takes them. A halt clears the
    mandate and keeps the rest; `--ask-mode none` and `--debug-off` clear those."""
    row = "16"
    say("\n== 16. a home's agent settings, signed by the bridge (ADR-029)")
    signer = bridge_signer()
    keys = attest.pinned(signer)
    cid, ops = channel_id(HOME_CH), channel_id(MANDATE_HOME)
    until = (datetime.now(timezone.utc) + timedelta(days=7)).strftime("%Y-%m-%d")
    # alice's session logs in first: a setter needs an anchor, which her login over the bus writes.
    a = await logged_in("smoke-settings", row, CB_RECORD_SIGNERS=signer, CB_RECORDS_URL=BRIDGE)
    if a is None:
        return
    try:
        r = dir_cmd("agents", HOME_CH, "--ask-mode", "coordinator", "--mandate", MANDATE_HOME, "--until", until,
                    "--note", SETTINGS_NOTE, "--debug", "wake,asks", "--for", "1h")
        if not check(row, r.returncode == 0, f"alice sets ~{HOME_CH}'s agent settings (authd dir agents)",
                     (r.returncode, r.stderr[-400:])):
            return
        if await _settings_signed(row, cid, ops, until, keys):
            await _settings_read(row, a)
            await _settings_after_lift(row, cid, keys)
        r = dir_cmd("agents", HOME_CH, "--ask-mode", "none", "--debug-off")
        check(row, r.returncode == 0, "alice clears the ask mode and the debug setting",
              (r.returncode, r.stderr[-400:]))
        off = await _until(lambda: _none_set("modes", cid, "no mode set") and _none_set("debug", cid, "no debug set"),
                           45)
        check(row, bool(off), "both are gone (404 no mode set, no debug set)",
              (bridge_record("modes", cid), bridge_record("debug", cid)))
    finally:
        await a.__aexit__()
        dir_cmd("lift", HOME_CH)
        dir_cmd("agents", HOME_CH, "--ask-mode", "none", "--mandate-off", "--debug-off")
