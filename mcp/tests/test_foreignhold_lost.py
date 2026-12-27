"""The store of held posts that cannot be read (RT-6.63 step 5, the read of #1521 by 57wv): locked or unreadable
counts as Busy, never as empty; one that cannot be decoded is set aside on a read too, and marks the "No"s it kept
as lost, which open nothing: approved people and home members are asked about until a record signed after it."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, FRIEND, HOME, TEXT, Client, Inbox, _arrive, _event, _read, _setting, gatehost  # noqa: F401
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401
from test_pinning import NOW

from choirbus import foreignarrival, foreignentry, foreignform, foreigngate, foreignhold, foreignrecord, foreignrequests as fr, keystore, natsbus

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
    assert asyncio.run(g._foreign(e, None)) == foreignarrival.LATER      # held, judged again: never passed
    assert not gatehost.asked and not e.request_ok


def test_an_undecodable_store_is_set_aside_on_a_read_and_the_agent_works_on(gatehost: SimpleNamespace) -> None:
    _setting("approved", people=())
    _broken()
    assert foreignhold.nos_lost() > 0                           # read, set aside, started anew: never Busy for ever
    assert keystore.HostFile(keystore.store_directory()).load(foreignhold._name() + "_broken")
    e = _event()
    assert _arrive(Client(), e) == foreignarrival.DECIDED and e.held_back and len(gatehost.asked) == 1


@pytest.mark.parametrize("level,people", [("nobody", ()), ("approved", ("bob",))])
def test_a_post_held_before_stays_hidden_on_the_read_paths_once_the_store_is_set_aside(
        level: str, people: tuple[str, ...]) -> None:
    """list_recent and get_thread judge by the record, not by what the store knew: the old text stays hidden."""
    _setting(level, people=people)
    foreignhold.hold(foreignentry.Held(post="mm0001" + "q" * 20, root="", channel="c", kind="mention",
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
    assert _arrive(client, e) == foreignarrival.DECIDED and e.held_back and not e.request_ok
    assert len(gatehost.asked) == 1                             # held and asked about, never held quietly
    info = asyncio.run(foreignrecord.info(NOW + 120))
    assert "earlier \"No\" answers are forgotten" in info["warning"] and "Manage page" in info["warning"]
    _offer(_record("members" if member else "approved", at=100, people=() if member else ("alice",)))
    e = _event(author, 2)
    assert _arrive(client, e) == foreignarrival.DECIDED and e.request_ok  # a record signed since: as before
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
    assert foreignhold._local.nos.get(foreignform.LOST)            # in this session's own entries
    foreignhold._forget()
    assert foreignhold.nos_lost() == NOW + 60                    # read again: still lost, never forgotten
    e = _event(FRIEND)
    assert _arrive(Client(), e) == foreignarrival.LATER and not e.request_ok  # nothing written: held, judged again
    disk["full"] = False                                         # the disk has room again: asked about
    assert foreignhold.nos_lost() == NOW + 60
    e = _event(FRIEND, 2)
    assert _arrive(Client(), e) == foreignarrival.DECIDED and not e.request_ok and len(gatehost.asked) == 1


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


# --- the mark on every way a "No" is lost (the read of bc277002a) ---------------------------------------------

def _save(text: str) -> None:
    foreignhold._store().save(foreignhold._name(), text)
    foreignhold._forget()


def _doc() -> dict[str, Any]:
    return json.loads(foreignhold._store().load(foreignhold._name()) or "{}")


def test_a_write_first_marks_the_nos_lost(gatehost: SimpleNamespace) -> None:
    """The entry that cannot be decoded met by a write (the agent's DM) before any read: marked all the same."""
    _save("{ broken")
    foreignhold.dm_sent(AGENT, "hu:someone")
    assert foreignhold.nos_lost() > 0
    assert foreignform.LOST in _doc()["nos"]                                      # written with the new entry


@pytest.mark.parametrize("nos", [[["mallory home", 1, 5]], "x", {"mallory home": "x"}, {"mallory home": [1]}])
def test_a_no_that_cannot_be_read_marks_the_nos_lost(gatehost: SimpleNamespace, nos: Any) -> None:
    """`nos` of another type, or one "No" broken while the rest reads: the "No"s count as lost, never as none."""
    foreignhold.dm_sent(AGENT, "hu:someone")
    doc = _doc()
    doc["nos"] = nos
    _save(json.dumps(doc))
    assert foreignhold.nos_lost() > 0
    assert foreignhold.held_for(AGENT) == {} and foreignhold.load().dms   # what reads well stays
    assert foreignform.LOST in _doc()["nos"]                                      # written anew, marked


def test_the_later_mark_counts(gatehost: SimpleNamespace) -> None:
    """An older mark in this session's own entries never hides a newer one of the store."""
    foreignhold._local.nos[foreignform.LOST] = (int(time.time()) - 1000,) * 2
    _save("{ broken")
    assert foreignhold.nos_lost() >= time.time() - 5


def test_a_mark_in_this_session_stays_put_while_the_store_cannot_be_written(monkeypatch: pytest.MonkeyPatch,
                                                                            gatehost: SimpleNamespace) -> None:
    """Read again and again with the store's lock never free: the mark keeps its first time, so a record signed
    after it ends it."""
    _save("{ broken")
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.0)
    monkeypatch.setattr(type(foreignhold._store()), "try_lock", lambda *_a: None)
    clock = [time.time()]
    monkeypatch.setattr(foreignhold.time, "time", lambda: clock[0])
    first = foreignhold.nos_lost()
    clock[0] += 100
    foreignhold._forget()
    assert foreignhold.nos_lost() == first > 0


def test_bus_info_names_a_store_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch,
                                                    gatehost: SimpleNamespace) -> None:
    _setting("approved", people=("alice",))

    def unreadable(*_a: Any, **_k: Any) -> Any:
        raise keystore.KeyStoreError("no read")
    monkeypatch.setattr(type(foreignhold._store()), "load", unreadable)
    foreignhold._forget()
    assert asyncio.run(foreignrecord.info(NOW + 120))["warning"] == foreignrecord.STORE_UNREADABLE


def test_an_entry_cut_to_its_size_limit_keeps_the_lost_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1545: the "No"s go by age, the mark that earlier ones were lost never does."""
    monkeypatch.setattr(foreignform, "BYTES_MAX", 300)
    mark = foreignform.LOST
    state = foreignform._State({}, {mark: (1, 1)} | {f"stranger{n} {HOME}": (2 + n, 1) for n in range(20)})
    foreignform._fit(state, time.time())
    assert mark in state.nos and len(state.nos) < 21 and len(foreignform._encode(state)) <= 300
