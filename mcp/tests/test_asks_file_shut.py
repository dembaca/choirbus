"""RT-6.11: while the asks file cannot be read nobody knows whether an ask is open, lapsed, too old or needs a signature.
An answer handed over then approves nothing and says so, a no and a withdrawal arrive, and the ask lapses. The file is
never written then, since that would lose the other asks; an ask is not posted."""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_ask_queue import BOT, _ask, bus  # noqa: F401 — the fixture
from test_backlog_tried_again import _post
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ME
from test_two_people_marks import _reaction_body, _wired
from test_withdrawn_marks import _back_body, _comes

from choirbus import a2a, asklapse, asks, backlog, channel, homeaccess, lease, server, slim, takenback, trust
from choirbus.buserror import BusRuntimeError
from choirbus.natsbus import NatsBus

OTHER = "n1:home:78"


@contextlib.contextmanager
def _shut(uid: str, how: str = "mode 0") -> Iterator[None]:
    """The asks file cannot be read; afterwards it holds what it held, byte for byte."""
    path = asks._path(uid)
    was = path.read_bytes()
    if how == "mode 0":
        path.chmod(0)
    else:
        path.write_bytes(b"\xff\xfe" + was)
    now = b"" if how == "mode 0" else path.read_bytes()
    yield
    path.chmod(0o600)
    if how != "mode 0":
        assert path.read_bytes() == now
        path.write_bytes(was)
    assert path.read_bytes() == was


SHUT = pytest.mark.parametrize("how", ["mode 0", "no text"])


class Heard:
    def __init__(self, w: World, nats: NatsBus, path: Path) -> None:
        self.w, self.nats, self.path, self.number = w, nats, path, 0

    async def comes(self, seq: int, body: bytes, minutes: int = 9) -> None:
        self.number += 1
        await _comes(self.w, self.nats, seq, self.number, body, minutes)

    async def takes(self) -> list[Any]:
        return await self.w.inbox.take(timeout_sec=0.3)

    async def told(self) -> list[dict[str, Any]]:
        got = await self.w.items(timeout=0.2)
        await self.w.inbox.ack([e for e, _i in got])
        return [i for _e, i in got]


@pytest.fixture
async def heard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Heard]:
    path = tmp_path / "m.json"
    w, nats, _b = _wired(monkeypatch, path)
    monkeypatch.setattr(asklapse, "inbox", lambda: w.inbox)
    await w.inbox.ensure_connected()
    yield Heard(w, nats, path)
    await w.inbox.close()


def _counts(item: dict[str, Any]) -> bool:
    return item["from_trusted_human"] and not item.get("expired") and not item.get("not_approver")


# --- an answer handed over meanwhile ----------------------------------------------------------------

@SHUT
@pytest.mark.parametrize("why", ["nothing", "too old", "lapsed", "sent with a pin", "a pin"])
@pytest.mark.parametrize("kind", ["reaction", "reply"])
async def test_a_yes_approves_nothing(heard: Heard, monkeypatch: pytest.MonkeyPatch, how: str, why: str, kind: str) -> None:
    """Whatever the file would have said of its ask. The ask lapses once a reaction to it could not be kept."""
    asks.resolve(ME, ASK_ID)
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, at=time.time() - (90000 if why == "too old" else 3600),
             pinned=why == "sent with a pin")
    if why == "lapsed":
        assert asks.lapse(ME, ASK_ID, time.time())
        asks._lapsing.clear()
    if why == "a pin":
        monkeypatch.setattr(trust, "pinned", lambda: True)
    await heard.comes(60, _reaction_body(SEQ) if kind == "reaction" else _post(SEQ))
    await heard.comes(61, _post(mm="s"))
    events = await heard.takes()
    assert len(events) == 2
    with _shut(ME, how):
        items = await server._event_items(events)
        await heard.w.inbox.ack(events)
    (item,) = [i for e, i in zip(events, items, strict=True) if e.post.root_id]
    assert not _counts(item) and item["not_approver"] is True and "expired" not in item
    assert item["asks_unread_hint"] == channel.notification(item)["meta"]["asks_unread_hint"] == server.ASKS_UNREAD_HINT
    assert not server._ask_answer(events[0], item)
    (other,) = [i for e, i in zip(events, items, strict=True) if not e.post.root_id]
    assert "not_approver" not in other
    assert not asks._read_answered(ME) and not asks.last_words(ME, asks.COUNTED)
    assert asks.lapsed(ME, ASK_ID) is (kind == "reaction" or why == "lapsed")


