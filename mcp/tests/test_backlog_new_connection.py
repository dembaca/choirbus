"""RT-6.65 step 4: a connection lost before the verdict. The backlog counts as read only once the new connection's
consumer says so, no verdict falls in between, and in a backlog that is not whole an answer from before the loss does
not count.

The rule alone (`backlog`), then a real nats-server (CB_TEST_NATS=1) with the stand-ins of test_backlog_after_name.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_backlog_after_name import TICKS, Off, off  # noqa: F401 — the session held before its name, a fixture
from test_leave_rejoin_live import HOME, Spec, world  # noqa: F401
from test_lost_posts import _drop, _person
from test_natsbus import until
from test_renewal_drain import _renew
from test_two_people_marks import _wired

from choirbus import asks, backlog, nats_port, natsbus, server
from choirbus.backlog import ANSWER, OTHER, POST, REACTION, UNREACTION, Backlog, Item

ASK, START = 40, 1000.0
YES, NO, ONE, TWO = "+1", "-1", "one", "two"
LATE = START + 100 + backlog.SETTLE_SEC


def _item(seq: int, emoji: str = YES, kind: str = REACTION, target: int = ASK) -> Item:
    return Item(seq, "dembaca", kind, target, emoji, at=START + seq - ASK)


class Bus:
    """The bus's part around one Backlog: its logins, the record's `cut` and the deliveries."""

    def __init__(self, path: Path, cut: bool = True) -> None:
        self.b, self.cut = Backlog(path / "m.json", {"home": [ASK]}, now=START), cut
        self.b.offset, self.number = 0.0, 0

    def login(self, at: float, first: int = 1) -> None:
        cuts = self.b.next_cuts(at)
        self.b.logged_in(at)
        if self.cut:
            self.b.cut = (cuts, frozenset())
        self.number = first - 1

    def comes(self, item: Item, pending: int = 0) -> None:
        self.number += 1
        self.b.delivered("home", self.number)
        self.b.add("home", item, pending)

    def due(self, at: float) -> list[Item] | None:
        """What the verdict hands on, None without one."""
        got = self.b.due(at, ready=True)
        return got[0][1] if got else None


@pytest.fixture
def bus(tmp_path: Path) -> Bus:
    b = Bus(tmp_path)
    b.login(START)
    return b


def _seqs(items: list[Item] | None) -> list[int] | None:
    return None if items is None else [i.seq for i in items]


LAST = pytest.mark.parametrize("last", [_item(42, kind=UNREACTION), _item(42, NO), _item(42, "no", ANSWER)],
                               ids=["taken back", "no", "a no in the console"])


@LAST
def test_the_new_connections_consumer_says_when_the_backlog_is_read(bus: Bus, last: Item) -> None:
    bus.comes(_item(41))
    bus.login(START + 100)
    assert bus.due(START + 101) is None, "read by the connection before alone"
    bus.comes(_item(41), pending=1)
    assert bus.due(START + 102) is None
    bus.comes(last)
    assert _seqs(bus.due(START + 103)) == [42]


def test_no_verdict_falls_without_a_connection(bus: Bus) -> None:
    bus.comes(_item(41))
    bus.b.lost()
    assert bus.due(START + 1) is None and bus.due(LATE) is None
    bus.login(START + 100)
    bus.comes(_item(41))
    assert _seqs(bus.due(START + 101)) == [41], "read again whole: it counts"


@LAST
@pytest.mark.parametrize("comes", [True, False])
def test_an_answer_from_before_the_loss_does_not_count_where_the_backlog_is_not_whole(bus: Bus, last: Item,
                                                                                     comes: bool) -> None:
    """The new consumer's first delivery was not its number 1."""
    bus.comes(_item(41))
    bus.login(START + 100, first=2 if comes else 3)
    if comes:
        bus.comes(last, pending=1)
    bus.comes(_item(43, "", POST, 0))
    assert bus.due(START + 101) is None
    assert _seqs(bus.due(LATE)) == ([42, 43] if comes else [43])


def test_a_changed_choice_does_not_count_either(bus: Bus) -> None:
    bus.comes(_item(41, ONE))
    bus.login(START + 100, first=2)
    bus.comes(_item(42, TWO))
    assert _seqs(bus.due(LATE)) == [42]


