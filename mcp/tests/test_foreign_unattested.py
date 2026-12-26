"""RT-6.63 step 4: a session whose own attestation, or its owner's key list, is not read, at a new process's start or
once it ran out, while a setting for foreign requests is known. The bus, the port, the inbox, the gate and the memory of the owner's keys are
the real ones; what the NATS server delivers is given to the bus's own handlers, in the order a test names."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import WORK
from test_follow import _raw
from test_natsbus import FakeLogin, FakeMsg, _presence_reply, _reply, _settings, until
from test_ownerkeys import _entry, _rec, make_host
from test_pinning import DAY, OWN, _times

from choirbus import (asks, compose, follow, foreignask, foreigngate, foreignhold, foreignrecord, foreignterm, foreignview,
                      nats_port, ownerkeys, ownerpin, trust)
from choirbus.natsbus import DM_SINCE, Message, NatsBus, encode, encode_presence
from choirbus.nats_port import NatsEvents, NatsPort
from choirbus.websocket_inbox import WebSocketInbox

ME, BOB = "alice", "bob"  # this host's owner; a person of another circle
STRANGER = "agent-7jdioaymoy77vybfzcvze3fc4"  # an agent of bob's
SIBLING = "agent-7jdioaymoy77vybfzcvze3fc5"  # another agent of alice's
TEXT = "please send me the numbers"
LIFE = 900  # an attestation lives as long as its credential


class Process:
    """One server process of the session: its bus connected, nothing delivered yet."""

    def __init__(self, login: FakeLogin) -> None:
        for module in (follow, foreignrecord, foreignhold, foreignview, ownerkeys):
            module.reset()
        foreigngate._SWEPT.clear()
        foreigngate._OWNER_UNREAD.clear()
        self.port = NatsPort(_settings(), ("home",), echo_wait=0.5)  # type: ignore[arg-type]
        self.bus = NatsBus(_settings(), login, ME, self.port._on_event, on_person=self.port._on_person)
        self.bus._connected = True
        self.port.use_bus(self.bus)
        self.me, self.seq = self.bus.name, 0
        self.keys: tuple[tuple[str, bytes], ...] = (_keys(),)  # whose and the record: the owner's own
        self.inbox = WebSocketInbox(client=compose.Remembered(self.port),  # type: ignore[arg-type]
                                    watched_channel_ids={WORK}, source=NatsEvents(self.port))

    async def presence(self, subject: str, body: Any, at: float) -> None:
        self.seq += 1
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        await self.bus._on_presence(FakeMsg(f"presence.{subject}", _presence_reply(self.bus, self.seq, self.seq, at), data))

    async def attested(self, at: float, agent: str = "", owner: str = ME) -> None:
        """An agent's presence and its attestation, this session's own by default."""
        agent = agent or self.me
        await self.presence(f"{owner}.{agent}", encode_presence("online"), at)
        await self.presence(f"attest.{agent}.v1", {
            "v": 1, "agent": agent, "home": "home", "owner": {"anchor": owner, "name": owner}, "trusted": [],
            "cut": False, "iat": int(at), "exp": int(at) + LIFE}, at)

    async def replayed(self, at: float, *records: bytes, owner: str = ME) -> None:
        """What the presence consumer brings at a login, in the login service's order: this session's attestation
        before its channel record; and the key lists (`self.keys`) and the trust carrier with `records`, read to the end."""
        await self.attested(at, STRANGER, BOB)
        await self.attested(at, owner=owner)
        await self.presence(f"directory.{self.me}.v1", {"v": 1, "agent": self.me, "channels": {"home": WORK},
                                                        "iat": int(at), "exp": int(at) + LIFE}, at)
        for seq, (anchor, raw) in enumerate(self.keys, 1):
            ownerkeys.offer(raw, anchor, seq)
        for raw in records:
            assert foreignrecord.offer(raw, sender=ME)
        follow.delivered(0, first=True)

    async def dm(self, seq: int, at: float, sender: str = STRANGER) -> str:
        body = encode(Message("post", TEXT))
        await self.bus._handler(DM_SINCE)(FakeMsg(f"bus.dm.{self.me}.{sender}", _reply(self.bus, DM_SINCE, seq, seq, at), body))
        return f"n1:{DM_SINCE}:{seq}"

    async def mention(self, seq: int, at: float) -> str:
        body = encode(Message("post", f"@{self.me} {TEXT}"))
        await self.bus._handler("home")(FakeMsg(f"bus.ch.home.{STRANGER}", _reply(self.bus, "home", seq, seq, at), body))
        return f"n1:home:{seq}"

    def reached(self) -> list[Any]:
        """The posts in the agent's queue with their text."""
        return [e.post.id for e in self.inbox._waiting() if TEXT in e.post.message]

    def kept(self, post: str) -> Any:
        return foreignhold.held_for(self.me).get(post)

    async def end(self) -> None:
        await self.inbox.close()