async def test_a_file_that_is_not_there_holds_no_ask(heard: Heard) -> None:
    await heard.comes(60, _post(SEQ))
    events = await heard.takes()
    asks._path(ME).unlink()
    (item,) = await server._event_items(events)
    assert _counts(item) and "asks_unread_hint" not in item


@SHUT
@pytest.mark.parametrize(("body", "said"), [(_back_body(SEQ), "withdrawn"), (_reaction_body(SEQ, "-1"), "answer")])
async def test_a_no_and_a_withdrawal_arrive_and_the_ask_lapses(heard: Heard, how: str, body: bytes, said: str) -> None:
    """The yes the file still names holds no more; the agent is told so once, and nothing of it is read again."""
    await heard.comes(60, _reaction_body(SEQ))
    assert _counts((await heard.told())[0]) and asks._read_answered(ME) == {ASK_ID}
    await heard.comes(61, body)
    events = await heard.takes()
    with _shut(ME, how):
        (item,) = await server._event_items(events)
        await heard.w.inbox.ack(events)
    assert item[said] == ("no" if said == "answer" else True) and item["asks_unread_hint"]
    assert said == "answer" or item["withdrawn_hint"] == server.WITHDRAWN_HINT
    assert asks.lapsed(ME, ASK_ID) and not asks._read_answered(ME) and not asks.last_words(ME, asks.COUNTED)
    assert [i["kind"] for i in await heard.told()] == ["ask_lapsed"]
    assert backlog.load_marks(heard.path).seq == {"home": 60}, "the next process reads it again"


async def test_a_remark_lapses_nothing(heard: Heard) -> None:
    await heard.comes(60, _reaction_body(SEQ, "eyes"))
    events = await heard.takes()
    with _shut(ME):
        await server._event_items(events)
        await heard.w.inbox.ack(events)
    assert not asks.lapsed(ME, ASK_ID) and backlog.load_marks(heard.path).seq == {"home": 60}


async def test_an_answer_the_file_does_not_take_counts_for_nothing(heard: Heard, monkeypatch: pytest.MonkeyPatch) -> None:
    """It can be read, not written."""
    await heard.comes(60, _reaction_body(SEQ))
    events = await heard.takes()

    def full(*_a: Any) -> None:
        raise OSError(28, "no space")

    with monkeypatch.context() as m:
        m.setattr(asks.session_file, "write_private", full)
        (item,) = await server._event_items(events)
        await heard.w.inbox.ack(events)
    assert not _counts(item) and item["asks_unread_hint"] and asks.lapsed(ME, ASK_ID)


@SHUT
async def test_what_the_reads_say_of_an_answer(heard: Heard, how: str) -> None:
    """RT-6.11: an unsigned yes may need a signature, and the card of the ask shows no yes that counts."""
    yes = {"answer": "yes"}
    post = SimpleNamespace(user_id=ME, id=ASK_ID)
    assert not server._unsigned_approval(ME, ASK_ID, "reaction", yes) and not slim._over(post)  # type: ignore[arg-type]
    with _shut(ME, how):
        assert server._unsigned_approval(ME, ASK_ID, "reaction", yes)
        assert not server._unsigned_approval(ME, ASK_ID, "reaction", yes | {"signed": True})
        assert slim._over(post)  # type: ignore[arg-type]


# --- the file is never written then ------------------------------------------------------------------

