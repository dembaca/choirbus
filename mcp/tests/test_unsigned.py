"""RT-6.64 (#1494): the form of an unsigned record, and "Accept tasks from" without a signature: it counts only while no
key of the person was ever pinned, asked anew at each use, and it touches nothing signed."""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import unsigned_world as w
from test_follow import HOLDER, _Client, _post, _sight
from test_ownerkeys import MEM
from test_pinning import OWN_PHONE, _chat_approvals_obj
from unsigned_world import ALICE, AT, BOB, DAY, HOME, NOW, OWN

from choirbus import (approvallevel, everpinned, follow, foreignarrival, foreignjudge, lease, natsbus, ownerkeys, permission, pinning, server,
                      signedobj, trust, unsigned, unsignedfollow)
from choirbus.signedobj import SignedObjectError


@pytest.fixture(autouse=True)
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """alice's agent in bob's home, where bob's agent holds the crown; nothing was ever pinned here."""
    folder = w.begin(tmp_path, monkeypatch)
    view = lease.CrownView(me="me", holder=HOLDER, holder_anchor=BOB, home_owner=BOB, holder_is=lease.HOLDER_FOREIGN)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", view))
    yield folder
    follow.reset()


def _marks(*seqs: int, now: int = AT + 400) -> set[int]:
    """Which of the coordinator's TASKs are followed tasks (`tasks`), by their number."""
    posts = [_post(n) for n in seqs]
    got = asyncio.run(follow.task_marks(_Client(posts), posts, now))  # type: ignore[arg-type]
    return {int(pid.rpartition(":")[2]) for pid in got}


def _info(now: int = AT) -> dict[str, Any]:
    return dict(asyncio.run(follow.info(_Client([]), now)))  # type: ignore[arg-type]


# --- rule 1: the form ----------------------------------------------------------------------------------------

def test_an_unsigned_record_is_an_envelope_without_a_key_and_without_proofs() -> None:
    for obj in (w.follow_obj(), w.requests_obj()):
        c = unsigned.parse(w.bare(obj))
        assert (c.kind, dict(c.obj), dict(c.proofs)) == (obj["kind"], obj, {})
        assert pinning.make_envelope(obj, {}) == w.bare(obj)


def _env(**kw: Any) -> bytes:
    return signedobj.canonical(json.loads(w.bare(w.follow_obj())) | kw)


PROOF = {"assertion": OWN.assertion(b"")}
MIXED = {
    "a key and no proofs": w.bare(w.follow_obj(signer_key=OWN.cred)),
    "proofs and the empty key": pinning.make_envelope(w.follow_obj(), PROOF),
    "an empty assertion": pinning.make_envelope(w.follow_obj(), {"assertion": {}}),
    "proofs that are no object": _env(proofs=[]),
    "proofs of null": _env(proofs=None),
    "no proofs at all": signedobj.canonical({k: v for k, v in json.loads(w.bare(w.follow_obj())).items() if k != "proofs"}),
    "a field more": _env(more=1),
    "another version": _env(v=2),
    "a true for the version": _env(v=True),
    "another envelope": _env(kind="approval"),
    "a key of null": w.bare(w.follow_obj(signer_key=None)),
    "a blank for the key": w.bare(w.follow_obj(signer_key=" ")),
    "Require Signed Approvals": w.bare(_chat_approvals_obj(signer=ALICE, signer_key="")),
    "a key's removal": w.bare({"v": 1, "kind": "key-removed", "signer": ALICE, "signer_key": "", "target": OWN.cred,
                               **w._times()}),
    "a kind of a later release": w.bare(w.follow_obj(kind="mandate")),
    "a field more in the object": w.bare(w.follow_obj(approves="yes")),
    "a term over 90 days": w.bare(w.follow_obj(until=NOW + 91 * DAY)),
    "a term of nothing": w.bare(w.requests_obj(until=NOW)),
    "over a week to live": w.bare(w.follow_obj(exp=NOW + 8 * DAY)),
    "any owner, not sandboxed": w.bare(w.follow_obj(owner="any", persons=[])),
    "a home twice": w.bare(w.requests_obj(homes=[{"home": HOME, "level": "nobody", "people": []}] * 2)),
    "33 people": w.bare(w.requests_obj("approved", 0, *(f"p{n}" for n in range(33)))),
    "over 5 KiB": w.bare(w.requests_obj(homes=[{"home": f"{n:02d}" + "h" * 60, "level": "nobody", "people":
                                                [f"{n}{m}" + "p" * 60 for m in range(2)]} for n in range(16)] +
                                              [{"home": "z" * 64, "level": "nobody", "people": []}])),
    "not canonical": signedobj.canonical({"v": 1, "kind": "envelope", "proofs": {}, "object": signedobj.b64u(
        json.dumps(w.follow_obj()).encode())}),
    "no envelope": b"{}", "no JSON": b"not json",
}