def _unsure(items: list[Item]) -> list[int]:
    """The dropped answers which lapse their ask where the agent holds an earlier one (test_answer_unsure)."""
    return [i.seq for i in items if i.unsure]


@pytest.mark.parametrize("emoji", [ONE, NO])
def test_a_no_that_ends_an_answer_goes_on_and_a_choice_that_replaces_it_does_not(tmp_path: Path, emoji: str) -> None:
    """The process before handed on the answer at 41, the one at 42 comes after it."""
    backlog.save_marks(tmp_path / "m.json", backlog.Marks({"home": 41}, START - 5, True))
    bus = Bus(tmp_path)
    bus.login(START)
    bus.comes(Item(41, "dembaca", REACTION, ASK, TWO if emoji == ONE else YES, at=START - 10), pending=1)
    bus.comes(_item(42, emoji))
    bus.login(START + 100, first=3)
    [(_ch, keep, dropped)] = bus.b.due(LATE, ready=True)
    assert (_seqs(keep), _unsure(dropped)) == (([], [42]) if emoji == ONE else ([42], []))


@pytest.mark.parametrize(("heard", "then"), [
    ([_item(41, TWO), _item(42, TWO, UNREACTION)], []),
    ([_item(41, TWO), _item(42, NO)], []),
    ([_item(41, TWO), _item(42, NO), _item(43, NO, UNREACTION)], []),
    ([_item(41, TWO)], [_item(42, TWO, UNREACTION)]),
    ([_item(41, TWO)], [_item(42, NO)]),
], ids=["taken back", "a no", "a no taken back", "taken back since", "a no since"])
def test_a_choice_lapses_where_the_agent_holds_none_any_more(tmp_path: Path, heard: list[Item],
                                                             then: list[Item]) -> None:
    """What ends a choice goes on, the one after it does not."""
    backlog.save_marks(tmp_path / "m.json", backlog.Marks({"home": heard[-1].seq}, START - 5, True))
    bus = Bus(tmp_path)
    bus.login(START)
    for i in [*(replace(h, at=START - 10) for h in heard), *then, _item(44, ONE)]:
        bus.comes(i, pending=44 - i.seq)
    bus.login(START + 100, first=3)
    assert _seqs(bus.due(LATE)) == [i.seq for i in then]


@pytest.mark.parametrize(("handed", "then", "keeps"), [
    ([_item(41, ONE)], [_item(42, TWO)], []),
    ([_item(41, YES)], [_item(42, TWO)], []),
    ([_item(41, ONE)], [_item(42, YES)], []),
    ([_item(41, ONE)], [_item(42, NO), _item(43, TWO)], [42]),
    ([_item(41, ONE)], [_item(42, ONE, UNREACTION), _item(43, TWO)], [42]),
    ([_item(41, ONE), _item(42, NO)], [_item(43, TWO)], []),
    ([_item(41, ONE), _item(42, ONE, UNREACTION)], [_item(43, TWO)], []),
    ([_item(41, "eyes")], [_item(42, TWO)], []),
], ids=["a choice", "a yes", "a yes after it", "a no since", "taken back since", "a no", "taken back", "a remark"])
@pytest.mark.parametrize("whole", [True, False])
def test_no_answer_that_comes_after_the_verdict_and_is_not_sure_goes_on(tmp_path: Path, whole: bool, handed: list[Item],
                                                                        then: list[Item], keeps: list[int]) -> None:
    """The connection is lost while the channel's verdict is handed on; what comes then (`more`) is not sure."""
    bus = Bus(tmp_path, cut=whole)
    bus.login(START)
    for i in handed:
        bus.comes(i)
    assert bus.due(START + (5 if whole else backlog.SETTLE_SEC)) is not None
    bus.login(START + 100)
    for i in then:
        bus.comes(i, pending=1)
    keep, dropped = bus.b.more("home")
    assert _seqs(keep) == keeps and _unsure(dropped) == [then[-1].seq]


