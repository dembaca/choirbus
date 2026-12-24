"""The store of held posts that cannot be read (RT-6.63 step 5, the read of #1521 by 57wv): locked or unreadable
counts as Busy, never as empty; one that cannot be decoded is set aside on a read too, and marks the "No"s it kept
as lost, which open nothing: approved people and home members are asked about until a record signed after it."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import dataclasses
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, FRIEND, HOME, TEXT, Client, Inbox, _arrive, _event, _read, _setting, gatehost  # noqa: F401
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401
from test_pinning import NOW

from choirbus import foreigngate, foreignhold, foreignrecord, foreignrequests as fr, keystore, natsbus

HELD = "held back, from alice"


def _broken() -> None:
    foreignhold._store().save(foreignhold._name(), "{ not the store's form")
    foreignhold._forget()


def _set_aside_at(monkeypatch: pytest.MonkeyPatch, at: float, *, broken: bool = True) -> None:
    """The broken entry met by a read at `at` (the test's clock: its records are signed at NOW)."""
    if broken:
        _broken()
    with monkeypatch.context() as m:
        m.setattr(foreignhold.time, "time", lambda: at)
        assert foreignhold.nos_lost() == int(at)


def test_a_store_that_cannot_be_read_is_busy_and_a_post_waits(monkeypatch: pytest.MonkeyPatch,
                                                               gatehost: SimpleNamespace) -> None:
    _setting()
    store = foreignhold._store()

    def unreadable(*_a: Any, **_k: Any) -> str:
        raise PermissionError("no")
    monkeypatch.setattr(type(store), "load", unreadable)
    foreignhold._forget()
    with pytest.raises(foreignhold.Busy):
        foreignhold.load()
    e = _event()
    g = foreigngate.Gate(Inbox(Client()))
    assert asyncio.run(g._foreign(e, None)) == foreigngate.LATER      # held, judged again: never passed
    assert not gatehost.asked and not e.request_ok


def test_an_undecodable_store_is_set_aside_on_a_read_and_the_agent_works_on(gatehost: SimpleNamespace) -> None:
    _setting("approved", people=())
    _broken()
    assert foreignhold.nos_lost() > 0                           # read, set aside, started anew: never Busy for ever
    assert keystore.HostFile(keystore.store_directory()).load(foreignhold._name() + "_broken")
    e = _event()
    assert _arrive(Client(), e) == foreigngate.DECIDED and e.held_back and len(gatehost.asked) == 1


@pytest.mark.parametrize("level,people", [("nobody", ()), ("approved", ("bob",))])
def test_a_post_held_before_stays_hidden_on_the_read_paths_once_the_store_is_set_aside(
        level: str, people: tuple[str, ...]) -> None:
    """list_recent and get_thread judge by the record, not by what the store knew: the old text stays hidden."""
    _setting(level, people=people)
    foreignhold.hold(foreignhold.Held(post="mm0001" + "q" * 20, root="", channel="c", kind="mention",
                                      source="person", who="stranger", anchor="stranger", home=HOME, agent=AGENT,
                                      at=int(time.time())))
    old = dataclasses.replace(_event(n=1).post, message=f"@{AGENT} {TEXT}")
    _broken()
    assert foreignhold.nos_lost() > 0 and not foreignhold.held_for(AGENT)
    assert _read([old]) == ["held back, from stranger"]


@pytest.mark.parametrize("member", [False, True])
def test_a_lost_no_leads_to_an_ask_never_to_a_release(monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace,
                                                     member: bool) -> None:
    """"People I approve" with the person, "Home members" with an agent of the home: asked about while the "No"s
    are lost; a record signed after that releases again."""
    client = Client()
    if member:
        _setting("members", people=())
        author = natsbus.agent_name("carl", "U" + "B" * 55)
        client.members = {author}
    else:
        _setting("approved", people=("alice",))
        author = FRIEND
    _set_aside_at(monkeypatch, NOW + 60)                       # after the record in force (signed at NOW)
    e = _event(author)
    assert _arrive(client, e) == foreigngate.DECIDED and e.held_back and not e.request_ok
    assert len(gatehost.asked) == 1                             # held and asked about, never held quietly
    info = asyncio.run(foreignrecord.info(NOW + 120))
    assert "earlier \"No\" answers are forgotten" in info["warning"] and "Manage page" in info["warning"]
    _offer(_record("members" if member else "approved", at=100, people=() if member else ("alice",)))
    e = _event(author, 2)
    assert _arrive(client, e) == foreigngate.DECIDED and e.request_ok  # a record signed since: as before
    assert "warning" not in asyncio.run(foreignrecord.info(NOW + 120))


def test_the_mark_holds_in_this_session_where_the_new_store_cannot_be_written(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    _setting("approved", people=("alice",))
    store = foreignhold._store()
    _broken()

    real, disk = type(store).save, {"full": True}

    def full(self: Any, *a: Any, **k: Any) -> None:
        if disk["full"]:
            raise OSError(28, "No space left on device")
        real(self, *a, **k)
    monkeypatch.setattr(type(store), "save", full)
    _set_aside_at(monkeypatch, NOW + 60, broken=False)
    assert foreignhold._local.nos.get(foreignhold.LOST)            # in this session's own entries
    foreignhold._forget()
    assert foreignhold.nos_lost() == NOW + 60                    # read again: still lost, never forgotten
    e = _event(FRIEND)
    assert _arrive(Client(), e) == foreigngate.LATER and not e.request_ok  # nothing written: held, judged again
    disk["full"] = False                                         # the disk has room again: asked about
    assert foreignhold.nos_lost() == NOW + 60
    e = _event(FRIEND, 2)
    assert _arrive(Client(), e) == foreigngate.DECIDED and not e.request_ok and len(gatehost.asked) == 1


def test_the_rules_ask_while_nos_are_lost() -> None:
    setting = fr.Setting("approved", ("alice",), "", False, False, HOME, NOW + 10**6, NOW, b"x")
    lost = fr.Sender(fr.PERSON, "alice", nos_lost=NOW + 1)
    assert fr.judge(setting, lost, "owner").verdict == fr.HOLD_ASK
    assert fr.judge(setting, fr.Sender(fr.PERSON, "alice", nos_lost=NOW - 1), "owner").verdict == fr.REQUEST_OK


def test_an_entry_whose_ask_always_fails_holds_no_other_ask_back(monkeypatch: pytest.MonkeyPatch,
                                                                 gatehost: SimpleNamespace) -> None:
    """foreignsweep.ask_waiting: the first waiting entry's ask fails each time (its mark cannot be made); the
    next waiting one is asked about all the same, the first tried again."""
    from choirbus import foreignsweep

    from test_foreigngate_release import Port
    from test_foreigngate_rejudge import _judging

    _setting("approved", people=())
    client = Port()
    real = foreignsweep.ask_texts
    down = {"all": True}

    def texts(held: Any, *a: Any, **k: Any) -> Any:
        if down["all"] or held.post == _event(n=1).post.id:
            raise ValueError("no mark")
        return real(held, *a, **k)
    monkeypatch.setattr(foreignsweep, "ask_texts", texts)
    first, second = _event(n=1), _event("hu:bob", 2)
    g = _judging(client)
    for e in (first, second):
        client.memory[e.post.id] = e.post
        asyncio.run(g.inbox._classified(e, None))
    assert not gatehost.asked and all(h.waits_for_slot for h in foreignhold.held_for(AGENT).values())
    down["all"] = False

    async def run() -> None:
        await g.ask_waiting()
        for _loop, handle in g._timers.values():
            handle.cancel()
    asyncio.run(run())
    assert [h.post for h, _need, _ctx in gatehost.asked] == [second.post.id]


def test_a_dm_from_before_the_agents_own_answers_nothing() -> None:
    sent = int(time.time())
    foreignhold.dm_sent(AGENT, "hu:bob", now=sent)
    assert foreignhold.dm_answered(AGENT, "hu:bob", sent + 5)
    assert foreignhold.dm_answered(AGENT, "hu:bob", sent - 30)        # two clocks
    assert not foreignhold.dm_answered(AGENT, "hu:bob", sent - 3600)  # written before the agent's own DM