@pytest.mark.parametrize("what", sorted(MIXED))
def test_any_other_form_is_refused_by_every_reader(what: str) -> None:
    with pytest.raises(SignedObjectError):
        unsigned.parse(MIXED[what])
    assert w.send(MIXED[what]) == [False]
    assert not unsigned.any_of("follow") and not unsigned.any_of("foreign-requests")


VECTORS = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "unsigned-settings.json").read_text())


@pytest.mark.parametrize("case", VECTORS["good"], ids=lambda c: c["why"])
def test_the_host_takes_what_the_consoles_page_writes(case: dict[str, Any]) -> None:
    """The same file as `unsignedVectors.test.ts` (the page) and `test_trustsend.py` (the console's server)."""
    c = unsigned.parse(case["envelope"].encode())
    assert (c.kind, dict(c.obj), dict(c.proofs)) == (case["object"]["kind"], case["object"], {})
    assert w.bare(case["object"]) == case["envelope"].encode()


@pytest.mark.parametrize("envelope", [c["envelope"] for c in VECTORS["bad"]] + [VECTORS["signed"]],
                         ids=[c["why"] for c in VECTORS["bad"]] + ["a signed one"])
def test_the_host_refuses_the_other_vectors(envelope: str) -> None:
    with pytest.raises(SignedObjectError):
        unsigned.parse(envelope.encode())


def test_the_signed_readers_still_refuse_every_unsigned_envelope() -> None:
    for raw in (w.bare(w.follow_obj()), w.bare(w.requests_obj())):
        with pytest.raises(SignedObjectError):
            pinning.parse_envelope(raw)
        assert follow.offer(raw, AT, sender=ALICE) is False
        assert approvallevel.offer(raw, sender=ALICE, now=AT) is False
        assert w.foreignrecord.offer(raw, sender=ALICE, now=AT) is False
        assert unsigned.offer(raw, sender=ALICE, now=AT) is True


@pytest.mark.parametrize("raw,sender", [
    (w.bare(w.follow_obj()), BOB),                     # alice's record on bob's subject
    (w.bare(w.follow_obj(signer=BOB)), ALICE),         # bob named as the signer on alice's
    (w.bare(w.follow_obj(signer=BOB)), BOB),           # bob's own: not this host's login
    (w.bare(w.follow_obj()), ""),                      # a subject that names nobody
    (w.bare(w.follow_obj(AT - NOW + 61)), ALICE),      # of the future, past the skew
])
def test_only_the_own_logins_record_from_its_own_subject_and_not_of_the_future_is_kept(raw: bytes, sender: str) -> None:
    assert w.send(raw, sender=sender) == [True]
    assert not unsigned.any_of("follow") and _marks(1) == set()


def test_an_unknown_login_keeps_none_and_the_kept_ones_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(*(w.bare(w.follow_obj(n - 50)) for n in range(unsigned.KEPT_MAX + 5)))
    assert len(unsigned._kept["follow"]) == unsigned.KEPT_MAX
    newest = unsigned.follow_of(HOME, AT)
    assert newest is not None and newest.obj["iat"] == NOW - 50 + unsigned.KEPT_MAX + 4  # the oldest went
    follow.reset()
    ownerkeys.bind(lambda: ALICE, lambda: "")
    w.send(w.bare(w.follow_obj()))
    assert not unsigned.any_of("follow")


