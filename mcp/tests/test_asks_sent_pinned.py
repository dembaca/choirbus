"""RT-6.52 step 8, RT-6.11 step 2 (#1397): an ask that went out while the host pinned keys keeps that in
the asks file (`PINNED`): an unsigned yes approves nothing after the pin is gone, also after a restart;
a no still counts. And the file between this release and older hosts (older_hosts.py)."""
from __future__ import annotations

import json
import time
from types import ModuleType
from typing import Any

import pytest
from older_hosts import SRC, check_proven, older, reader_digest
from test_ask_human import ASK, BOT, _Client

from choirbus import askhint, asks, ownerkeys, server, session_file, trust

YES = {"answer": "yes"}
PINNED = trust.State(True, (), problem="the owner's key list is not read yet")


@pytest.fixture()
def pin(monkeypatch: pytest.MonkeyPatch) -> list[trust.State]:
    """The host's pin state, to change at will."""
    state = [PINNED]
    monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: state[0])
    return state


def _refused(kind: str, item: dict[str, Any], uid: str = "bot1", root: str = "ask1") -> bool:
    return server._unsigned_approval(uid, root, kind, item)


def test_an_ask_sent_while_pinned_takes_no_unsigned_yes_after_the_pin_is_gone(pin: list[trust.State]) -> None:
    asks.add("bot1", "ask1", "alice", "ask1")
    asks.add("bot1", "q1", "alice", "q1", kind="question")
    pin[0] = trust.UNPINNED                                       # each read is the file's: as after a restart
    assert "PINNED=ask1" in asks._path("bot1").read_text().splitlines()
    assert _refused("reaction", YES) and _refused("reaction", {"choice": 1}) and _refused("post", {})
    assert not _refused("reaction", {"answer": "no"}) and not _refused("reaction", {})
    assert not _refused("post", {}, root="q1")                    # a question is no approval
    assert asks.held_asks("bot1") == {"ask1": True}               # open here, whatever the chat shows
    asks.add("bot1", "ask2", "alice", "ask2")                   # a new one goes by names
    assert not _refused("reaction", YES, root="ask2") and _refused("reaction", YES)
    assert asks.held_asks("bot1") == {"ask1": True}
    asks.resolve("bot1", "ask1")
    assert "PINNED=ask1" not in asks._path("bot1").read_text() and asks.held_asks("bot1") == {}


def test_go_and_no_go_a_no_still_refuses_the_ask(pin: list[trust.State]) -> None:
    asks.add("bot1", "ask1", "alice", "ask1", answers=["go", "no-go"])
    pin[0] = trust.UNPINNED
    assert not _refused("reaction", {"answer": "no", "chosen": "no-go"})
    assert _refused("reaction", {"answer": "yes", "chosen": "go"})


def test_a_thread_with_one_such_ask_takes_no_unsigned_reply(pin: list[trust.State]) -> None:
    """Asks before 0.56.0 may share a thread: a reply there does not say which one it answers."""
    asks.add("bot1", "ask1", "alice", "root")
    pin[0] = trust.UNPINNED
    asks.add("bot1", "ask2", "alice", "root")
    assert _refused("post", {}, root="root") and not _refused("reaction", YES, root="ask2")


def test_the_mark_is_kept_for_every_open_ask_not_for_the_newest_fifty(pin: list[trust.State]) -> None:
    asks.add("bot1", "ask1", "alice", "ask1", title="the first", card={"decision": "go"})
    pin[0] = trust.UNPINNED
    for i in range(asks.TITLES + 5):
        asks.add("bot1", f"later{i}", "alice", f"later{i}", title=f"later {i}", card={"decision": "go"})
    assert "ask1" in asks.titles("bot1") and _refused("reaction", YES)


def test_an_ask_sent_before_the_host_pinned_is_judged_by_the_pin_now(pin: list[trust.State]) -> None:
    pin[0] = trust.UNPINNED
    asks.add("bot1", "ask1", "alice", "ask1")
    assert not _refused("reaction", YES) and asks.held_asks("bot1") == {}
    pin[0] = PINNED
    assert _refused("reaction", YES) and asks.held_asks("bot1") == {"ask1": True}


def test_the_agent_is_told_to_ask_anew_and_nobody_to_sign(pin: list[trust.State]) -> None:
    """The pin is gone, so no signature can be checked: no note on the console's card, no passkey named."""
    asks.add("bot1", ASK, "alice", ASK)
    pin[0] = trust.UNPINNED
    askhint.BOOK.clear()
    item: dict[str, Any] = {"kind": "reaction", "answer": "yes", "emoji": "+1"}
    server._mark_unsigned("bot1", ASK, server.gate.TRUSTED, "reaction", item)
    assert item["not_approver"] is True and "unsigned" not in item  # `unsigned`: keep the ask open to sign it
    assert item["unsigned_hint"] == server.WAS_PINNED_HINT and "ask anew" in item["unsigned_hint"]
    assert askhint.BOOK.items() == []