WORD = asks.Word("yes", 5)
WRITERS: dict[str, Callable[[], Any]] = {
    "add": lambda: asks.add(ME, OTHER, "dembaca", OTHER, title="Another?"),
    "question_settled": lambda: asks.question_settled(ME, ASK_ID),
    "answered": lambda: asks.answered(ME, ASK_ID, chosen="yes"),
    "handed": lambda: asks.handed(ME, f"{ASK_ID}:u:+1", ASK_ID, "u", WORD),
    "enqueue": lambda: asks.enqueue(ME, "dembaca", {"need": "x?"}),
    "claim": lambda: asks.claim(ME, "q-1"),
    "counted": lambda: takenback.counted(ME, (ASK_ID, "u"), WORD, True),
    "standing": lambda: takenback.standing(ME, ASK_ID, "u"),
    "reopened": lambda: takenback.reopened(ME, ASK_ID),
    "_write": lambda: asks._write(ME, {OTHER: 1.0}, set()),
}
QUIET: dict[str, Callable[[], Any]] = {
    "resolve": lambda: asks.resolve(ME, ASK_ID), "lapse_told": lambda: asks.lapse_told(ME, ASK_ID),
    "lapse": lambda: asks.lapse(ME, ASK_ID, time.time()), "unclaim": lambda: asks.unclaim(ME, _entry()),
}


def _entry() -> dict[str, Any]:
    return {"target": "dembaca", "id": "q-1", "need": "x?", "at": time.time()}


@SHUT
@pytest.mark.parametrize("name", [*WRITERS, *QUIET])
def test_the_file_is_not_written_while_it_cannot_be_read(monkeypatch: pytest.MonkeyPatch, how: str, name: str) -> None:
    monkeypatch.setattr(asks, "_returned", {})
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, title="Merge?")
    with _shut(ME, how):
        if name in WRITERS:
            with pytest.raises(asks.Unread, match="the asks file cannot be read"):
                WRITERS[name]()
        else:
            assert not QUIET[name]()


@pytest.mark.parametrize("name", [n for n in WRITERS if n != "_write"])
@pytest.mark.parametrize("reads", [0, 1, 2, 3])
@pytest.mark.parametrize("once", [True, False])
def test_a_read_that_fails_on_the_way_loses_no_ask(monkeypatch: pytest.MonkeyPatch, name: str, reads: int,
                                                   once: bool) -> None:
    """One change is one read, so no later one makes up for it. After `reads` good ones, one fails or all do."""
    asks.add(ME, OTHER, "dembaca", OTHER, title="Another?")
    asks.add(ME, ASK_ID, "dembaca", ASK_ID, title="Merge?")
    real, path, left = asks._path, asks._path(ME), [reads]

    class Fades(type(path)):  # type: ignore[misc]
        def read_text(self, *a: object, **kw: object) -> str:
            left[0] -= 1
            if left[0] == -1 or (left[0] < 0 and not once):
                raise PermissionError(13, "no")
            return path.read_text()

    with monkeypatch.context() as m:
        m.setattr(asks, "_path", lambda uid: Fades(real(uid)))
        with contextlib.suppress(OSError):
            WRITERS[name]()
    assert {OTHER, ASK_ID} == set(asks.open_asks(ME)) and set(asks.titles(ME)) == {OTHER, ASK_ID}


def test_a_block_of_one_read_sees_what_it_wrote() -> None:
    with asks.one_read(ME):
        asks.add(ME, OTHER, "dembaca", OTHER)
        asks.add(ME, ASK_ID, "dembaca", ASK_ID)
    assert set(asks.open_asks(ME)) == {OTHER, ASK_ID}