# --- rules 2 and 4: "Accept tasks from" counts while never pinned, asked at every use ----------------------------

def test_an_unsigned_follow_counts_while_no_key_was_ever_pinned() -> None:
    assert follow.current(HOME, AT)[0] is None and _marks(1) == set()  # nothing came: follows nobody, as before
    assert w.send(w.bare(w.follow_obj())) == [True]
    assert _marks(2) == {2}
    got = _info()
    assert got["counts"] is True and got["by"] == ALICE and got["unsigned"] == "not signed: no passkey yet"
    task = _post(3)
    made = asyncio.run(follow.judge(_Client([task]), [task], AT + 400))[task.id]  # type: ignore[arg-type]
    assert made[0].startswith("follow-") and made[1] == ALICE


def test_a_request_judged_before_the_record_came_stays_one_when_it_is_older() -> None:
    assert _marks(1) == set()
    w.send(w.bare(w.follow_obj(AT - NOW + 50)))
    old = _post(1, at=AT)
    assert asyncio.run(follow.task_marks(_Client([old]), [old], AT + 400)) == {}  # type: ignore[arg-type]


SPEAKS_AGAINST = {
    "the first passkey": lambda f, m: w.key_list(OWN),
    "an empty key list": lambda f, m: w.key_list(),
    "the attestation says listed": lambda f, m: w.word("listed"),
    "the attestation says nothing": lambda f, m: w.word(""),
    "no valid attestation": lambda f, m: w.word(None),
    "the attested owner is another": lambda f, m: ownerkeys.bind(lambda: BOB, lambda: ALICE),
    "the owner is not known": lambda f, m: ownerkeys.bind(lambda: "", lambda: ALICE),
    "a fixed pin": lambda f, m: m.setenv("CB_OWNER_PIN", "no pin line"),
    "the connection lost": lambda f, m: follow.lost(),
    "the carrier denied": lambda f, m: follow.carrier(False),
    "a signed one came": lambda f, m: w.send(w.signed(w.follow_obj(-500))),
    "a store that cannot be written": lambda f, m: m.setattr(everpinned.os, "access", lambda *a, **k: False),
}