@pytest.mark.asyncio
async def test_ask_human_notes_the_pin_as_the_ask_goes_out(pin: list[trust.State], monkeypatch: pytest.MonkeyPatch) -> None:
    """The pin goes while the post is on its way: the ask went out pinned."""
    c = _Client()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    real = c.post

    async def post(*a: Any, **kw: Any) -> Any:
        out = await real(*a, **kw)
        pin[0] = trust.UNPINNED
        return out

    monkeypatch.setattr(c, "post", post)
    assert json.loads(await server.ask_human(need="Merge #61?"))["ask"] == ASK
    assert not trust.pinned() and _refused("reaction", YES, BOT, ASK)


# --- the file and older hosts ------------------------------------------------------------------

def test_a_file_of_an_older_host_names_no_pin_and_reads_as_before(pin: list[trust.State]) -> None:
    session_file.write_private(asks._path("bot1"), f"ASK=ask1 {int(time.time())} alice ask1\nANSWERED=ask0\n"
                                                   "TITLE=ask1 Merge?\n")
    assert _refused("reaction", YES)                               # pinned now: refused as before
    pin[0] = trust.UNPINNED
    assert not _refused("reaction", YES) and asks.open_asks("bot1") == ["ask1"]


TEST = "mcp/tests/test_asks_sent_pinned.py"
TODAY = {"asks": asks}
READERS = ("open_asks", "waiting", "titles", "is_open")
# RT-6.65 step 1: `waiting` takes the asks from `open_to_people`; the file is the same, the tags pass again; RT-6.11:
# a lapsed ask waits for no one, its mark is a SEEN line, which every tag reads and keeps: they pass again
# RT-6.11 (0.134.0): a change to the file reads it once and never writes what it could not read; no line of it changed
# RT-6.68 (#208) merged with the answers chain, `waiting` leaves the server's ask for `/clear` out: the tags pass
PROVEN = {"asks.py open_asks+waiting+titles+is_open": "3ecbe0aa04853f592121c1d1872f7683586a736df69fd85edca33dc9d24fd9fa"}


def _digests() -> dict[str, str]:
    return {f"asks.py {'+'.join(READERS)}": reader_digest(SRC, "asks", READERS)}


@pytest.mark.parametrize("tag", ["today", "v0.112.0", "v0.117.0"])
def test_an_older_host_reads_a_file_with_the_mark_as_one_without(
        tag: str, pin: list[trust.State], monkeypatch: pytest.MonkeyPatch) -> None:
    """An older host skips the line: the same open asks, waits and titles. It cannot keep what it does not
    know: a file it writes itself loses the mark (a host that went back to an older release)."""
    asks.add("bot1", "ask1", "alice", "ask1", title="Merge?")
    text = asks._path("bot1").read_text()
    assert "PINNED=ask1" in text
    mods: dict[str, ModuleType] = dict(TODAY)
    from_tag = False
    if tag != "today":
        mods, from_tag = older(tag, TODAY, PROVEN, _digests, monkeypatch, TEST)
    old = mods["asks"]
    got = (old.open_asks("bot1"), old.waiting("bot1"), old.titles("bot1"), old.is_open("bot1", "ask1"))
    session_file.write_private(asks._path("bot1"), "".join(
        line + "\n" for line in text.splitlines() if not line.startswith("PINNED=")))
    assert got == (old.open_asks("bot1"), old.waiting("bot1"), old.titles("bot1"), True)
    assert got[0] == ["ask1"] and got[2] == {"ask1": "Merge?"}
    check_proven(from_tag, _digests, PROVEN)


@pytest.mark.parametrize("tag", ["today", "v0.112.0", "v0.117.0"])
def test_an_older_host_keeps_the_mark_of_a_lapsed_ask_when_it_writes_the_file(
        tag: str, pin: list[trust.State], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11: the mark is a SEEN line of the open ask, so it outlives the older host's own write, and its answer of
    the meantime counts for nothing here."""
    asks.add("bot1", "ask1", "alice", "ask1", title="Merge?")
    assert asks.lapse("bot1", "ask1", time.time())
    asks._lapsing.clear()
    mods: dict[str, ModuleType] = dict(TODAY)
    from_tag = False
    if tag != "today":
        mods, from_tag = older(tag, TODAY, PROVEN, _digests, monkeypatch, TEST)
    old = mods["asks"]
    old.answered("bot1", "ask1")
    key = old.seen_key("ask1", "u", "eyes")
    if from_tag:
        old.mark_seen("bot1", key)
    else:  # gone since 0.133.0, also where the tags are not fetched
        old.handed("bot1", key, "ask1", "u", None)
    assert "ask1:u:eyes" in asks._path("bot1").read_text()
    assert asks.lapsed("bot1", "ask1") and asks.expired("bot1", "ask1") and asks._read_answered("bot1") == set()
    check_proven(from_tag, _digests, PROVEN)