def test_nor_does_one_after_what_came_while_it_was_handed_on(bus: Bus) -> None:
    bus.comes(_item(41, "", POST))
    assert _seqs(bus.due(START + 5)) == [41]
    bus.comes(_item(42, ONE))
    assert _seqs(bus.b.more("home")[0]) == [42]
    bus.b.lost()
    bus.comes(_item(43, TWO), pending=1)
    keep, dropped = bus.b.more("home")
    assert _seqs(keep) == [] and _unsure(dropped) == [43]


@pytest.mark.parametrize("since", [[], [_item(42, NO)], [_item(42, ONE, UNREACTION)]],
                         ids=["held", "a no since", "taken back since"])
def test_what_the_process_before_handed_on_is_not_handed_on_again(tmp_path: Path, since: list[Item]) -> None:
    """Nor does it lapse its ask: only what comes after it is not sure. A no since was handed on by nobody."""
    backlog.save_marks(tmp_path / "m.json", backlog.Marks({"home": 41}, START - 5, True))
    bus = Bus(tmp_path)
    bus.login(START)
    for i in [_item(41, ONE), *since]:
        bus.comes(replace(i, at=START - 10), pending=1)
    [(_ch, keep, dropped)] = bus.b.due(START + backlog.SETTLE_SEC, ready=True)
    assert keep == [i for i in keep if i.no] and _seqs(keep) == [i.seq for i in since if i.emoji == NO]
    assert _unsure(dropped) == []
    bus.comes(_item(43, TWO), pending=1)
    keep, dropped = bus.b.more("home")
    assert keep == [] and _unsure(dropped) == [43]


def _steps(emojis: tuple[str, ...], most: int) -> list[tuple[tuple[str, str], ...]]:
    """Every order in which a person gives these answers and takes them back, up to `most` steps."""
    out: list[tuple[tuple[str, str], ...]] = []
    for steps in (s for n in range(1, most + 1) for s in product(product(emojis, (REACTION, UNREACTION)), repeat=n)):
        there: set[str] = set()
        for emoji, kind in steps:
            if (emoji in there) is (kind == REACTION):
                break
            there ^= {emoji}
        else:
            out.append(steps)
    return out


@pytest.mark.parametrize("steps", _steps((YES, NO, TWO), 4), ids=lambda s: ",".join(f"{k[:2]} {e}" for e, k in s))
def test_the_same_noes_go_on_from_a_whole_backlog_and_from_one_that_is_not(
        tmp_path: Path, steps: tuple[tuple[str, str], ...]) -> None:
    """The agent holds no answer; 👎 and 2️⃣ are the ask's noes."""
    def noes(whole: bool) -> list[int]:
        bus = Bus(tmp_path / str(whole), cut=whole)
        bus.b.is_no, bus.b.agent_has = lambda _ch, i: i.emoji in (NO, TWO), lambda _ch, _i: False
        bus.login(START)
        for n, (emoji, kind) in enumerate(steps):
            bus.comes(replace(_item(41 + n, emoji, kind), at=START - 10), pending=len(steps) - n - 1)
        [(_ch, keep, _dropped)] = bus.b.due(START + backlog.SETTLE_SEC, ready=True)
        assert bus.b.whole is whole
        return [i.seq for i in keep if i.kind == REACTION and i.emoji in (NO, TWO)]
    assert noes(whole=False) == noes(whole=True)


@pytest.mark.parametrize("whole", [True, False])
def test_a_choice_taken_for_a_no_once_is_asked_about_only_where_it_is_not_sure(tmp_path: Path, whole: bool) -> None:
    """The verdict takes it for the ask's no, the connection is lost, and by the next one the asks file says otherwise."""
    bus = Bus(tmp_path, cut=False)
    bus.b.is_no = lambda _ch, _i: True
    bus.login(START)
    bus.comes(_item(41, TWO), pending=1)
    [(ch, keep, _dropped)] = bus.b.due(START + backlog.SETTLE_SEC, ready=True)
    assert _seqs(keep) == [41] and not bus.b.no_more(ch, keep[0])
    bus.b.lost()
    bus.b.again(ch, keep)
    bus.cut = whole
    bus.login(START + 100)
    bus.comes(_item(41, TWO), pending=0 if whole else 1)
    [(ch, keep, _dropped)] = bus.b.due(LATE, ready=True)
    bus.b.is_no = lambda _ch, _i: False
    assert _seqs(keep) == [41] and bus.b.no_more(ch, keep[0]) is not whole