@pytest.mark.parametrize("what", sorted(SPEAKS_AGAINST))
def test_a_followed_task_is_one_only_while_that_is_certain(what: str, host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each doubt and each "once" ends it at the next use, for the verdict already kept as well (`_judged`)."""
    w.send(w.bare(w.follow_obj()))
    assert _marks(1) == {1} and follow._judged[_post(1).id][0]
    SPEAKS_AGAINST[what](host, monkeypatch)
    assert _marks(1, 2) == set()
    assert "counts" not in _info()
    reply = _post(9, kind=None, root=_post(1).id)
    assert asyncio.run(follow.judge(_Client([_post(1), reply]), [reply], AT + 400)) == {}  # type: ignore[arg-type]


def test_a_doubt_that_passes_gives_the_task_back_and_has_its_own_deadline() -> None:
    w.send(w.bare(w.follow_obj()))
    task = _post(1)
    client = _Client([task])
    w.word(None)
    got, unsure = _sight(client, [task], AT + 400)
    assert got == {} and "follow_pending" in unsure[task.id]
    w.word("never")
    assert _marks(1) == {1}
    w.word(None)                                              # a connection lost much later
    got, unsure = _sight(client, [task], AT + 400 + 2 * follow.PENDING_SEC)
    assert got == {} and "follow_pending" in unsure[task.id]  # not given up for the earlier doubt
    w.word("never")
    assert _marks(1, now=int(AT + 500 + 2 * follow.PENDING_SEC)) == {1}
    w.word(None)
    for now in (AT + 9000, AT + 9000 + 3 * follow.PENDING_SEC):   # ... nor for one that lasts
        assert _sight(client, [task], now) == ({}, {task.id: {"follow_pending": _resting_text()}})
    w.word("never")
    assert _marks(1, now=int(AT + 9100 + 3 * follow.PENDING_SEC)) == {1}


def _resting_text() -> str:
    """What the event of a resting task says: why, and no time after which nothing would happen."""
    why = ownerkeys.standing(AT).why
    assert why
    return follow.RESTING_TEXT.format(why=why)


def _crown(monkeypatch: pytest.MonkeyPatch, holder: str, owner: str, is_: str) -> None:
    view = lease.CrownView(me="me", holder=holder, holder_anchor=owner, home_owner=BOB, holder_is=is_)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", view))


def test_two_short_doubts_far_apart_do_not_add_up() -> None:
    w.send(w.bare(w.follow_obj()))
    task = _post(1)
    assert _marks(1) == {1}
    for now in (AT + 500, AT + 500 + 7200):                   # nobody looks in between
        w.word(None)
        got, unsure = _sight(_Client([task]), [task], now)
        assert got == {} and set(unsure[task.id]) == {"follow_pending"}
        assert _marks(1, now=now + 1) == set()                # in doubt nothing counts
        w.word("never")
    assert task.id not in follow._given_up and _marks(1, now=AT + 7800) == {1}


@pytest.mark.parametrize("crown", [("d" * 25, ALICE, lease.HOLDER_PEER), ("c" * 25, "carol", lease.HOLDER_FOREIGN)])
def test_a_crown_that_moves_in_a_doubt_takes_no_task_back(crown: tuple[str, str, str],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """As it takes none without a doubt."""
    w.send(w.bare(w.follow_obj()))
    task = _post(1)
    assert _marks(1) == {1}
    w.word(None)
    _crown(monkeypatch, *crown)
    assert _marks(1) == set()
    assert _sight(_Client([task]), [task], AT + 400) == ({}, {task.id: {"follow_pending": _resting_text()}})
    w.word("never")
    assert _marks(1) == {1}


def test_the_gate_for_foreign_requests_judges_a_resting_task_later() -> None:
    """It holds nothing by itself: without a setting in force the gate asks for no task at all (RT-6.63 step 2)."""
    w.send(w.bare(w.follow_obj()))
    client, task = _Client([_post(1)]), _post(1)
    assert _marks(1) == {1}
    w.word(None)
    assert asyncio.run(foreignjudge.tasks_of(client, [task])) == {task.id: foreignarrival.LATER}  # type: ignore[arg-type]
    w.word("never")
    assert "followed crown" in asyncio.run(foreignjudge.tasks_of(client, [task]))[task.id]  # type: ignore[arg-type]


def test_a_resting_task_makes_no_reply_a_task() -> None:
    w.send(w.bare(w.follow_obj()))
    task, reply = _post(1), _post(9, kind=None, root=_post(1).id)
    client = _Client([task, reply])
    assert set(_sight(client, [task, reply], AT + 400)[0]) == {task.id, reply.id}
    w.word(None)
    got, unsure = _sight(client, [reply], AT + 401)
    assert got == {} and "if it counts by" in unsure[reply.id]["follow_pending"]  # a reply is judged on its own
    w.word("never")
    assert set(_sight(client, [reply], AT + 402)[0]) == {reply.id}


@pytest.mark.parametrize("signed", [False, True])
def test_the_first_passkey_ends_a_resting_task_for_good_unless_a_signed_record_covers_it(signed: bool) -> None:
    w.send(w.bare(w.follow_obj()))
    assert _marks(1) == {1}
    w.word(None)
    assert _marks(1) == set()
    w.key_list(OWN)
    if signed:
        w.send(w.signed(w.follow_obj(1)))
    assert _marks(1) == ({1} if signed else set())
    assert _sight(_Client([_post(1)]), [_post(1)], AT + 400)[1] == {}


def test_a_task_never_judged_one_keeps_its_fifteen_minutes() -> None:
    w.send(w.bare(w.follow_obj()))
    w.word(None)
    task = _post(1)
    client = _Client([task])
    assert "if it counts by" in _sight(client, [task], AT + 400)[1][task.id]["follow_pending"]
    assert "not_followed" in _sight(client, [task], AT + 400 + follow.PENDING_SEC)[1][task.id]
    w.word("never")
    assert _marks(1, now=int(AT + 500 + follow.PENDING_SEC)) == set()


def test_a_task_judged_no_stays_so_in_a_doubt_and_has_no_mark() -> None:
    w.send(w.bare(w.follow_obj(persons=["carol"])))
    assert _marks(1) == set() and follow._judged[_post(1).id] == ("", "")
    w.word(None)
    assert _sight(_Client([_post(1)]), [_post(1)], AT + 400) == ({}, {})


def test_a_home_not_read_and_pins_not_looked_at_are_doubts_too(monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(w.bare(w.follow_obj()))
    assert _marks(1) == {1}
    task, real = _post(1), follow._home
    for where, what in ((follow, "_home"), (trust, "load")):
        for now in (AT + 400, AT + 7600):
            with monkeypatch.context() as m:
                m.setattr(where, what, lambda *a: 1 / 0)
                got, unsure = _sight(_Client([task]), [task], now)
            assert got == {} and "is one again" in unsure[task.id]["follow_pending"]
        assert _marks(1) == {1}
    fails = iter([True])

    async def once(client: Any) -> tuple[str, str]:
        if next(fails, False):
            raise OSError("no answer")
        return await real(client)

    monkeypatch.setattr(follow, "_home", once)                # ... and the judgement itself reads it again
    assert _marks(1) == set() and _marks(1) == {1}


def _lock_memory(folder: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """Another process holds the lock of the keys' memory: this host cannot say what it pins, and is closed."""
    monkeypatch.setattr(ownerkeys, "LOCK_SEC", 0.0)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder / (ownerkeys.memory_name() + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def test_a_task_rests_on_a_host_closed_for_the_same_doubt(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(w.bare(w.follow_obj()))
    task = _post(1)
    assert _marks(1) == {1}
    fd = _lock_memory(host, monkeypatch)
    monkeypatch.setattr(trust, "load", lambda: trust.State(True, (), problem="the memory is locked"))
    for now in (AT + 400, AT + 7600):
        got, unsure = _sight(_Client([task]), [task], now)
        assert got == {} and "is one again" in unsure[task.id]["follow_pending"]
    os.close(fd)


def test_a_signed_follows_task_never_rests(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The unsigned record's doubt is none of a verdict given by a signed one (RT-6.54 step 5)."""
    w.send(w.bare(w.follow_obj()))
    w.key_list(OWN)
    w.send(w.signed(w.follow_obj(1)))
    assert _marks(1) == {1} and _post(1).id not in follow._grounds
    monkeypatch.setattr(ownerkeys, "standing", lambda now=None: everpinned.Standing(everpinned.UNSURE, "a lock", ALICE))
    monkeypatch.setattr(trust, "load", lambda: trust.State(True, (), problem="the memory is locked"))
    assert _marks(1) == {1}


def test_the_oldest_verdict_goes_with_its_ground(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ground lost alone would make an unsigned "yes" look like a signed one, which no passkey ends."""
    monkeypatch.setattr(follow, "JUDGED_MAX", 2)
    w.send(w.bare(w.follow_obj()))
    assert _marks(1, 2, 3) == {2, 3} and set(follow._grounds) == set(follow._judged)


def test_unsure_alone_marks_nothing_where_no_unsigned_record_came() -> None:
    w.word(None)
    assert _sight(_Client([_post(1)]), [_post(1)], AT + 400) == ({}, {})
    assert follow._judged[_post(1).id] == ("", "")            # a verdict, as before


def test_after_the_first_passkey_the_signed_one_makes_the_task_one_again() -> None:
    w.send(w.bare(w.follow_obj()))
    assert _marks(1) == {1}
    w.key_list(OWN)
    assert _marks(1) == set()
    w.restart("listed")
    w.key_list(OWN)
    w.send(w.bare(w.follow_obj()), w.signed(w.follow_obj(10)))
    assert _marks(1) == {1} and "unsigned" not in _info()


def test_the_question_is_asked_once_per_judgement_and_anew_at_the_next(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []
    real = ownerkeys.standing
    monkeypatch.setattr(ownerkeys, "standing", lambda now=None: (asked.append(1), real(now))[1])
    task, reply = _post(1), _post(2, kind=None, root=_post(1).id)
    asyncio.run(follow.judge(_Client([task, reply]), [task, reply], AT + 400))  # type: ignore[arg-type]
    assert asked == []                                        # no unsigned record: never asked
    w.send(w.bare(w.follow_obj()))
    for n in (1, 2):
        got = asyncio.run(follow.judge(_Client([task, reply]), [reply], AT + 400))  # type: ignore[arg-type]
        assert set(got) == {reply.id} and len(asked) == n     # its root judged within it too
    assert _marks(1) == {1} and len(asked) == 3


def test_the_newest_unsigned_one_holds_and_one_that_names_nobody_ends_the_follow() -> None:
    w.send(w.bare(w.follow_obj(10, persons=["carol"])), w.bare(w.follow_obj()))
    assert _marks(1) == set() and "none of the persons" in _info()["why"]
    w.send(w.bare(w.follow_obj(20)))
    assert _marks(2) == {2}
    w.send(w.bare(w.follow_obj(20, persons=[])))              # the same second: the end wins
    assert _marks(3) == set() and "was ended" in _info()["why"]
    follow.reset()
    follow.delivered(0, first=True)
    w.send(w.bare(w.follow_obj(until=AT + 100)))
    assert follow.current(HOME, AT + 100, unsignedfollow.basis(HOME, AT + 100))[1].endswith("has run out")


# --- rule 3: on a pinned host ---------------------------------------------------------------------------------------

def test_on_a_pinned_host_an_unsigned_follow_touches_nothing_signed() -> None:
    w.key_list(OWN)
    follow.delivered(0, first=True)
    w.send(w.signed(w.follow_obj()))
    assert _marks(1) == {1}
    before = (dict(follow._kept), dict(follow._suspended))
    w.send(w.bare(w.follow_obj(60, persons=[])), w.bare(w.follow_obj(61, persons=["carol"])))
    assert (follow._kept, follow._suspended) == before and _marks(1, 2) == {1, 2}
    w.send(w.signed(w.follow_obj(70, persons=[])))            # the signed end, then a newer unsigned one
    w.send(w.bare(w.follow_obj(90)))
    assert _marks(3) == set() and "was ended" in _info()["why"]


def test_a_pinned_host_without_a_signed_one_says_that_an_unsigned_one_came() -> None:
    w.key_list(OWN)
    w.send(w.bare(w.follow_obj()))
    got = _info()
    assert "no follow record" in got["why"] and "signs it with a passkey" in got["unsigned"] and _marks(1) == set()


def test_bus_info_names_the_note_only_after_the_passkey_and_only_for_the_person(host: Path) -> None:
    w.key_list()                                              # an empty key list: the note alone keeps it
    w.restart()
    w.send(w.bare(w.follow_obj()))
    why = _info()["why"]
    assert why.index("signs it with a passkey") < why.index("ever_pinned_") and "never you" in why
    assert _marks(1) == set()
    w.word("listed")
    assert "signs it with a passkey" in _info()["why"]


# --- rule 9: nothing else changes -----------------------------------------------------------------------------------

def test_an_unsigned_setting_changes_no_approval_and_no_permission_verdict() -> None:
    """`Allow` of a permission prompt and "Require Signed Approvals" go by the pins alone."""
    def seen() -> tuple[Any, ...]:
        return (trust.load(), trust.pinned(), trust.trusted(AT), asyncio.run(approvallevel.current(AT)),
                asyncio.run(approvallevel.info(AT)), permission.unsigned_yes("abcde", pinned=trust.pinned(), signed=False))
    for listed in (False, True):
        if listed:
            w.restart("listed")
            w.key_list(OWN)
        before = seen()
        w.send(w.bare(w.follow_obj()), w.bare(w.requests_obj("members")),
               w.bare(_chat_approvals_obj(signer=ALICE, signer_key="")))
        w.setting()
        assert seen() == before and trust.pinned() is listed


# --- the event loop and the presence ------------------------------------------------------------------------------------

def _locked(host: Path) -> int:
    """A memory's lock held by another process."""
    host.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(host / (MEM + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def test_a_held_lock_never_blocks_the_event_loop(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ways the gate, the marks, bus_info and the presence use: the loop ticks on while the question waits."""
    monkeypatch.setattr(everpinned, "LOCK_SEC", 0.4)
    w.send(w.bare(w.follow_obj()), w.bare(w.requests_obj()))
    fd = _locked(host)
    task = _post(1)
    ways = {"judge": lambda: follow.judge(_Client([task]), [task], AT + 400),  # type: ignore[arg-type]
            "tasks": lambda: follow.task_marks(_Client([task]), [task], AT + 400),  # type: ignore[arg-type]
            "follow info": lambda: follow.info(_Client([]), AT),  # type: ignore[arg-type]
            "presence": follow.before_presence, "setting": lambda: w.foreignrecord.current(AT),
            "stated": lambda: w.foreignrecord.stated(AT), "bus_info's trust": server._trust_line, "requests info": lambda: w.foreignrecord.info(AT)}

    async def longest(way: Any) -> tuple[float, float]:
        gaps, last, begun = [0.0], time.perf_counter(), time.perf_counter()
        job = asyncio.ensure_future(way())
        while not job.done():
            await asyncio.sleep(0.005)
            gaps.append(time.perf_counter() - last)
            last = time.perf_counter()
        await job
        return max(gaps), time.perf_counter() - begun
    try:
        for name, way in ways.items():
            gap, whole = asyncio.run(longest(way))
            assert whole >= 0.4, f"{name} did not wait for the lock"
            assert gap < 0.2, f"{name} kept the event loop {gap:.2f} s"
    finally:
        os.close(fd)


def test_the_presence_states_an_unsigned_follow_only_as_it_was_just_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(follow.time, "time", lambda: float(AT))
    w.send(w.bare(w.follow_obj()))
    assert follow.presence_flags(HOME, AT) == (False, False)  # nobody asked for it: never on the loop
    asyncio.run(follow.before_presence())
    assert follow.presence_flags(HOME, AT) == (True, False)   # follows, and pins nobody
    assert follow.presence_flags(HOME, AT) == (False, False)  # the answer went with that presence
    asyncio.run(follow.before_presence())
    assert follow.presence_flags("other", AT) == (False, False)
    w.word("listed")
    asyncio.run(follow.before_presence())
    assert follow.presence_flags(HOME, AT) == (False, False)


def test_the_bus_asks_before_it_states_the_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []

    async def asked() -> None:
        said.append("asked")
    monkeypatch.setattr(follow, "before_presence", asked)
    bus = SimpleNamespace(waived_source=None)
    asyncio.run(natsbus.NatsBus._watch_level(bus))  # type: ignore[arg-type]
    assert said == ["asked"]


def test_a_signed_one_by_a_key_nobody_knows_yet_stops_the_unsigned_one() -> None:
    """The first passkey was just made: its signature is there before the key list is read here."""
    w.send(w.bare(w.follow_obj(50)))
    assert _marks(1) == {1}
    w.send(w.signed(w.follow_obj(), OWN_PHONE))
    assert _marks(1, 2) == set() and unsignedfollow.SIGNED_CAME in _info()["why"]
    follow.reset()                                            # another person's signed one says nothing of alice
    follow.delivered(0, first=True)
    w.send(w.bare(w.follow_obj(50)))
    w.send(w.signed(w.follow_obj(signer=BOB), OWN_PHONE), sender=BOB)
    assert _marks(3) == {3}