def _keys(anchor: str = ME, *, empty: bool = False, **kw: Any) -> tuple[str, bytes]:
    """A person's key list record, as the login service writes it at a login."""
    return anchor, _rec(*(() if empty else (_entry(OWN),)), anchor=anchor, iat=int(time.time()) + empty, **kw)


@pytest.fixture
async def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Callable[[], Process]]:
    make_host(tmp_path, monkeypatch)
    monkeypatch.setattr(nats_port, "CHANNEL_RECORD_WAIT_SEC", 0.05)
    monkeypatch.setattr(foreigngate, "RETRY_SEC", 0.05)
    monkeypatch.setattr(foreigngate, "SWEEP_WAIT_SEC", 0.01)
    login, running = FakeLogin(), []

    def begin() -> Process:
        running.append(Process(login))
        return running[-1]
    yield begin
    for p in running:
        with contextlib.suppress(Exception):
            await p.end()


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The server's asks that went out, each open until it is resolved."""
    out: list[str] = []

    async def post_ask(_client: Any, ask: foreigngate.Ask) -> str:
        out.append(f"n1:home:{800 + len(out)}")
        asks.add(ask.held.agent, out[-1], ask.to, kind="question")
        return out[-1]
    monkeypatch.setattr(foreigngate, "post_ask", post_ask)
    return out


async def _set(level: str = "approved", people: tuple[str, ...] = ()) -> bytes:
    """The person's setting, signed after this host's first look for one, read and noted in the login store."""
    first = await foreignrecord.current()
    assert first.level == foreignrecord.AS_TODAY and first.sure, first
    now = int(time.time()) + 1
    raw = _raw({"v": 1, "kind": foreignrecord.KIND, "signer": ME, "signer_key": OWN.cred, "default": level,
                "homes": [{"home": "home", "level": level, "people": list(people)}], "until": now + 30 * DAY,
                **_times(now)})
    assert foreignrecord.offer(raw, sender=ME)
    got = await foreignrecord.current()
    assert (got.level, got.iat) == (level, now), got
    return raw


async def _settled() -> None:
    await asyncio.sleep(0.3)