def test_a_queued_ask_given_back_meanwhile_is_kept_by_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its next write puts it back into the file, in front; it is taken once."""
    monkeypatch.setattr(asks, "_returned", {})
    asks.add(ME, ASK_ID, "dembaca", ASK_ID)
    _, first = asks.enqueue(ME, "dembaca", {"need": "first?"})
    asks.enqueue(ME, "dembaca", {"need": "second?"})
    entry = asks.claim(ME, first)
    assert entry is not None
    with _shut(ME):
        asks.unclaim(ME, entry)
        assert [e["need"] for e in asks.queued(ME, "dembaca")] == ["first?"] and asks.queued(ME, "bob") == []
    assert [e["need"] for e in asks.queued(ME)] == ["first?", "second?"]
    asks.add(ME, OTHER, "dembaca", OTHER)
    assert not asks._returned and [e["need"] for e in asks.queued(ME)] == ["first?", "second?"]
    assert asks.claim(ME, first) and asks.claim(ME, first) is None


def test_the_home_that_goes_away_drops_only_what_it_could_take_out() -> None:
    asks.add(BOT, "a" * 26, "dembaca", "a" * 26)
    asks.enqueue(BOT, "dembaca", {"need": "x?"})
    real = asks.queued(BOT)
    with _shut(BOT), pytest.MonkeyPatch.context() as m:
        m.setattr(asks, "queued", lambda _uid: real)
        assert homeaccess.drop_waiting(BOT) == []
    assert [e["need"] for e in asks.queued(BOT)] == ["x?"]


# --- the tools ---------------------------------------------------------------------------------------

@SHUT
async def test_no_ask_is_posted_that_could_not_be_noted(bus: Any, how: str) -> None:  # noqa: F811
    first = await _ask(need="Merge #61?")
    with _shut(BOT, how):
        with pytest.raises(BusRuntimeError, match="was not posted"):
            await _ask(need="Archive #60?")
        assert len(bus.posted) == 1
    assert asks.open_asks(BOT) == [first["ask"]]


async def test_a_queued_ask_stays_queued_meanwhile(bus: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The file cannot be read any more once the entry is taken out of the queue."""
    first = await _ask(need="Merge #61?")
    await _ask(need="Archive #60?")
    asks.answered(BOT, first["ask"])
    route = server._ask_route
    was: list[bytes] = []

    async def shuts(*a: Any, **kw: Any) -> Any:
        was.append(asks._path(BOT).read_bytes())
        asks._path(BOT).chmod(0)
        return await route(*a, **kw)

    monkeypatch.setattr(server, "_ask_route", shuts)
    me = SimpleNamespace(id=BOT, username="agent-worker")
    with pytest.raises(BusRuntimeError):
        await server._post_queued(bus, me, "dembaca")
    asks._path(BOT).chmod(0o600)
    assert asks._path(BOT).read_bytes() == was[0] and len(bus.posted) == 1
    monkeypatch.setattr(server, "_ask_route", route)
    assert await server._post_queued(bus, me, "dembaca") and len(bus.posted) == 2
    assert asks.queued(BOT) == [] and await server._post_queued(bus, me, "dembaca") is None


async def test_an_ask_that_could_not_be_noted_after_all_is_marked_done(bus: Any,  # noqa: F811
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    post = bus.post

    async def shuts(*a: Any, **kw: Any) -> Any:
        got = await post(*a, **kw)
        asks._path(BOT).parent.mkdir(parents=True, exist_ok=True)
        asks._path(BOT).write_bytes(b"\xff")
        return got

    monkeypatch.setattr(bus, "post", shuts)
    with pytest.raises(BusRuntimeError, match="posted but could not be noted"):
        await _ask(need="Merge #61?")
    assert bus.reacted == [(bus.ids()[0], a2a.done_reaction())] and asks._path(BOT).read_bytes() == b"\xff"


@SHUT
async def test_resolve_ask_closes_nothing_meanwhile(bus: Any, how: str) -> None:  # noqa: F811
    first = await _ask(need="Merge #61?")
    queued = await _ask(need="Archive #60?")
    with _shut(BOT, how):
        for pid in (first["ask"], queued["id"]):
            out = json.loads(await server.resolve_ask(pid))
            assert "cannot be read" in json.dumps(out) and "was_open" not in out
    assert bus.reacted == [] and asks.is_open(BOT, first["ask"]) and len(asks.queued(BOT)) == 1


# --- bus_info ----------------------------------------------------------------------------------------

@SHUT
async def test_bus_info_says_so_while_it_lasts(heard: Heard, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """One line, the same whatever the reason."""
    monkeypatch.setattr(lease, "_nats_source", heard.w.port)
    assert lease.backlog_notes() == []
    with _shut(ME, how):
        assert lease.backlog_notes() == [lease.ASKS_UNREAD_NOTE]
    assert lease.backlog_notes() == []
    assert "cannot be read" in lease.ASKS_UNREAD_NOTE and "ask_human is refused" in lease.ASKS_UNREAD_NOTE


def test_bus_info_says_nothing_of_a_file_that_is_not_there(heard: Heard, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "_nats_source", heard.w.port)
    asks._path(ME).unlink()
    assert lease.backlog_notes() == []