def test_a_no_read_back_on_no_open_ask_does_not_go_on(tmp_path: Path) -> None:
    bus = Bus(tmp_path)
    bus.login(START)
    bus.comes(replace(_item(41, NO, target=39), at=START - 10), pending=1)
    [(_ch, keep, _dropped)] = bus.b.due(START + backlog.SETTLE_SEC, ready=True)
    assert keep == []


@pytest.mark.parametrize(("lost", "marked"), [(False, []), (True, [43])], ids=["whole", "a connection lost since"])
def test_taking_back_a_replaced_answer_after_a_whole_verdict_ends_nothing(bus: Bus, lost: bool,
                                                                          marked: list[int]) -> None:
    """The replaced one arrived and was dropped by the verdict: the withdrawal misses nothing."""
    bus.comes(_item(41, ONE))
    bus.comes(_item(42, "three"))
    assert _seqs(bus.due(START + 5)) == [42]
    if lost:
        bus.b.lost()
    bus.comes(_item(43, ONE, UNREACTION))
    keep, _dropped = bus.b.more("home")
    assert _seqs(keep) == [43] and [i.seq for i in keep if i.unsure] == marked


def test_an_answer_before_one_that_is_sure_does_not_lapse_its_ask(bus: Bus) -> None:
    """Of one person: their last word goes on. Another's is their own."""
    bus.comes(_item(41, ONE))
    bus.comes(replace(_item(42, ONE), anchor="bob"))
    bus.login(START + 100, first=3)
    bus.comes(_item(43, TWO))
    [(_ch, keep, dropped)] = bus.b.due(LATE, ready=True)
    assert _seqs(keep) == [43] and _unsure(dropped) == [42]


def test_an_answer_that_lapsed_with_the_verdict_is_not_held(bus: Bus) -> None:
    bus.comes(_item(41, ONE), pending=1)
    assert _seqs(bus.due(START + backlog.SETTLE_SEC)) == []
    bus.comes(_item(42, TWO), pending=1)
    assert _seqs(bus.b.more("home")[0]) == []


def test_a_keycap_that_is_the_asks_no_goes_on(bus: Bus) -> None:
    bus.b.is_no = lambda ch, i: (ch, i.emoji) == ("home", TWO)
    bus.comes(_item(41, ONE), pending=1)
    bus.comes(_item(42, TWO), pending=1)
    assert _seqs(bus.due(START + backlog.SETTLE_SEC)) == [42]


def test_an_answer_is_doubtful_while_the_consumer_has_more_to_deliver(bus: Bus) -> None:
    bus.comes(_item(41), pending=1)
    assert _seqs(bus.due(START + backlog.SETTLE_SEC)) == []


def test_an_answer_right_after_a_normal_start_counts_without_a_cut(tmp_path: Path) -> None:
    """A login service before 0.133.0 sends no `cut`: the backlog is never known to be whole."""
    bus = Bus(tmp_path, cut=False)
    bus.login(START)
    bus.comes(_item(41))
    assert bus.due(START + 5) is None
    assert _seqs(bus.due(START + backlog.SETTLE_SEC)) == [41]


def test_a_reply_from_before_the_loss_goes_on_as_read_back(bus: Bus) -> None:
    """Its words are the agent's to judge, in the thread; a post on no thread and a verdict stay live."""
    bus.comes(_item(41, "", POST))
    bus.comes(_item(42, "", POST, 0))
    bus.comes(_item(43, "", OTHER, 0))
    bus.login(START + 100, first=4)
    got = bus.due(LATE)
    assert got is not None and [(i.seq, i.live) for i in got] == [(41, False), (42, True), (43, True)]


@pytest.mark.parametrize("ends", ["closed", "a login that breaks off"])
async def test_the_backlog_waits_as_soon_as_the_connection_ends(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                ends: str) -> None:
    """Not only from the next login on: what is held then is from before the loss."""
    w, bus, b = _wired(monkeypatch, tmp_path / "m.json", {"home": [ASK]})
    b.logged_in(time.time() - backlog.SETTLE_SEC - 5)
    b.add("home", replace(_item(41), at=time.time()), 0)
    try:
        if ends == "closed":
            await bus._close_old()
        else:
            nc = SimpleNamespace(client_ip=None, subscribe=_refused, close=_nothing, is_closed=True)

            async def connected(*_a: Any) -> Any:
                return nc

            monkeypatch.setattr(natsbus, "connect_in_order", connected)
            monkeypatch.setattr(bus, "_watch_read_loop", lambda _nc: None)
            with pytest.raises(TimeoutError):
                await bus._open()
        assert b.due(time.time() + backlog.SETTLE_SEC, ready=True) == []
        assert b._chans["home"].broke == {41}
    finally:
        await w.inbox.close()