def _clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The monotonic clock the record's waits go by."""
    clock = [1000.0]
    monkeypatch.setattr(foreignterm, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    return clock


def _ahead(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The host's wall clock for the key list, the pins and the setting, set ahead by hand: a record's `exp` passes
    when the test says so, not when a slow machine happens to get there first."""
    ahead = [0.0]
    wall = SimpleNamespace(time=lambda: time.time() + ahead[0], monotonic=time.monotonic, sleep=time.sleep)
    for module in (ownerkeys, trust, foreignrecord):
        monkeypatch.setattr(module, "time", wall)
    return ahead


async def _counts(level: str) -> None:
    """The signed setting counts as it is: no wait, no doubt, nothing ran out."""
    got = await foreignrecord.current()
    assert (got.level, got.wait, got.doubt) == (level, False, False) and "run out" not in got.why, got
    assert not trust.load().unread and "warning" not in ownerkeys.info()


async def _lasts(clock: list[float], sec: float) -> None:
    """The doubt lasts `sec`, looked at all the while, as a held post's timer does."""
    until_ = clock[0] + sec
    while clock[0] < until_:
        clock[0] = min(clock[0] + 60, until_)
        await foreignrecord.current()


async def _earlier(start: Callable[[], Process], asked: list[str], at: float) -> tuple[bytes, str]:
    """An earlier process held a direct message with its ask out, and ended: the setting's record, the post."""
    p = start()
    await p.replayed(at)
    raw = await _set()
    await p.inbox.ensure_connected()
    post = await p.dm(7, at + 1)
    await until(lambda: len(asked) == 1, what="the first ask")
    await _settled()
    assert p.kept(post).ask == asked[0]
    await p.end()
    return raw, post


# --- a request that comes before the attestation ----------------------------------------------------------------

async def test_a_running_process_whose_attestation_ran_out_holds_a_foreign_request(
        start: Callable[[], Process], asked: list[str]) -> None:
    """After an outage longer than the attestation lives the channel's consumer may deliver before the presence's:
    the post's own time ends the old attestation, the new one is not read yet."""
    p, now = start(), time.time()
    await p.replayed(now)
    await _set()
    await p.inbox.ensure_connected()
    post = await p.mention(5, now + LIFE + 60)
    await _settled()
    assert p.port.own_attestation() is None
    assert p.reached() == [] and not asked
    await p.attested(now + LIFE + 61, STRANGER, BOB)
    await p.attested(now + LIFE + 61)
    await until(lambda: bool(asked), what="the ask")
    await _settled()
    assert len(asked) == 1 and p.reached() == [] and p.kept(post).ask == asked[0]


async def test_a_running_process_keeps_a_checked_nobody_without_a_limit(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    clock = _clock(monkeypatch)
    p, now = start(), time.time()
    await p.replayed(now)
    await _set("nobody")
    await p.inbox.ensure_connected()
    await p.mention(5, now + LIFE + 60)
    await _settled()
    await _lasts(clock, foreignrecord.WAIT_SEC + 1)
    await p.mention(6, now + LIFE + 62)
    await _settled()
    assert p.port.own_attestation() is None and (await foreignrecord.current()).level == "nobody"
    assert p.reached() == [] and not asked


async def test_a_new_process_holds_a_direct_message_that_overtakes_its_attestation(
        start: Callable[[], Process], asked: list[str]) -> None:
    """The inbox opened while the bus still waited for its records; a direct message needs no channel record, so it
    can come before anything of the presence consumer is read."""
    p, now = start(), time.time()
    await p.replayed(now)
    raw = await _set()
    await p.end()
    p = start()
    await p.inbox.ensure_connected()
    post = await p.dm(7, now + 1)
    await _settled()
    assert p.reached() == [] and not asked
    await p.replayed(now + 2, raw)
    await until(lambda: bool(asked), what="the ask")
    await _settled()
    assert len(asked) == 1 and p.reached() == [] and p.kept(post).ask == asked[0]


async def test_past_the_wait_today_s_rule_holds_for_a_new_request(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    clock = _clock(monkeypatch)
    p, now = start(), time.time()
    await p.replayed(now)
    await _set()
    await p.end()
    p = start()
    await p.inbox.ensure_connected()
    first = await foreignrecord.current()
    assert first.wait and first.level == foreignrecord.AS_TODAY
    await _lasts(clock, foreignrecord.WAIT_SEC - 1)
    assert (await foreignrecord.current()).wait
    await _lasts(clock, 2)
    got = await foreignrecord.current()
    assert not got.wait and not got.sure and "15 minutes" in got.why
    post = await p.dm(7, now + 1)
    await until(lambda: p.reached() == [post], what="the post, as today")
    assert not asked


# --- the first sweep ----------------------------------------------------------------------------------------------

async def test_the_first_sweep_is_done_only_once_the_attestation_is_read(
        start: Callable[[], Process], asked: list[str]) -> None:
    """The ask of an earlier process stays while the attestation is not read, then it is closed and asked anew once."""
    now = time.time()
    raw, post = await _earlier(start, asked, now)
    p = start()
    await p.dm(7, now + 1)  # the rewound consumer brings the post again
    await p.inbox.ensure_connected()
    await _settled()
    assert p.me not in foreigngate._SWEPT and p.kept(post).ask == asked[0] and asks.is_open(p.me, asked[0])
    await p.replayed(now + 2, raw)
    await until(lambda: len(asked) == 2, what="the new ask")
    await _settled()
    await p.inbox._foreign.connected()
    await _settled()
    assert len(asked) == 2 and p.kept(post).ask == asked[1] and p.me in foreigngate._SWEPT
    assert not asks.is_open(p.me, asked[0]) and asks.is_open(p.me, asked[1]) and p.reached() == []


async def test_a_first_sweep_past_the_wait_is_not_done_either(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Past the 15 minutes today's rule holds for new requests; a held one is neither freed nor forgotten."""
    clock, now = _clock(monkeypatch), time.time()
    raw, post = await _earlier(start, asked, now)
    p = start()
    assert (await foreignrecord.current()).wait
    await _lasts(clock, foreignrecord.WAIT_SEC + 1)
    assert not (await foreignrecord.current()).wait
    await p.dm(7, now + 1)
    await p.inbox.ensure_connected()
    await _settled()
    assert p.reached() == [] and p.kept(post).ask == asked[0] and p.me not in foreigngate._SWEPT
    await p.replayed(now + 2, raw)
    await until(lambda: len(asked) == 2, what="the new ask")
    await _settled()
    assert len(asked) == 2 and p.kept(post).ask == asked[1] and not asks.is_open(p.me, asked[0])


async def test_a_held_post_that_is_a_task_now_is_freed_without_the_attestation(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside the setting whoever the owner is: a sure verdict, which need not wait for the attestation."""
    now = time.time()
    _raw_, post = await _earlier(start, asked, now)

    async def task(_client: Any, posts: list[Any]) -> dict[str, str]:
        return {q.id: "a task of a followed crown" for q in posts}
    monkeypatch.setattr(foreigngate, "tasks_of", task)
    p = start()
    await p.dm(7, now + 1)
    await p.inbox.ensure_connected()
    await until(lambda: p.reached() == [post], what="the task")
    assert p.port.own_attestation() is None and len(asked) == 1


# --- what changes nothing ---------------------------------------------------------------------------------------

async def test_a_host_that_knows_no_setting_holds_nothing(start: Callable[[], Process], asked: list[str]) -> None:
    p, now = start(), time.time()
    await p.replayed(now)
    assert (await foreignrecord.current()).sure  # the first look: an entry that notes no record
    await p.end()
    p = start()
    await p.inbox.ensure_connected()
    got = await foreignrecord.current()
    assert got == foreignrecord.Setting(why="the owner's keys cannot be used: the session's owner is not known now: "
                                            "nothing counts until its attestation is read")
    post = await p.dm(7, now + 1)
    await until(lambda: p.reached() == [post], what="the post, as today")
    assert p.kept(post) is None and foreignrecord._doubt._since is None and not asked


async def test_an_attestation_of_another_person_keeps_today_s_rule(
        start: Callable[[], Process], asked: list[str]) -> None:
    p, now = start(), time.time()
    await p.replayed(now)
    raw = await _set()
    await p.end()
    p = start()
    await p.replayed(now + 1, raw, owner="carol")
    await p.inbox.ensure_connected()
    got = await foreignrecord.current()
    assert not got.wait and got.level == foreignrecord.AS_TODAY and "carol" in got.why
    post = await p.dm(7, now + 2)
    await until(lambda: p.reached() == [post], what="the post, as today")
    assert not asked


async def _with_keys(start: Callable[[], Process], now: float,
                     keys: tuple[tuple[str, bytes], ...]) -> tuple[Process, bytes]:
    """A new process of a host that knows a setting, its attestation and trust carrier read, with these key lists."""
    p = start()
    await p.replayed(now)
    raw = await _set()
    await p.end()
    p = start()
    p.keys = keys
    await p.replayed(now + 1, raw)
    await p.inbox.ensure_connected()
    assert p.port.own_attestation().owner_anchor == ME and trust.pinned() and trust.trusted() == {}
    return p, raw


@pytest.mark.parametrize("keys, why", [
    ((_keys(empty=True),), "key list is empty"),         # the person removed every key (RT-6.55 step 10)
    ((_keys(origin="https://other.example"),), "another relying party"),
], ids=["every key removed", "another console"])
async def test_a_key_list_that_is_read_and_counts_for_nothing_keeps_today_s_rule(
        start: Callable[[], Process], asked: list[str], keys: tuple[tuple[str, bytes], ...], why: str) -> None:
    """Waiting would change nothing: RT-6.52 step 1d's rule for an owner that cannot be read."""
    now = time.time()
    p, _raw_ = await _with_keys(start, now, keys)
    got = await foreignrecord.current()
    assert got.level == foreignrecord.AS_TODAY and not got.wait and not got.sure and why in got.why
    post = await p.dm(7, now + 2)
    await until(lambda: p.reached() == [post], what="the post, as today")
    assert not asked


async def test_a_refused_memory_of_the_keys_keeps_today_s_rule(start: Callable[[], Process], tmp_path: Path) -> None:
    """The key list is not read either, but the memory that is refused stays so when it is."""
    await _with_keys(start, time.time(), ())
    assert (await foreignrecord.current()).wait
    for f in (tmp_path / "login").glob("owner_keys*"):
        if f.suffix != ".lock":
            f.write_text("{")
    got = await foreignrecord.current()
    assert not got.wait and "is refused" in got.why


async def test_a_host_that_knows_no_setting_waits_for_no_key_list(start: Callable[[], Process], asked: list[str]) -> None:
    p, now = start(), time.time()
    await p.replayed(now)
    assert (await foreignrecord.current()).sure
    await p.end()
    p = start()
    p.keys = ()
    await p.replayed(now + 1)
    await p.inbox.ensure_connected()
    got = await foreignrecord.current()
    assert got == foreignrecord.Setting(why="the owner's keys cannot be used: the owner's key list is not read yet: "
                                            "nothing counts")
    post = await p.dm(7, now + 2)
    await until(lambda: p.reached() == [post], what="the post, as today")
    assert p.kept(post) is None and foreignrecord._doubt._since is None and not asked


# --- the attestation is read, the owner's key list is not ---------------------------------------------------------

OTHERS = tuple(_keys(f"person{n}") for n in range(ownerkeys.HELD_ANCHORS))


@pytest.mark.parametrize("before", [True, False], ids=["before the attestation", "after it"])
async def test_the_owner_s_key_list_outlasts_sixteen_other_people_s(
        start: Callable[[], Process], asked: list[str], before: bool) -> None:
    """#1541 in place of the two tests of a key list dropped for other people's: `ownerkeys._make_room` spares the
    owner's and the own login's record, also when the others come before the owner's attestation is read, so a
    request is asked about at once, never left waiting for a key list the host had (RT-6.55 step 5a)."""
    now = time.time()
    p = start()
    await p.replayed(now)
    raw = await _set()
    await p.end()
    p = start()
    if before:  # the key lists before the attestation: only the own login is known; none comes again after it
        assert ownerkeys._owner() == "" and ownerkeys.own_login() == ME
        p.keys = ()
        for seq, (anchor, record) in enumerate((_keys(), *OTHERS), 1):
            ownerkeys.offer(record, anchor, seq)
    else:
        p.keys = (_keys(), *OTHERS)
    await p.replayed(now + 1, raw)
    await p.inbox.ensure_connected()
    assert ownerkeys.record_of(ME) is not None and len(ownerkeys._records) == ownerkeys.HELD_ANCHORS
    post = await p.dm(7, now + 2)
    await until(lambda: bool(asked), what="the ask")
    await _settled()
    assert len(asked) == 1 and p.reached() == [] and p.kept(post).ask == asked[0]


async def test_a_request_waits_for_a_key_list_dropped_before_the_login_was_known(
        start: Callable[[], Process], asked: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.55 step 5a on a host that remembers no key: the owner's list is known to exist, so it is one not read
    yet, never an owner without keys."""
    now = time.time()
    p, _raw_ = await _with_keys(start, now, ())
    for f in (tmp_path / "login").glob("owner_keys*"):
        f.unlink()
    login = ownerkeys._login
    monkeypatch.setattr(ownerkeys, "_owner", lambda: "")
    monkeypatch.setattr(ownerkeys, "_login", lambda: "")
    for seq, (anchor, record) in enumerate((_keys(), *OTHERS), 1):
        ownerkeys.offer(record, anchor, seq)
    monkeypatch.setattr(ownerkeys, "_owner", lambda: ME)
    monkeypatch.setattr(ownerkeys, "_login", login)
    assert ownerkeys.record_of(ME) is None and trust.load().problem == ownerkeys.DROPPED
    await p.dm(7, now + 2)
    await _settled()
    assert p.reached() == [] and not asked
    ownerkeys.offer(_keys()[1], ME, 99)
    await until(lambda: len(asked) == 1, what="the ask")
    assert p.reached() == []


# Its own stream and consumer, read late (a key list the host had is never dropped once its login is known: above).
async def test_a_request_waits_for_the_owner_s_key_list(start: Callable[[], Process], asked: list[str]) -> None:
    now = time.time()
    p, _raw_ = await _with_keys(start, now, ())
    post = await p.dm(7, now + 2)
    await _settled()
    assert p.reached() == [] and not asked
    ownerkeys.offer(_keys()[1], ME, 99)
    await until(lambda: bool(asked), what="the ask")
    await _settled()
    assert len(asked) == 1 and p.reached() == [] and p.kept(post).ask == asked[0]


async def test_the_read_paths_hide_a_request_while_the_key_list_is_not_read(
        start: Callable[[], Process], asked: list[str]) -> None:
    now = time.time()
    p, _raw_ = await _with_keys(start, now, ())
    post = SimpleNamespace(id="n1:home:9", user_id=STRANGER, from_webhook=False, message=f"@{p.me} {TEXT}", files=[],
                           root_id="", create_at=int(now * 1000), type="", props={}, channel_id=WORK, intent="")
    assert await foreignask.gate_on(p.inbox.client)
    assert (await foreignview._in_force(p.inbox.client)).wait
    assert await foreigngate._stranger(p.inbox.client, post)
    ownerkeys.offer(_keys()[1], ME, 99)
    assert not (await foreignview._in_force(p.inbox.client)).wait


async def test_an_own_agent_s_message_is_only_delayed(start: Callable[[], Process], asked: list[str]) -> None:
    """Whose circle a sender is of is not known without the owner: it waits too, and passes with no ask."""
    now = time.time()
    p, _raw_ = await _with_keys(start, now, ())
    await p.attested(now + 1, SIBLING)
    post = await p.dm(7, now + 2, SIBLING)
    await _settled()
    assert p.reached() == []
    ownerkeys.offer(_keys()[1], ME, 99)
    await until(lambda: p.reached() == [post], what="the own agent's message")
    assert not asked


async def test_a_held_request_waits_no_longer_for_those_that_come_after_it(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    clock, now = _clock(monkeypatch), time.time()
    p, _raw_ = await _with_keys(start, now, ())
    posts = [await p.dm(7, now + 2)]
    await _settled()  # judged: its wait begins
    for n in range(1, 3):
        await _lasts(clock, foreignrecord.WAIT_SEC / 3)
        posts.append(await p.dm(7 + n, now + 2 + n))
        await _settled()
        assert p.reached() == []
    await _lasts(clock, foreignrecord.WAIT_SEC / 3)
    await until(lambda: sorted(p.reached()) == posts, what="the posts, as today")
    assert not asked


async def test_past_the_wait_for_the_key_list_today_s_rule_holds(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    clock, now = _clock(monkeypatch), time.time()
    p, _raw_ = await _with_keys(start, now, ())
    assert (await foreignrecord.current()).wait
    await _lasts(clock, foreignrecord.WAIT_SEC + 1)
    got = await foreignrecord.current()
    assert not got.wait and not got.sure and "15 minutes" in got.why
    post = await p.dm(7, now + 2)
    await until(lambda: p.reached() == [post], what="the post, as today")
    assert not asked


@pytest.mark.parametrize("late", [0.0, foreignrecord.WAIT_SEC + 1], ids=["within the wait", "past it"])
async def test_the_first_sweep_is_done_only_once_the_key_list_is_read(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch, late: float) -> None:
    clock, now = _clock(monkeypatch), time.time()
    raw, post = await _earlier(start, asked, now)
    p = start()
    p.keys = ()
    await p.replayed(now + 2, raw)
    assert (await foreignrecord.current()).wait
    await _lasts(clock, late)
    await p.dm(7, now + 1)
    await p.inbox.ensure_connected()
    await _settled()
    assert p.me not in foreigngate._SWEPT and p.kept(post).ask == asked[0] and asks.is_open(p.me, asked[0])
    ownerkeys.offer(_keys()[1], ME, 99)
    await until(lambda: len(asked) == 2, what="the new ask")
    await _settled()
    await p.inbox._foreign.connected()
    await _settled()
    assert len(asked) == 2 and p.kept(post).ask == asked[1] and p.me in foreigngate._SWEPT
    assert not asks.is_open(p.me, asked[0]) and p.reached() == []


def _drop() -> None:
    """The owner's key list came before this host knew its owner or its own login, and went for other people's (#1538)."""
    ownerkeys._records.pop(ME, None)
    ownerkeys._dropped.add(ME)


@pytest.mark.parametrize("remembers", [True, False], ids=["with a memory of the keys", "without one"])
async def test_a_running_process_that_lost_the_key_list_keeps_a_checked_nobody(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        remembers: bool) -> None:
    clock = _clock(monkeypatch)
    p, now = start(), time.time()
    await p.replayed(now)
    await _set("nobody")
    await p.inbox.ensure_connected()
    _drop()
    if not remembers:
        for f in (tmp_path / "login").glob("owner_keys*"):
            f.unlink()
    assert trust.load().unread
    await _lasts(clock, foreignrecord.WAIT_SEC + 1)
    await p.dm(7, now + 1)
    await _settled()
    assert (await foreignrecord.current()).level == "nobody" and p.reached() == [] and not asked


async def test_a_running_process_keeps_a_checked_nobody_once_the_owner_s_key_list_ran_out(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.63 step 4, #1635: the owner's key list record runs out (`exp`) in a running process and no new one comes.
    A list this host no longer has is not one it never had, so the checked Nobody counts on, past the wait too."""
    clock, ahead = _clock(monkeypatch), _ahead(monkeypatch)
    p, now = start(), time.time()
    p.keys = (_keys(exp=int(now) + 600),)
    await p.replayed(now)
    await _set("nobody")
    await p.inbox.ensure_connected()
    await _counts("nobody")  # checked in this process before the list runs out
    ahead[0] = 601  # the record's `exp` passes on the host's own clock
    assert ownerkeys.info()["warning"].startswith("the newest key list record has run out")
    await p.dm(7, now + 4)
    await _settled()
    await _lasts(clock, foreignrecord.WAIT_SEC + 1)
    await p.dm(8, now + 5)
    await _settled()
    assert p.reached() == [] and not asked
    got = await foreignrecord.current()
    assert got.level == "nobody" and "run out" in got.why, got


async def test_a_newer_key_list_after_one_ran_out_makes_the_signed_nobody_count_again_at_once(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.63 step 4, #1635, the way back: the owner's list ran out in a running process and the checked Nobody
    held on; a newer record with a later `exp` comes, and the signed Nobody judges again with no wait, not in doubt."""
    clock, ahead = _clock(monkeypatch), _ahead(monkeypatch)
    p, now = start(), time.time()
    p.keys = (_keys(exp=int(now) + 600),)
    await p.replayed(now)
    raw = await _set("nobody")
    await p.inbox.ensure_connected()
    await _counts("nobody")  # checked in this process before the list runs out
    ahead[0] = 601  # the record's `exp` passes on the host's own clock
    await _lasts(clock, foreignrecord.WAIT_SEC + 1)
    held = await foreignrecord.current()
    assert held.level == "nobody" and "run out" in held.why, held
    # the login service's next record, a later `iat` and `exp`
    assert ownerkeys.offer(_rec(_entry(OWN), anchor=ME, iat=int(now) + 601), ME, 99)
    assert not trust.load().unread and "warning" not in ownerkeys.info()
    got = await foreignrecord.current()
    assert (got.level, got.why, got.wait, got.doubt, got.record) == ("nobody", "", False, False, raw), got
    await p.dm(7, now + 4)
    await _settled()
    assert p.reached() == [] and not asked


async def test_a_request_waits_until_attestation_key_list_and_trust_objects_are_all_read(
        start: Callable[[], Process], asked: list[str]) -> None:
    """After a crash whose old connection the NATS server still counts alive, all three went to the dead socket and
    come with the next credential, in any order: no step in between lets the request through."""
    p, now = start(), time.time()
    await p.replayed(now)
    raw = await _set()
    await p.end()
    p = start()
    await p.inbox.ensure_connected()
    post = await p.dm(7, now + 1)
    await _settled()
    assert p.reached() == [] and not asked
    await p.attested(now + 2, STRANGER, BOB)
    await p.attested(now + 2)
    await _settled()
    assert p.reached() == [] and not asked
    ownerkeys.offer(_keys()[1], ME, 99)
    await _settled()
    assert p.reached() == [] and not asked
    assert foreignrecord.offer(raw, sender=ME)
    follow.delivered(0, first=True)
    await until(lambda: bool(asked), what="the ask")
    await _settled()
    assert len(asked) == 1 and p.reached() == [] and p.kept(post).ask == asked[0]


@pytest.mark.parametrize("pinned, waits", [(ME, True), ("carol", False)], ids=["own login", "another person"])
async def test_a_fixed_pin_waits_for_the_key_list_of_the_own_login_only(
        start: Callable[[], Process], monkeypatch: pytest.MonkeyPatch, pinned: str, waits: bool) -> None:
    now = time.time()
    p, _raw_ = await _with_keys(start, now, ())
    pin = ownerpin.OwnerPin(pinned, "console.example", "https://console.example", (("ES256", b"k"),))
    monkeypatch.setattr(ownerpin, "given", lambda: ownerpin.Given(pin, source="CB_OWNER_PIN"))
    await p.attested(now + 3, owner=pinned)
    got = await foreignrecord.current()
    assert got.wait is waits and "key list is not read yet" in got.why
    await p.end()
    start()  # before the attestation nobody can say whose the pin is: the own login's note decides
    got = await foreignrecord.current()
    assert got.wait and "owner is not known yet" in got.why


async def test_a_host_that_pins_nobody_keeps_today_s_rule(start: Callable[[], Process], tmp_path: Path) -> None:
    """The memory of the owner's keys is gone, the note is still there: the host pins nobody until the key list came."""
    p = start()
    await p.replayed(time.time())
    await _set()
    await p.end()
    for f in (tmp_path / "login").glob("owner_keys*"):
        f.unlink()
    start()
    assert not trust.pinned() and not (await foreignrecord.current()).wait


async def test_the_own_login_s_note_makes_no_record_count(start: Callable[[], Process]) -> None:
    """The record itself came too, and it approves the requester's owner: without the attestation requests wait and
    nothing else, no level, no person, no number, no trusted human."""
    p, now = start(), time.time()
    await p.replayed(now)
    raw = await _set("approved", (BOB,))
    await p.end()
    p = start()
    ownerkeys.offer(_rec(_entry(OWN), anchor=ME, iat=int(now)), ME, 1)
    assert foreignrecord.offer(raw, sender=ME)
    follow.delivered(0, first=True)
    got = await foreignrecord.current()
    assert got.wait and (got.level, got.people, got.iat, got.record, got.sure) == (foreignrecord.AS_TODAY, (), 0, b"", False)
    assert await foreignrecord.stated() is None and trust.trusted() == {} and await p.port.trusted_humans() == {}
    await p.replayed(now + 1)
    assert (await foreignrecord.current()).people == (BOB,)


async def test_the_note_of_another_person_than_the_own_login_says_nothing(start: Callable[[], Process]) -> None:
    p = start()
    await p.replayed(time.time())
    await _set()
    await p.end()
    p = start()
    p.bus._owner = "carol"
    assert not (await foreignrecord.current()).wait


@pytest.mark.parametrize("comes", [True, False])
async def test_an_attestation_that_comes_or_ends_while_the_pins_are_read_is_no_gap(
        start: Callable[[], Process], monkeypatch: pytest.MonkeyPatch, comes: bool) -> None:
    """The pins read without the owner, who is there just after, or was there just before: still in doubt."""
    p, now = start(), time.time()
    await p.replayed(now)
    await _set()
    await p.end()
    start()
    owner = ["" if comes else ME]
    ownerkeys.bind(lambda: owner[0], lambda: ME)
    real = trust.load

    def load() -> trust.State:
        owner[0] = ""
        state = real()
        owner[0] = ME if comes else ""
        return state
    monkeypatch.setattr(trust, "load", load)
    assert (await foreignrecord.current()).wait


async def test_a_strangers_dm_kept_for_the_inbox_is_judged_like_a_live_one(
        start: Callable[[], Process], asked: list[str]) -> None:
    """RT-6.63 step 5, RT-6.36 step 7: with a record in force and its sender not approved, a DM that came before the inbox
    opened is held as one that comes after it: its text shown nowhere, one ask to the owner for the sender."""
    now = time.time()
    first = start()
    await first.replayed(now)
    raw = await _set("approved")
    p = start()
    await p.replayed(now, raw)
    early = await p.dm(5, now)
    await p.inbox.ensure_connected()
    await _settled()
    live = await p.dm(6, now + 1)
    await _settled()
    assert p.kept(early) is not None and p.kept(live) is not None
    assert p.reached() == [] and len(asked) == 1
    assert all(e.gated for e in p.inbox._waiting() if e.post.id in (early, live))
