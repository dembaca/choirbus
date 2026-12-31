"""A scripted agent: a real `choirbus` MCP server driven over MCP stdio without a model (#1810).

The building block "process 1 -> end -> process 2" of the automated lab run. `ScriptedAgent`
holds what makes a session the *same* session across processes, as `claude --resume` gives it:
its identity (the NATS name follows from the nkey and the owner) and its state directory
(`XDG_STATE_HOME`: the read marks, `@first.<channel>`, the people file, the asks). Each
`start` runs a new MCP server process on that identity and directory; `end` closes its stdin
(the protocol's way out, so the server says `bye`), `kill` SIGKILLs its process group (no
`bye`, no exit handler); a `start` after either is the resumed session.

The agent does not know how NATS and the login are provided: it gets a `spawn` callable that
makes the (unstarted) `BusProcess` for a state directory. `LocalLab` is one provider: a
nats-server on 127.0.0.1 started through `natsproc.popen`, the login service's part as a
stand-in on the admin connection (`LabLogin`: consumers from the hello's `since`, the people
consumer from `@hu.<channel>`, the trust consumer anew at each login, the channel record with
the backlog's `cut`, the attestation at each login with each agent's own owner), the bridge's
part (`BridgeStandIn`: its records, the people's posts and reactions on
`<bus>.hu`, a person's DM on `<bus>.hu.dm`, and the history read with its Mattermost copies of
the home's NATS posts under each agent's bridge bot), and the console's (`ConsoleStandIn`: a
person's unsigned "Accept foreign requests from" and "Accept tasks from" on the trust carrier,
RT-6.64 and RT-6.54). A
`dev/compose` provider would hand the agent a `spawn` for its own login and NATS instead.

What the stand-ins are copied from, and what they leave out, is in testrig/README.md
(*Scripted agents*). Nothing under `mcp/src` imports this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any

from .bus import BusProcess, McpError
from .natsserver import PEOPLE_SEEN
from .natsrig import (
    CHANNEL,
    HOME,
    HOUR_NS,
    OWNER,
    SINCE_DM,
    SINCE_PRESENCE,
    START_SEC,
    TRUST_STREAM,
    Admin,
    Identity,
    NatsServer,
    consumer_specs,
    get_me_named,
    identity,
    nats_session,
)
from .proxy import ByteProxy, ReconcileFailure

#: the key of a people consumer's start in the hello's `since` (natsbus.HU_SINCE)
SINCE_HU = "@hu."
#: the bridge's bot prefix (`presence.bridge.<home>.v1` `bot_prefix`, RT-6.36 step 4)
BOT_PREFIX = "agent-"
#: the props prefix of a copy's `nats_id` (CB_PROPS_PREFIX's default, a2a.DEFAULT_PREFIX)
PROPS_PREFIX = "x_"
#: the plan B pieces the stand-in bridge's signal names: 6 asks, 7 replies and reactions to people's posts
#: (nats_port ASK_PIECE, REPLY_PIECE), the two the bridge always names (inbound.go `pieces`). Not 15, the
#: agent's reply to a person's DM (persondm.PIECE): the stand-in answers no such request. The bridge names no 5
BRIDGE_PIECES = (6, 7)
#: how long the stand-in login service's attestation holds: the login service's `Lifetime`
#: (callout/service.go, 15 min); a row may shorten it (`LocalLab(attest_sec=...)`)
ATTEST_SEC = 900
#: how often the stand-in bridge writes its records again (a bot record counts 180 s)
RECORDS_SEC = 60.0
#: the channel of the message that takes BUS's sequence 1 (`LocalLab._up`): no session has it
SEED_CHANNEL = "lab-seed"
#: the items of a `wait_for_events` result that are no event (server.py `_waited_result`): the
#: backfill still runs (`catching_up`), a hint (`hint`: the attestation is missing, an ask waits on
#: a human), more were queued than it handed over (`more_pending`)
CONTROL_KINDS = frozenset({"catching_up", "hint", "more_pending"})
#: JetStream's error codes for a consumer that is not there, or there with another config
NO_CONSUMER, CONSUMER_EXISTS = 10014, 10148


# --- the scripted agent -------------------------------------------------------------------


@dataclass
class Arrival:
    """One event a `wait_for_events` handed over, the process (1, 2, ...) that got it, and when
    (`time.monotonic()`, as the call returned)."""

    process: int
    item: dict[str, Any]
    at: float = field(default_factory=time.monotonic)

    @property
    def post(self) -> dict[str, Any]:
        post = self.item.get("post")
        return post if isinstance(post, dict) else {}

    @property
    def post_id(self) -> str:
        return str(self.post.get("id") or "")

    @property
    def text(self) -> str:
        return str(self.post.get("message") or "")

    def flag(self, name: str) -> bool:
        return self.item.get(name) is True


class ScriptedAgent:
    """One session, its processes one after the other. Every pid it started is kept
    (`pids`), so a test can show that none outlives its run. `seen_file`, when given, is the
    file its processes note each person's event in once their NATS port handled it
    (`natsserver.observe_people`, the spawn's TESTRIG_PEOPLE_SEEN); each start begins it anew."""

    def __init__(self, label: str, spawn: Callable[[str], BusProcess], state_dir: str,
                 seen_file: str = "") -> None:
        self.label = label
        self.state_dir = state_dir
        self.seen_file = seen_file
        self._spawn = spawn
        self.proc: BusProcess | None = None
        #: how many processes this session has had; the current one's number while it runs
        self.processes = 0
        self.pids: list[int] = []
        self.arrivals: list[Arrival] = []
        #: the results' items that are no event (CONTROL_KINDS), in the order they came
        self.controls: list[Arrival] = []
        self.name = ""

    async def start(self) -> None:
        """A new process of this session: the same identity and state directory. Returns once
        the session has its NATS name (its bus is up)."""
        if self.proc is not None:
            raise RuntimeError(f"{self.label}: process {self.processes} still runs")
        if self.seen_file:
            with contextlib.suppress(FileNotFoundError):
                os.remove(self.seen_file)  # what an earlier process handled is not this one's
        proc = self._spawn(self.state_dir)
        await proc.start()
        self.proc = proc
        self.processes += 1
        if proc.pid is not None:
            self.pids.append(proc.pid)
        me = await get_me_named(proc)
        self.name = str(me.get("id") or "") if isinstance(me, dict) else ""
        await self._on_bus()

    async def _on_bus(self, timeout: float = START_SEC) -> None:
        """Until `bus_info` says the session is on the bus: its bus started and the credential's
        channel record came (`NatsPort.started`). The name comes before that (it follows from the
        key), and the first `wait_for_events` reads what came after the marks once (the inbox's
        backfill): before the start the process knows no newer post, and that read sends no
        history request (RT-6.36 step 4)."""
        deadline = time.monotonic() + timeout
        while not await self._is_on_bus(deadline, timeout):
            await asyncio.sleep(0.2)

    async def _is_on_bus(self, deadline: float, timeout: float) -> bool:
        """One `bus_info`: whether the session is on the bus; past `deadline` it fails with why not."""
        info = await self.call("bus_info")
        if isinstance(info, dict) and info.get("on_bus") is True:
            return True
        if time.monotonic() >= deadline:
            why = info.get("reason") if isinstance(info, dict) else info
            raise RuntimeError(f"{self.label}: not on the bus {timeout:.0f} s after its start: {why}")
        return False

    resume = start  # a start after an end or a kill is the resumed session

    async def person_handled(self, mm: str, timeout: float = 30.0) -> None:
        """Until the running process's NATS port has handled the person's event `mm` (its Mattermost
        id: the person's post, or the post reacted to), at most `timeout` s. A row calls it before the
        process's first `wait_for_events` where that read's history request rests on a person's post:
        `on_bus` proves the login, not that the post is in the process (RT-6.36 step 4)."""
        if not self.seen_file:
            raise RuntimeError(f"{self.label}: its processes note no person's event (no seen_file)")
        deadline = time.monotonic() + timeout
        while mm not in self._handled():
            if time.monotonic() >= deadline:
                raise AssertionError(f"{self.label}: process {self.processes} did not handle the person's "
                                     f"event {mm} within {timeout:.0f} s; it handled {sorted(self._handled())}")
            await asyncio.sleep(0.1)

    def _handled(self) -> set[str]:
        """The Mattermost ids the running process noted as handled: whole lines only."""
        try:
            with open(self.seen_file, encoding="utf-8") as f:
                return set(f.read().split("\n")[:-1])
        except FileNotFoundError:
            return set()

    async def end(self) -> None:
        """The graceful end: stdin closed, the server says `bye` and exits."""
        proc, self.proc = self.proc, None
        if proc is not None:
            await proc.stop()

    async def kill(self) -> None:
        """The hard end: SIGKILL of the process group, no `bye`."""
        proc, self.proc = self.proc, None
        if proc is not None and proc.pid is not None:
            await proc.hard_stop()
        elif proc is not None:
            await proc.stop()

    async def call(self, tool: str, **args: Any) -> Any:
        if self.proc is None:
            raise RuntimeError(f"{self.label}: no process runs")
        return await self.proc.call(tool, **args)

    async def drain(self, *, quiet_sec: float = 4.0, most_sec: float = 60.0,
                    until: Callable[[list[Arrival]], bool] | None = None,
                    after: tuple[str, Callable[[], float | None]] | None = None) -> list[Arrival]:
        """`wait_for_events` until nothing came for `quiet_sec` (and `until`, when given, holds for
        what came), at most `most_sec`. Returns the events this drain got; `arrivals` keeps all,
        `controls` the items that are no event (CONTROL_KINDS), which count as something that came.

        `after`, when given, is an event outside the session the drain waits for, (what it is,
        when it came): `when()` is its `time.monotonic()`, None before. The quiet counts from it
        too, and a drain in which it does not come fails, saying what did not come."""
        got: list[Arrival] = []
        deadline = time.monotonic() + most_sec
        last = time.monotonic()
        while time.monotonic() < deadline:
            if self._took(await self.call("wait_for_events", timeout_sec=1.0, max_events=50), got):
                last = time.monotonic()
                continue
            if _quiet(last, after, quiet_sec) and (until is None or until(got)):
                break
        self.arrivals.extend(got)
        if after is not None and after[1]() is None:
            raise AssertionError(f"{self.label}: {after[0]} did not come within {most_sec:.0f} s; "
                                 f"the events meanwhile: {[x.item for x in got]}")
        return got

    def _took(self, events: Any, got: list[Arrival]) -> bool:
        """One result's items: the events into `got`, the others into `controls`. Whether any came."""
        items = [e for e in events if isinstance(e, dict)] if isinstance(events, list) else []
        for item in items:
            (self.controls if item.get("kind") in CONTROL_KINDS else got).append(Arrival(self.processes, item))
        return bool(items)

    def errors(self) -> list[str]:
        return self.proc.errors if self.proc is not None else []


def _quiet(last: float, after: tuple[str, Callable[[], float | None]] | None, quiet_sec: float) -> bool:
    """Whether `quiet_sec` passed since the last item and, with `after`, since its event came (False before)."""
    since = last if after is None else _later(last, after[1]())
    return since is not None and time.monotonic() - since >= quiet_sec


def _later(last: float, came: float | None) -> float | None:
    """The later of the last item's time and an awaited event's; None while the event has not come."""
    return None if came is None else max(last, came)


def alive(pid: int) -> bool:
    """Whether `pid` still names a process (signal 0 checks without sending one)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# --- the login service's part -------------------------------------------------------------


def people_consumer(agent: str, ch: str, start: int = 0) -> dict[str, Any]:
    """`<agent>_hu_<ch>` as consumers/manager.go makes it (a copy of mcp/tests/test_lost_posts.py
    `_people`, without the pause): a person's posts, the console's answers and remarks, from the
    hello's `@hu.<ch>` + 1 when it names one."""
    cfg: dict[str, Any] = {"durable_name": f"{agent}_hu_{ch}", "deliver_subject": f"deliver.{agent}.hu.{ch}",
                           "ack_policy": "none", "deliver_policy": "new", "inactive_threshold": HOUR_NS,
                           "filter_subjects": [f"bus.hu.{ch}.*", f"bus.ans.{ch}.*", f"bus.note.{ch}.*"],
                           "metadata": {"agent": agent}}
    if start:
        cfg["deliver_policy"], cfg["opt_start_seq"] = "by_start_sequence", start + 1
    return cfg


def trust_consumer(agent: str, home: str) -> dict[str, Any]:
    """`<agent>_trust` as consumers/manager.go makes it: the home's trust objects (`trust.<home>.*`), all of
    them from the stream's start (DeliverAll), made anew at every login."""
    return {"durable_name": f"{agent}_trust", "deliver_subject": f"deliver.{agent}.trust", "ack_policy": "none",
            "deliver_policy": "all", "inactive_threshold": HOUR_NS, "filter_subject": f"trust.{home}.*",
            "metadata": {"agent": agent}}


class LabLogin(Admin):
    """`Admin` with the parts of the login service a resumed session reads: the people consumer
    made anew from the hello's `@hu.<channel>` (RT-6.35 step 3), the channel record with `cut`
    for the hello's `cuts` (RT-6.65 step 2: nothing moved, so `[]`), the TRUST stream and the
    consumer `<agent>_trust` made anew at every login from the stream's start (manager.go,
    `trust.<home>.*`), and the session's attestation written at each login with `attest_sec`
    validity (callout/attest.go; the login service writes it with the credential's `Lifetime`):
    the agent's owner, trusting that owner alone, the home's owner `home_owner`, the home not
    public, and `owner_key_list` where `key_lists` names a word for the owner (RT-6.41 step 3).

    `attest_delay_sec` above 0 writes a login's attestation that much after the login instead of
    before its answer: a row's way to have a session's events arrive before its new attestation. The
    login service produces no such delay: it refuses a login whose attestation it cannot write
    (callout/attest.go, `NATSAttester.Publish`). Nor does this stand-in read the hello's `lost`: the
    login service creates the consumers of a login after the connection broke off paused (consumers/pause.go,
    10 s, the people's and the DMs' 15 s), this one never.
    `attested` notes each attestation written: (agent, `time.monotonic()`, its `exp`)."""

    def __init__(self, server: NatsServer, agents: list[Identity], attest_sec: int = ATTEST_SEC, *,
                 home_owner: str = OWNER, key_lists: dict[str, str] | None = None) -> None:
        super().__init__(server, agents)
        self.attest_sec = attest_sec
        self.owner_of = {a.name: a.owner for a in agents}
        self.home_owner = home_owner
        self.key_lists = dict(key_lists or {})
        self.attest_delay_sec = 0.0
        self.attested: list[tuple[str, float, int]] = []
        self.hellos: list[dict[str, Any]] = []
        self._later: set[asyncio.Task[None]] = set()

    async def close(self) -> None:
        for task in list(self._later):
            await _cancel(task)
        await super().close()

    async def _recreate(self, stream: str, name: str, cfg: dict[str, Any], fresh: bool) -> None:
        if fresh:
            r = await self.nc.request(f"$JS.API.CONSUMER.DELETE.{stream}.{name}", b"", timeout=5)
            code = json.loads(r.data).get("error", {}).get("err_code")
            if code not in (None, NO_CONSUMER):
                raise RuntimeError(f"consumer {name} not deleted: {code}")
        r = await self.nc.request(f"$JS.API.CONSUMER.CREATE.{stream}.{name}",
                                  json.dumps({"stream_name": stream, "config": cfg}).encode(), timeout=5)
        code = json.loads(r.data).get("error", {}).get("err_code")
        if code not in (None, CONSUMER_EXISTS):  # one kept with another start goes on from there
            raise RuntimeError(f"consumer {name} not made: {code}")

    async def streams(self) -> None:
        await super().streams()
        await self.api("$JS.API.STREAM.CREATE.TRUST", TRUST_STREAM)

    async def consumers(self, agent: str, channels: list[str] | None = None,
                        since: dict[str, int] | None = None) -> None:
        since = since or {}
        home = (channels or [HOME])[0]
        await self._recreate("TRUST", f"{agent}_trust", trust_consumer(agent, home), True)
        for stream, name, cfg in consumer_specs(agent, channels or [HOME], since):
            await self._recreate(stream, name, *_wanted(agent, stream, name, cfg, since))

    async def unbound(self, agent: str, names: Collection[str], timeout: float = 30.0) -> None:
        """Waits, at most `timeout` s, until no push subscriber holds the agent's consumers `names`
        (`hu_<home>`, `ch_<home>`, `dm`): the server let go of an ended process's interest. A push
        made while it still holds it goes to the dead connection (#213)."""
        await self.settled([f"{agent}_{n}" for n in names], lambda info: not info.get("push_bound"),
                           "free of the ended process's subscription", timeout)

    async def settled(self, names: list[str], ok: Callable[[dict[str, Any]], bool], what: str,
                      timeout: float) -> None:
        """Until each BUS consumer of `names` holds `ok` by its info; failing after `timeout` s."""
        deadline = time.monotonic() + timeout
        while True:
            infos = {n: await self.api(f"$JS.API.CONSUMER.INFO.BUS.{n}") for n in names}
            if all(ok(i) for i in infos.values()):
                return
            if time.monotonic() >= deadline:
                raise AssertionError(f"consumers not {what} within {timeout:.0f} s: "
                                     + ", ".join(n for n, i in infos.items() if not ok(i)))
            await asyncio.sleep(0.1)

    def _hello(self, connect: bytes) -> tuple[str, dict[str, Any]] | None:
        """The agent of a CONNECT (by its nkey) and its hello (the `auth_token`); None for neither."""
        try:
            fields = json.loads(connect)
            hello = json.loads(fields.get("auth_token") or "{}")
        except (ValueError, TypeError):
            return None
        agent = self.names.get(str(fields.get("nkey") or ""))
        if agent is None or not isinstance(hello, dict):
            return None
        return agent, hello

    async def on_connect(self, connect: bytes) -> str | None:
        got = self._hello(connect)
        if got is None:
            return None
        agent, hello = got
        self.hellos.append({k: v for k, v in hello.items() if k != "token"} | {"agent": agent})
        since, home = _since_of(hello), str(hello.get("home") or HOME)
        self.logins += 1
        try:
            await self.consumers(agent, [home], since)
            await self.records(agent, home, str(hello.get("cuts") or ""), attest_after=self.attest_delay_sec)
        except Exception as exc:  # noqa: BLE001 — the proxy aborts this connection
            raise ReconcileFailure(agent, f"{type(exc).__name__}: {exc}") from exc
        return agent

    async def records(self, agent: str, home: str, cuts: str, *, attest_after: float = 0.0) -> None:
        """What the callout publishes before it answers a login: the channel record (with the
        backlog's `cut` when the hello asked) and the attestation, `attest_after` s later when
        that is above 0 (without waiting for it)."""
        record: dict[str, Any] = {"v": 1, "agent": agent, "channels": {home: CHANNEL}, "iat": 1, "exp": 2**40}
        if cuts:
            record["cut"] = {"for": cuts, "channels": []}
        await self.nc.publish(f"presence.directory.{agent}.v1", json.dumps(record).encode())
        if attest_after > 0:
            self.attest_later(agent, home, attest_after)
        else:
            await self._attest(agent, home)
        await self.nc.flush(timeout=5)

    def attest_later(self, agent: str, home: str, after: float) -> None:
        """A new attestation of the agent `after` s from now, without a login (and without waiting
        for it): a row's way to let the session's attestation run out with the connection up."""
        task = asyncio.create_task(self._attest_later(agent, home, after))
        self._later.add(task)
        task.add_done_callback(self._later.discard)

    async def _attest(self, agent: str, home: str) -> None:
        now = int(time.time())
        owner = self.owner_of.get(agent, OWNER)
        attest: dict[str, Any] = {
            "v": 1, "agent": agent, "home": home, "home_owner": self.home_owner, "home_public": False,
            "owner": {"anchor": owner, "name": owner}, "trusted": [{"anchor": owner, "name": owner}],
            "cut": False, "iat": now, "exp": now + self.attest_sec}
        if owner in self.key_lists:
            attest["owner_key_list"] = self.key_lists[owner]
        await self.nc.publish(f"presence.attest.{agent}.v1", json.dumps(attest).encode())
        self.attested.append((agent, time.monotonic(), attest["exp"]))

    async def _attest_later(self, agent: str, home: str, after: float) -> None:
        await asyncio.sleep(after)
        with contextlib.suppress(Exception):  # the lab may be ending
            await self._attest(agent, home)
            await self.nc.flush(timeout=5)


def _wanted(agent: str, stream: str, name: str, cfg: dict[str, Any],
            since: dict[str, int]) -> tuple[dict[str, Any], bool]:
    """A login's consumer `name` as the stand-in makes it, and whether it is made anew: a people consumer
    from the hello's `@hu.<channel>` (anew when it names one), any other as `consumer_specs` has it, anew
    where the hello names its position (`_fresh`)."""
    if "_hu_" in name:
        ch = name.split("_hu_", 1)[1]
        start = since.get(SINCE_HU + ch, 0)
        return people_consumer(agent, ch, start), bool(start)
    return cfg, _fresh(agent, stream, name, since)


def _fresh(agent: str, stream: str, name: str, since: dict[str, int]) -> bool:
    """Whether the hello names the position of the consumer `name`: its channel's, the DMs' or the presences'."""
    return (stream == "BUS" and "_ch_" in name and bool(since.get(name.split("_ch_", 1)[1]))) \
        or (name == f"{agent}_dm" and bool(since.get(SINCE_DM))) \
        or (stream == "PRESENCE" and bool(since.get(SINCE_PRESENCE)))


def _since_of(hello: dict[str, Any]) -> dict[str, int]:
    """The hello's `since`: each key's position, integers only."""
    return {str(k): int(v) for k, v in (hello.get("since") or {}).items() if isinstance(v, int)}


# --- the bridge's part --------------------------------------------------------------------


def mm_id(letter: str, n: int) -> str:
    """A well-formed Mattermost id (26 of [a-z0-9]) that names `n` under `letter`."""
    return f"{letter}{n:025d}"


@dataclass
class PersonPost:
    """A person's post as the bridge carried it, for the history read too."""

    mm: str
    seq: int
    text: str
    at_ms: int
    root_mm: str = ""


@dataclass
class BridgeStandIn:
    """The central bridge's side, on the admin connection: its records, what it carries from
    people onto NATS, and its history read with the Mattermost copies of the home's NATS posts
    (RT-6.36 step 4: each under the agent's own bridge bot `<prefix><NATS name>`, with
    `<prefix>nats_id`), so that a restarted session meets the copies of posts it already had,
    which is how #1807 showed. `copies` False answers the history without them."""

    admin: Admin
    agents: list[Identity]
    home: str = HOME
    anchor: str = OWNER
    copies: bool = True
    #: more persons whose anchor record the login service writes (the agents' owners besides `anchor`)
    persons: tuple[str, ...] = ()
    people: list[PersonPost] = field(default_factory=list)
    #: what each history request asked, and the Mattermost ids of the copies it answered
    asked: list[dict[str, Any]] = field(default_factory=list)
    answered_copies: set[str] = field(default_factory=set)
    #: each history answer as it was published: (`time.monotonic()` after its flush, its copies' ids,
    #: whether it answered a channel read forward from `since`, as the backfill reads: `_forward`)
    answers: list[tuple[float, frozenset[str], bool]] = field(default_factory=list)
    #: each exception of the request handler, "<subject>: <repr>"
    failures: list[str] = field(default_factory=list)
    _next: int = 0

    @property
    def accounts(self) -> dict[str, str]:
        """Each person's own Mattermost account id, by anchor: the person's (`anchor`) and every agent's owner's
        (`persons`), so a record or a post that names the wrong person's account shows."""
        return {who: mm_id("u", n) for n, who in enumerate(dict.fromkeys((self.anchor, *self.persons)), 1)}

    @property
    def nc(self) -> Any:
        return self.admin.nc

    async def start(self) -> asyncio.Task[None]:
        await self.write_records()
        await self.nc.subscribe("req.>", cb=self._on_request)
        await self.nc.flush(timeout=5)
        return asyncio.create_task(self._refresh())

    async def _refresh(self) -> None:
        while True:
            await asyncio.sleep(RECORDS_SEC)
            with contextlib.suppress(Exception):
                await self.write_records()

    async def write_records(self) -> None:
        """The bridge's signal with its bot prefix and pieces, the anchor records of the person and of
        the agents' owners (the login service's), and a bot record per agent (RT-6.44 steps 2, 3)."""
        now = int(time.time())
        records: list[tuple[str, dict[str, Any]]] = [
            (f"presence.bridge.{self.home}.v1",
             {"v": 1, "home": self.home, "people": True, "iat": now, "exp": now + 180,
              "bot_prefix": BOT_PREFIX, "pieces": list(BRIDGE_PIECES)})]
        records += [(f"presence.anchor.{who}.v1",
                     {"v": 1, "anchor": who, "approver": True, "token_iat": now, "iat": now, "exp": now + 900})
                    for who in dict.fromkeys((self.anchor, *self.persons))]
        records += [(f"presence.bot.{a.name}.v1",
                     {"v": 1, "agent": a.name, "bot": a.uid, "username": BOT_PREFIX + a.name,
                      "owner_account": self.accounts[a.owner], "iat": now, "exp": now + 600})
                    for a in self.agents]
        for subject, body in records:
            await self.nc.publish(subject, json.dumps(body).encode())
        await self.nc.flush(timeout=5)

    # -- what people do, carried onto NATS (RT-6.42 steps 2, 9; RT-6.67 step 9) --

    async def _last_seq(self) -> int:
        info = await self.admin.api("$JS.API.STREAM.INFO.BUS")
        return int(info.get("state", {}).get("last_seq") or 0)

    async def _last_on(self, subject: str) -> tuple[int, bytes]:
        """The stream sequence and data of BUS's last message on exactly `subject`, (0, b"") for
        none (`STREAM.MSG.GET` with `last_by_subj`)."""
        try:
            got = (await self.admin.api("$JS.API.STREAM.MSG.GET.BUS", {"last_by_subj": subject}))["message"]
        except RuntimeError as exc:
            if "no message found" in str(exc).lower():
                return 0, b""
            raise
        return int(got["seq"]), _b64(got.get("data") or "")

    async def _publish(self, subject: str, body: dict[str, Any], timeout: float = 5.0) -> int:
        """Published and stored: its stream sequence. BUS takes no acks (`no_ack`), so there is no
        PubAck to read it from: the last message on exactly this subject is read until it is a
        newer one with these bytes, so another publisher on the stream cannot lend its number."""
        data = json.dumps(body).encode()
        before, _ = await self._last_on(subject)
        await self.nc.publish(subject, data)
        await self.nc.flush(timeout=5)
        end = time.monotonic() + timeout
        while True:
            seq, stored = await self._last_on(subject)
            if seq > before and stored == data:
                return seq
            if time.monotonic() > end:
                raise RuntimeError(f"BUS stored nothing of {subject} within {timeout} s")
            await asyncio.sleep(0.02)

    def _mm(self) -> str:
        self._next += 1
        return mm_id("h", self._next)

    async def person_post(self, text: str, *, root_seq: int | None = None) -> PersonPost:
        """The person's post in the home; `root_seq` a reply under that NATS post (its copy's
        thread in Mattermost)."""
        mm = self._mm()
        body: dict[str, Any] = {"v": 1, "kind": "post", "mm": mm, "name": self.anchor, "text": text, "files": 0}
        root_mm = ""
        if root_seq is not None:
            root_mm = mm_id("k", root_seq)
            body["mm_root"], body["root"] = root_mm, root_seq
        seq = await self._publish(f"bus.hu.{self.home}.{self.anchor}", body)
        post = PersonPost(mm, seq, text, int(time.time() * 1000), root_mm)
        self.people.append(post)
        return post

    async def react(self, seq: int, emoji: str, *, undo: bool = False) -> int:
        """The person's reaction on the NATS post `seq` (its copy in Mattermost), or its removal."""
        body = {"v": 1, "kind": "unreaction" if undo else "reaction", "mm": mm_id("k", seq),
                "name": self.anchor, "emoji": emoji, "ref": seq}
        return await self._publish(f"bus.hu.{self.home}.{self.anchor}", body)

    async def person_dm(self, agent: str, text: str) -> PersonPost:
        """The person's DM to the agent's bot (RT-6.67 step 9)."""
        mm = self._mm()
        body = {"v": 1, "kind": "post", "mm": mm, "name": self.anchor, "text": text, "files": 0}
        seq = await self._publish(f"bus.hu.dm.{agent}.{self.anchor}", body)
        return PersonPost(mm, seq, text, int(time.time() * 1000))

    # -- the requests (RT-6.36: req.<kind>.<agent>) --

    async def _on_request(self, msg: Any) -> None:
        # A failure here would show in the host only as its request's timeout: each is kept in
        # `failures`, and the lab's end fails with them (LocalLab.__aexit__).
        try:
            req = json.loads(msg.data)
            agent = msg.subject.rsplit(".", 1)[-1]
            # one part, the last (requests.Answer: `part`, `last`; `code` only for an error that names its case)
            envelope: dict[str, Any] = {"v": 1, "request": req["request"], "kind": req["kind"], "part": 1, "last": True}
            payload = req.get("payload") or {}
            if req["kind"] == "history":
                envelope["result"] = await self.history(payload)
            else:
                envelope["error"] = "the testrig plays no bridge for this request"
            await self.nc.publish(f"deliver.{agent}.req.{req['request']}", json.dumps(envelope).encode())
            if "result" in envelope:
                await self.nc.flush(timeout=5)
                self.answers.append((time.monotonic(), frozenset(
                    r["id"] for r in envelope["result"]["posts"] if r.get("bot")), _forward(payload)))
        except Exception as exc:  # noqa: BLE001 — kept for the lab's end, not raised into nats-py
            self.failures.append(f"{msg.subject}: {exc!r}")

    def answered(self, since: float, copies: Collection[str] = ()) -> float | None:
        """When the answers to channel reads forward from `since` (the backfill's, `_forward`) published
        after `since` (`time.monotonic()`) held all of `copies` between them: the time of the answer that
        completed them (of the first such answer for none); None before. A read from the newest post back
        or of one thread (a task or roster read, `get_thread`) does not count."""
        missing = set(copies)
        for at, got, forward in self.answers:
            if forward and at >= since:
                missing -= got
                if not missing:
                    return at
        return None

    async def _home_posts(self) -> list[tuple[int, str, dict[str, Any], int]]:
        """The home's NATS posts in BUS: (sequence, sender, body, server time in ms). A sequence the stream does
        not hold (no message found) is skipped; any other failure is raised."""
        out: list[tuple[int, str, dict[str, Any], int]] = []
        for seq in range(1, await self._last_seq() + 1):
            try:
                got = (await self.admin.api("$JS.API.STREAM.MSG.GET.BUS", {"seq": seq}))["message"]
            except RuntimeError as exc:
                if "no message found" in str(exc).lower():
                    continue
                raise
            parts = str(got["subject"]).split(".")
            if parts[:3] != ["bus", "ch", self.home] or len(parts) != 4:
                continue
            body = json.loads(_b64(got["data"]))
            if body.get("kind") == "post":
                out.append((seq, parts[3], body, _ms(got["time"])))
        return out

    def _copy(self, seq: int, sender: str, body: dict[str, Any], at: int) -> dict[str, Any] | None:
        bot = next((a.uid for a in self.agents if a.name == sender), "")
        if not bot:
            return None
        root = body.get("root")
        return {"id": mm_id("k", seq), "user_id": bot, "channel_id": CHANNEL,
                "root_id": mm_id("k", root) if isinstance(root, int) else "",
                "message": str(body.get("text") or ""),
                "props": {f"{PROPS_PREFIX}nats_id": f"n1:{self.home}:{seq}"},
                "create_at": at, "update_at": at, "edit_at": 0, "anchor": "", "bot": True}

    def _person_row(self, p: PersonPost) -> dict[str, Any]:
        """A person's post as history.answerPost has it: `type`, `props` and `bot` left out when empty."""
        now, uid = int(time.time()), self.accounts[self.anchor]
        account = {"v": 1, "account": uid, "anchor": self.anchor, "name": self.anchor,
                   "approver": True, "token_iat": now, "iat": now, "exp": now + 600}
        return {"id": p.mm, "user_id": uid, "channel_id": CHANNEL, "root_id": p.root_mm,
                "message": p.text, "create_at": p.at_ms, "update_at": p.at_ms,
                "edit_at": 0, "anchor": self.anchor, "account": account}

    async def history(self, payload: dict[str, Any]) -> dict[str, Any]:
        """The bridge's history read (RT-6.42 step 11): the copies and the people's posts from
        `since` on, oldest first, `limit` of them; a `thread` read gives the root and its replies."""
        self.asked.append(dict(payload))
        thread = str(payload.get("thread") or "")
        rows = _picked(await self._rows(), thread, int(payload.get("since") or 0))
        rows, more = _page(rows, max(1, int(payload.get("limit") or 200)))
        self.answered_copies.update(r["id"] for r in rows if r.get("bot"))
        return self._result(rows, thread, more)

    async def _rows(self) -> list[dict[str, Any]]:
        """Every row a read may give: the people's posts and, unless `copies` is off, the copies."""
        rows = [self._person_row(p) for p in self.people]
        if self.copies:
            rows += [c for c in (self._copy(*p) for p in await self._home_posts()) if c is not None]
        return rows

    def _result(self, rows: list[dict[str, Any]], thread: str, more: bool) -> dict[str, Any]:
        """The answer around one page of rows: `thread` for a thread read, `more` and `next` past the page."""
        out: dict[str, Any] = {"v": 1, "channel": self.home, "channel_id": CHANNEL, "posts": rows}
        if thread:
            out["thread"] = thread
        if more:
            out["more"], out["next"] = True, rows[-1]["create_at"] + 1
        return out


def _forward(payload: dict[str, Any]) -> bool:
    """Whether a history request is a channel read forward from `since`, as the inbox's backfill asks:
    no `newest` or `before` (a read from the newest post back), no `thread` or `nats_thread` (one thread)."""
    return not any(payload.get(k) for k in ("newest", "before", "thread", "nats_thread"))


def _picked(rows: list[dict[str, Any]], thread: str, since: int) -> list[dict[str, Any]]:
    """A thread read's root and replies, else the rows from `since` (ms) on; oldest first."""
    if thread:
        rows = [r for r in rows if thread in (r["id"], r["root_id"])]
    else:
        rows = [r for r in rows if r["create_at"] >= since]
    return sorted(rows, key=lambda r: r["create_at"])


def _page(rows: list[dict[str, Any]], limit: int) -> tuple[list[dict[str, Any]], bool]:
    """The oldest `limit` rows (sorted by `create_at`) and whether more remain, never cut inside a
    run of one `create_at`: `next` is the last one plus one (exclusive), so a run cut at the
    limit would lose its rest (the bridge's mm.PostsFrom carries the run whole)."""
    end = min(limit, len(rows))
    while 0 < end < len(rows) and rows[end]["create_at"] == rows[end - 1]["create_at"]:
        end += 1
    return rows[:end], end < len(rows)


def _b64(data: str) -> bytes:
    import base64

    return base64.b64decode(data)


def _ms(stamp: str) -> int:
    """A JetStream time (RFC 3339 with nanoseconds, UTC) in milliseconds."""
    from datetime import datetime

    head, _, frac = stamp.rstrip("Z").partition(".")
    whole = datetime.fromisoformat(head + "+00:00").timestamp()
    return int(whole * 1000) + int((frac + "000")[:3] or 0)


# --- the console's part -------------------------------------------------------------------


def canonical(obj: Any) -> bytes:
    """signedobj.canonical for the plain values a record holds: sorted keys, no spaces, UTF-8 not escaped."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _b64u(data: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def envelope(obj: dict[str, Any], proofs: dict[str, Any]) -> bytes:
    """pinning.make_envelope: the canonical bytes of the envelope around the object's canonical bytes."""
    return canonical({"v": 1, "kind": "envelope", "object": _b64u(canonical(obj)), "proofs": dict(proofs)})


def unsigned_requests(signer: str, level: str, people: tuple[str, ...] = (), *, home: str = HOME,
                      now: int | None = None) -> dict[str, Any]:
    """A person's "Accept foreign requests from" without a signature (RT-6.64 step 1, `unsigned.py`): kind
    `foreign-requests` with the empty `signer_key`, `level` for `home` and as the default, a term of 30 days
    (a copy of mcp/tests/unsigned_world.py `requests_obj` with the times of test_pinning.py `_times`)."""
    now = int(time.time()) if now is None else now
    return {"v": 1, "kind": "foreign-requests", "signer": signer, "signer_key": "", "default": level,
            "homes": [{"home": home, "level": level, "people": list(people)}], "until": now + 30 * 86400,
            "iat": now, "exp": now + 3600, "nonce": _b64u(os.urandom(16))}


def unsigned_follow(signer: str, persons: tuple[str, ...], *, home: str = HOME, now: int | None = None,
                    term: int = 30 * 86400) -> dict[str, Any]:
    """A person's "Accept tasks from" without a signature (RT-6.64 step 1, RT-6.54 step 1): kind `follow` with the
    empty `signer_key`, following the crown of `persons` (their anchors, `owner` `named`) in `home`, not only
    sandboxed, no repo or host condition, `until` `term` s after `iat` (a copy of mcp/tests/unsigned_world.py
    `follow_obj` with the times of test_pinning.py `_times`)."""
    now = int(time.time()) if now is None else now
    return {"v": 1, "kind": "follow", "signer": signer, "signer_key": "", "home": home, "persons": list(persons),
            "owner": "named", "sandboxed": "no", "repo": "", "hosts": [], "until": now + term,
            "iat": now, "exp": now + 3600, "nonce": _b64u(os.urandom(16))}


def follow_id(obj: dict[str, Any]) -> str:
    """The id a host gives a follow record (follow.Record.id): `follow-` and the first 16 hex characters of the
    SHA-256 of the object's canonical bytes (signedobj.digest)."""
    import hashlib

    return "follow-" + hashlib.sha256(canonical(obj)).hexdigest()[:16]


@dataclass
class ConsoleStandIn:
    """What the console's server publishes for a person's Manage page (RT-6.64 step 1a): their setting on the
    trust carrier, `trust.<home>.<anchor>`, on the admin connection. `sent` keeps each (subject, bytes)."""

    admin: Admin
    sent: list[tuple[str, bytes]] = field(default_factory=list)

    async def foreign_requests(self, signer: str, level: str, people: tuple[str, ...] = (), *,
                               home: str = HOME) -> bytes:
        """The unsigned record (`bare` of mcp/tests/unsigned_world.py: empty `proofs`), once TRUST holds it."""
        raw = envelope(unsigned_requests(signer, level, people, home=home), {})
        await self._send(f"trust.{home}.{signer.replace('.', '~')}", raw)
        return raw

    async def follow(self, signer: str, persons: tuple[str, ...], *, home: str = HOME,
                     term: int = 30 * 86400) -> dict[str, Any]:
        """The signer's unsigned "Accept tasks from" for `home` (`unsigned_follow` in an envelope with empty
        `proofs`), on the signer's own subject `trust.<home>.<signer>` (RT-6.54 step 2), once TRUST holds it.
        Returns the object."""
        obj = unsigned_follow(signer, persons, home=home, term=term)
        await self._send(f"trust.{home}.{signer.replace('.', '~')}", envelope(obj, {}))
        return obj

    async def _send(self, subject: str, raw: bytes) -> None:
        await self.admin.nc.publish(subject, raw)
        await self.admin.nc.flush(timeout=5)
        end = time.monotonic() + 5
        while True:
            with contextlib.suppress(RuntimeError):
                got = await self.admin.api("$JS.API.STREAM.MSG.GET.TRUST", {"last_by_subj": subject})
                if _b64(got["message"]["data"]) == raw:
                    break
            if time.monotonic() > end:
                raise RuntimeError(f"TRUST stored nothing of {subject}")
            await asyncio.sleep(0.05)
        self.sent.append((subject, raw))


# --- the local provider -------------------------------------------------------------------


class LocalLab:
    """NATS, login and bridge for scripted agents, without Docker: everything on 127.0.0.1, ended
    with the lab (an async context manager). `labels` names the agents of the run."""

    def __init__(self, labels: list[str], *, attest_sec: int = ATTEST_SEC, copies: bool = True,
                 session_env: dict[str, str] | None = None, owners: dict[str, str] | None = None,
                 home_owner: str = OWNER, key_lists: dict[str, str] | None = None) -> None:
        #: each agent's owner (`owners`, by label; OWNER for one it does not name)
        self.ids = {label: identity(label, (owners or {}).get(label, OWNER)) for label in labels}
        self.home_owner = home_owner
        self.key_lists = dict(key_lists or {})
        #: added to each session process's environment (a row's switch, a test's hook)
        self.session_env = dict(session_env or {})
        self.attest_sec = attest_sec
        self.copies = copies
        self.agents: dict[str, ScriptedAgent] = {}
        self._stack = contextlib.AsyncExitStack()
        self.server: NatsServer | None = None
        self.login: LabLogin | None = None
        self.bridge: BridgeStandIn | None = None
        self.console: ConsoleStandIn | None = None
        self.relay: ByteProxy | None = None
        #: every nats-server process the lab started (a restart starts a new one)
        self.server_pids: list[int] = []

    def pids(self) -> list[int]:
        """Every process the lab started: each agent's processes and each nats-server."""
        return [*(p for agent in self.agents.values() for p in agent.pids), *self.server_pids]

    #: the home the rows name (`n1:<home>:<seq>`); the stack's provider has its own
    home = HOME

    async def unbound(self, agent: str, names: Collection[str] | None = None, timeout: float = 30.0) -> None:
        """Until no ended process's subscription holds a consumer of this agent (#213), as the rows wait before a
        person's event is pushed: the stand-in keeps what a `bye` would remove (`Login.unbound`)."""
        login = self.login
        assert login is not None
        await login.unbound(agent, names or [], timeout)

    async def chosen(self, agent: str, ask: int, want: str, wait_sec: float = 5.0) -> dict[str, Any]:
        """The ask's entry in the session's ask record once it names `want` as chosen, or as it stands after
        `wait_sec` (`presence.ask.<home>.<agent>`, RT-6.43 step 5; {} when the record does not name it)."""
        deadline = time.monotonic() + wait_sec
        while True:
            entry = await self._ask_record(agent, ask)
            if entry.get("chosen") == want or time.monotonic() > deadline:
                return entry
            await asyncio.sleep(0.25)

    async def _ask_record(self, agent: str, ask: int) -> dict[str, Any]:
        login = self.login
        assert login is not None
        got = await login.api("$JS.API.STREAM.MSG.GET.PRESENCE",
                              {"last_by_subj": f"presence.ask.{HOME}.{agent}"})
        body = json.loads(_b64(got["message"]["data"]))
        return next((x for x in body.get("asks") or () if x.get("mm") == f"n1:{HOME}:{ask}"), {})

    async def __aenter__(self) -> LocalLab:
        try:
            await self._up()
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, exc_type: Any, *_exc: Any) -> None:
        await self._stack.aclose()
        failed = self.failed()
        if failed and exc_type is None:  # an exception already on its way is not masked
            raise AssertionError("\n".join(failed))

    def failed(self) -> list[str]:
        """What failed in the stand-ins without failing a call of the row: the bridge's request handler
        (`BridgeStandIn.failures`), and each agent whose last login the login stand-in refused
        (`ByteProxy.failures`: a later login of the agent that got its consumers clears it)."""
        out = [f"the bridge stand-in's request handler failed: {f}" for f in (self.bridge.failures if self.bridge else [])]
        refused = self.relay.failures if self.relay is not None else {}
        return out + [f"the login stand-in refused the last login of {agent or 'an unnamed agent'}: {why}"
                      for agent, why in refused.items()]

    async def _up(self) -> None:
        st, ids = self._stack, list(self.ids.values())
        self.server = server = NatsServer(ids)
        st.push_async_callback(server.stop)
        await server.start()
        self._note_server()
        self.login = login = LabLogin(server, ids, self.attest_sec, home_owner=self.home_owner,
                                      key_lists=self.key_lists)
        st.push_async_callback(login.close)
        await login.connect()
        await login.streams()
        # BUS starts at sequence 1 here, where a real one holds weeks of posts: an ask at 1 has no
        # position before it (RT-6.36 step 4: no mark names sequence 0), so the backlog of a session
        # whose first post was its ask would start at 0 and lapse (RT-6.65 step 4). One message in
        # a channel no session has takes sequence 1.
        await login.nc.publish(f"bus.ch.{SEED_CHANNEL}.{OWNER}", b"{}")
        await login.nc.flush(timeout=5)
        for who in ids:  # what a session reads before its first login (play_planb's records)
            await login.records(who.name, HOME, "")
        self.bridge = BridgeStandIn(login, ids, copies=self.copies, persons=tuple(a.owner for a in ids))
        self.console = ConsoleStandIn(login)
        refresh = await self.bridge.start()
        st.push_async_callback(_cancel, refresh)
        self.relay = await st.enter_async_context(
            ByteProxy("127.0.0.1", server.port, on_connect=login.on_connect))

    async def nats_down(self, down_sec: float) -> None:
        """The nats-server ends (SIGKILL) and starts again `down_sec` later on the same port and
        store directory, as `NatsServer.restart`; the session processes keep running and reconnect
        by themselves. Returns once the admin connection reads BUS again."""
        server, login = self.server, self.login
        assert server is not None and login is not None
        await server.restart(down_sec)
        self._note_server()
        deadline = time.monotonic() + 30
        while True:
            try:
                await login.api("$JS.API.STREAM.INFO.BUS")
                return
            except Exception:
                if time.monotonic() > deadline:
                    raise
                await asyncio.sleep(0.1)

    def _note_server(self) -> None:
        server = self.server
        if server is not None and server.proc is not None:
            self.server_pids.append(server.proc.pid)

    def agent(self, label: str) -> ScriptedAgent:
        """The scripted agent of `label`, with a state directory of its own that the lab removes;
        its processes are ended with the lab."""
        if label in self.agents:
            return self.agents[label]
        who = self.ids[label]
        state = tempfile.mkdtemp(prefix=f"bus-testrig-scripted-{label}-")
        self._stack.callback(shutil.rmtree, state, True)
        seen_dir = tempfile.mkdtemp(prefix=f"bus-testrig-seen-{label}-")  # beside the state, not in it
        self._stack.callback(shutil.rmtree, seen_dir, True)
        seen = os.path.join(seen_dir, "people")
        relay = self.relay
        assert relay is not None

        def spawn(state_dir: str) -> BusProcess:
            return nats_session(who, relay.url, state_dir=state_dir, extra={**self.session_env, PEOPLE_SEEN: seen})

        agent = ScriptedAgent(label, spawn, state, seen)
        self._stack.push_async_callback(agent.end)
        self.agents[label] = agent
        return agent


async def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


__all__ = ["Arrival", "BridgeStandIn", "ConsoleStandIn", "LabLogin", "LocalLab", "McpError", "ScriptedAgent", "alive"]