async def _refused(*_a: Any, **_kw: Any) -> None:
    raise TimeoutError


async def _nothing() -> None:
    return None


# --- a real nats-server ------------------------------------------------------------------------------

PAUSE = 2.0  # the stand-in's: the login service's is 15 s for the people's
LATE_SEC = 15.0  # how much longer a test waits for an answer that must come


def _paused(off: Off, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The login service makes the people's consumer paused after a loss (pausedIfBound)."""
    real: Callable[[], list[Spec]] = off.w.auth._specs

    def specs() -> list[Spec]:
        out, until_ = real(), time.time() + PAUSE
        out[0][2]["pause_until"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(until_ + 1))
        return out

    monkeypatch.setattr(off.w.auth, "_specs", specs)


def _elsewhere(off: Off, monkeypatch: pytest.MonkeyPatch, count: int) -> None:  # noqa: F811
    """The new consumer's first `count` deliveries go to a connection the host reads no more."""
    real: Callable[[int], Awaitable[None]] = off.w.auth.at_login
    seen: list[Any] = []

    async def gone(msg: Any) -> None:
        seen.append(msg)

    async def at_login(call: int) -> None:
        sub = await off.w.rig.admin.subscribe(f"deliver.{off.w.me}.hu.{HOME}", cb=gone)
        await off.w.rig.admin.flush()
        await real(call)
        await until(lambda: len(seen) >= count, what="the deliveries")
        await sub.unsubscribe()
        await off.w.rig.admin.flush()

    monkeypatch.setattr(off.w.rig.logins["alice"], "hook", at_login)


async def _takes_back(off: Off, how: str) -> None:  # noqa: F811
    word = {"kind": "unreaction", "emoji": YES} if how == "taken back" else {"kind": "reaction", "emoji": NO}
    await _person(off.w.rig, HOME, {"mm": "a" * 26, "ref": off.ask} | word)


async def _reconnected(off: Off, how: str) -> None:  # noqa: F811
    """The connection is lost, the person's later word falls into the gap, a new connection is up."""
    bus = off.w.port._bus
    assert bus is not None
    first = bus._nc
    await _drop(bus)
    await _takes_back(off, how)
    await until(lambda: bus._nc not in (None, first) and bus._connected, timeout=10, what="a new connection")


async def _said(off: Off, seconds: float, hears: int = 0) -> list[Any]:  # noqa: F811
    """The answers the agent gets once the session has its name, within `seconds`; `hears` of them are waited for longer,
    so a slow machine is no lost answer."""
    off.named.set()
    await off.w.up()
    end, got = time.monotonic() + seconds, []
    while (left := end + (LATE_SEC if len(got) < hears else 0) - time.monotonic()) > 0:
        items = json.loads(await server.wait_for_events(timeout_sec=left))
        got += [i.get("answer") for i in items if i.get("kind") == "reaction" and not i.get("withdrawn")]
    return got


HOW = pytest.mark.parametrize(("how", "hears"), [("taken back", []), ("no", ["no"])])


@HOW
async def test_the_later_word_from_the_gap_is_read_before_the_verdict(off: Off, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                                      how: str, hears: list[str]) -> None:
    await off.logged_in()
    await off.says("chat")
    await asyncio.sleep(0.3)
    _paused(off, monkeypatch)
    await _reconnected(off, how)
    assert await _said(off, PAUSE + 3, len(hears)) == hears


async def _breaks_off(bus: Any) -> None:
    """The connection is lost, and the next login ends after its consumers delivered."""
    real = bus._sync

    async def sync(*_a: Any, **_k: Any) -> None:
        bus._sync = real
        await asyncio.sleep(0.3)
        raise TimeoutError

    bus._sync = sync
    await _drop(bus)


@pytest.mark.parametrize("goes", [_drop, _renew, _breaks_off], ids=["lost", "renewed", "a login that breaks off"])
async def test_the_name_brings_no_verdict_while_no_connection_is_up(
        off: Off, monkeypatch: pytest.MonkeyPatch, goes: Callable[[Any], Awaitable[None] | None]) -> None:  # noqa: F811
    await off.logged_in()
    await off.says("chat")
    await asyncio.sleep(0.3)
    bus, up = off.w.port._bus, asyncio.Event()
    assert bus is not None and bus.backlog is not None
    real, reached = off.w.auth.at_login, asyncio.Event()

    async def at_login(call: int) -> None:
        if bus._sync is sync:
            reached.set()
            await up.wait()
        await real(call)

    sync = bus._sync
    monkeypatch.setattr(off.w.rig.logins["alice"], "hook", at_login)
    if (gone := goes(bus)) is not None:
        await gone
    await asyncio.wait_for(reached.wait(), 10)
    bus.asks_known.set()  # type: ignore[union-attr]
    await asyncio.sleep(TICKS)
    assert not bus.backlog.settled.is_set()
    await _takes_back(off, "taken back")
    up.set()
    assert await _said(off, 3) == []


async def test_no_verdict_falls_on_a_connection_given_up(off: Off, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The new connection is made only after a wait (`natsbus.FLUSH_RECONNECT_SEC`)."""
    await off.logged_in()
    await off.says("chat")
    await asyncio.sleep(0.3)
    bus = off.w.port._bus
    assert bus is not None and bus.backlog is not None and bus._nc is not None
    monkeypatch.setattr(natsbus, "FLUSH_RECONNECT_SEC", TICKS + 1)
    bus._last_flush_reconnect = time.monotonic()
    bus._give_up(bus._nc)
    bus.asks_known.set()  # type: ignore[union-attr]
    await asyncio.sleep(TICKS)
    assert not bus.backlog.settled.is_set()
    await _takes_back(off, "taken back")
    assert await _said(off, 4) == []


@pytest.mark.parametrize("how", ["taken back", "no"])
async def test_a_backlog_whose_beginning_went_elsewhere_hands_on_no_answer_from_before(
        off: Off, monkeypatch: pytest.MonkeyPatch, how: str) -> None:  # noqa: F811
    monkeypatch.setattr(backlog, "SETTLE_SEC", 2.0)
    await off.logged_in()
    await off.says("chat")
    await asyncio.sleep(0.3)
    _elsewhere(off, monkeypatch, 2)
    await _reconnected(off, how)
    await _person(off.w.rig, HOME, {"kind": "post", "mm": "p" * 26, "text": f"@{off.w.me} hello"})
    assert await _said(off, 5) == []


async def test_a_choice_that_would_replace_one_heard_before_the_start_lapses_the_ask(
        off: Off, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The process before handed on the third answer; the backlog's beginning went elsewhere."""
    monkeypatch.setattr(backlog, "SETTLE_SEC", 2.0)
    me, ask, person = off.w.me, nats_port.post_id(HOME, off.ask), nats_port.person_id("dembaca")
    asks.add(me, ask, "dembaca", ask, title="Which?", answers=["wait", "stop", "delete it"], kind="question",
             at=time.time() - 60)
    asks.handed(me, asks.seen_key(ask, person, "three"), ask, person, asks.word_of("three", int(time.time()) * 1000))
    await off.logged_in()
    await _person(off.w.rig, HOME, {"kind": "reaction", "mm": "a" * 26, "emoji": ONE, "ref": off.ask})
    await asyncio.sleep(0.3)
    _elsewhere(off, monkeypatch, 1)
    bus = off.w.port._bus
    assert bus is not None and bus.backlog is not None
    first = bus._nc
    await _drop(bus)
    await until(lambda: bus._nc not in (None, first) and bus._connected, timeout=10, what="a new connection")
    await _person(off.w.rig, HOME, {"kind": "post", "mm": "p" * 26, "text": f"@{off.w.me} hello"})
    assert await _said(off, 5) == []
    assert asks.lapsed(me, ask) and ask not in asks.chosen_answers(me)
