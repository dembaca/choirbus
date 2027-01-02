"""RT-6.42 step 9a: people's answers wait for the session's own attestation. What a person sends while it is not there
is kept, not judged, and comes in order once it is. With pinned keys whose list is not read a no counts at once (step 9b).

The rule alone on a bus without a server, then a real nats-server (CB_TEST_NATS=1) with the stand-ins of
test_leave_rejoin_live: the login and its service, the bridge.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from collections.abc import AsyncIterator
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_backlog_after_name import stored
from test_console_answer import CARD
from test_leave_rejoin_live import HOME, World, world  # noqa: F401 — the live session, a fixture
from test_lost_posts import _drop, _person
from test_natsbus import _reply, _unit_bus, attested, until
from test_ownerkeys import _entry, _rec, make_host
from test_pinning import OWN
from test_renewal_drain import _renew
from test_signed_approval_answer import TYPED, _approval

from choirbus import asks, backlog, nats_port, natsbus, ownerkeys, server, stall, trust
from choirbus.nats_port import person_id
from choirbus.natsbus import DM_SINCE, NatsBus, PersonEvent
from choirbus.signedobj import b64u

OWNER, TRUSTED, STRANGER = "alice", "dembaca", "mallory"
SOON = 0.4  # backlog.SETTLE_SEC where a test waits past it


class Lane:
    """alice's running session with one open ask, and what the login service and people do to it."""

    def __init__(self, w: World) -> None:
        self.w, self.ask, self.pid, self.n = w, 0, "", 0
        self.items: list[dict[str, Any]] = []
        self.public: list[str] = []
        self.overdue = 0

    @property
    def bus(self) -> NatsBus:
        bus = self.w.port._bus
        assert isinstance(bus, NatsBus)
        return bus

    async def up(self) -> None:
        await self.w.start()
        await until(lambda: server.stats.bot_id() and self.bus.attestation_of(self.w.me) and self.bus._presence_read,
                    what="the session up")

        async def said(msg: Any) -> None:
            self.public.append(msg.data.decode())

        await self.w.rig.admin.subscribe(f"bus.ch.{HOME}.{self.w.me}", cb=said)
        before = await self.w.auth._last()
        for _ in range(2):
            await self.w.rig.admin.publish(f"bus.ch.{HOME}.{self.w.me}", b"{}")
        self.ask = await stored(self.w, before, 2)
        self.pid = nats_port.post_id(HOME, self.ask)
        asks.add(self.w.me, self.pid, TRUSTED, self.pid, title="Merge?", answers=["go", "no-go"], at=time.time() - 60,
                 card=CARD, typed=TYPED if trust.pinned() else None)
        await self.read(0.05)

    async def attest(self, left: float) -> None:
        """The login service's attestation of alice's session, with `left` seconds to go."""
        now = int(time.time())
        body = {"v": 1, "agent": self.w.me, "home": HOME, "owner": {"anchor": OWNER, "name": OWNER}, "iat": now - 60,
                "exp": int(now + left), "cut": False, "trusted": [{"anchor": a, "name": a} for a in (OWNER, "bob", TRUSTED)]}
        await self.w.rig.admin.publish(f"presence.attest.{self.w.me}.v1", json.dumps(body).encode())
        await self.w.rig.admin.flush()
        await until(lambda: (self.bus.attestation_of(self.w.me) is not None) is (left > 0), what="the attestation read")

    async def gone(self) -> None:
        await self.attest(-1)

    async def back(self) -> None:
        await self.attest(900)

    # --- what a person does
    async def says(self, how: str, who: str = TRUSTED, text: str = "please look") -> int:
        before = await self.w.auth._last()
        self.n += 1
        mm = f"{self.n:026d}".replace("0", "z")
        react = {"mm": "a" * 26, "ref": self.ask}
        if how.startswith("console "):
            (ask,) = server._open_asks()
            await self.answers(how.split()[1], natsbus.ask_card_sha256(ask), b"", who)
        elif how == "remark":
            await self.w.rig.admin.publish(f"bus.note.{HOME}.{who}", json.dumps(
                {"v": 1, "kind": "remark", "ask": self.ask, "text": text, "name": who}).encode())
        elif how == "dm":
            body = {"v": 1, "kind": "post", "text": text, "name": who, "mm": mm, "files": 0}
            await self.w.rig.admin.publish(f"bus.hu.dm.{self.w.me}.{who}", json.dumps(body).encode())
        else:
            await _person(self.w.rig, HOME, {
                "yes": {"kind": "reaction", "emoji": "+1"} | react, "no": {"kind": "reaction", "emoji": "-1"} | react,
                "back": {"kind": "unreaction", "emoji": "+1"} | react,
                "reply": {"kind": "post", "mm": mm, "text": text, "root": self.ask},
                "mention": {"kind": "post", "mm": mm, "text": f"@{self.w.me} {text}"},
                "post": {"kind": "post", "mm": mm, "text": text}}[how], who)
        return await stored(self.w, before)

    async def answers(self, choice: str, card: str, proof: bytes, who: str) -> None:
        body = {"v": 1, "kind": "answer", "ask": self.ask, "choice": choice, "card": card, "name": who}
        await self.w.rig.admin.publish(f"bus.ans.{HOME}.{who}", json.dumps(body | (
            {"proof": b64u(proof)} if proof else {})).encode())

    async def signs(self, choice: str, nonce: int = 1, **kw: Any) -> int:
        """The owner's signed answer, as the console sends it."""
        before = await self.w.auth._last()
        card, proof = _approval(self.w, answer=choice, signer=OWNER, nonce=b64u(bytes([nonce] * 16)), **kw)  # type: ignore[arg-type]
        await self.answers(choice, card, proof, OWNER)
        return await stored(self.w, before)

    # --- what the session makes of it
    async def waits(self) -> None:
        await until(lambda: self.bus._unjudged_since > 0, what="an event that waits")
        assert not server._get_inbox()._waiting() and not self.w.port._unheard_people

    async def read(self, seconds: float = 3.0, count: int = 0) -> list[dict[str, Any]]:
        """The items that reach the agent within `seconds`, or `count` of them; each kept in `items`."""
        got: list[dict[str, Any]] = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0 and not (count and len(got) >= count):
            got += json.loads(await server.wait_for_events(timeout_sec=left))
        self.items += got
        return got

    async def nothing_more(self) -> None:
        assert await self.read(0.5) == []
        assert not any("Not woken" in said for said in self.public)

    def counted(self, who: str = TRUSTED) -> str:
        word = asks.last_words(self.w.me, asks.COUNTED).get((self.pid, person_id(who)))
        return word.answer if word else ""

    def answered(self) -> bool:
        return self.pid in asks._read_answered(self.w.me)

    def looked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Past the bound within SOON; `overdue` counts how often the waiting events were looked at."""
        real = self.w.port._on_people_overdue

        def look(ch: str, items: list[backlog.Item]) -> None:
            real(ch, items)
            self.overdue += 1

        monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
        self.bus.on_people_overdue = look

    async def past_the_bound(self) -> None:
        seen = self.overdue
        await until(lambda: self.overdue >= seen + 2, what="the bound passed")


@pytest.fixture
async def lane(world: World) -> Lane:  # noqa: F811 — the fixture
    got = Lane(world)
    await got.up()
    return got


@pytest.fixture
async def pinned(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Lane]:  # noqa: F811
    """The same on a host that pinned its owner's key, whose list is read."""
    make_host(tmp_path, monkeypatch)
    got = Lane(world)
    ownerkeys.bind(lambda: got.w.port._bus._own_owner_anchor() if got.w.port._bus else "", lambda: OWNER)
    ownerkeys.offer(_rec(_entry(OWN), anchor=OWNER, iat=int(time.time())), OWNER, 1)
    await got.up()
    assert trust.load().pins and not trust.load().unread
    yield got
    ownerkeys.reset()


def _woken(item: dict[str, Any]) -> bool:
    return not item.get("gated") and (item["from_trusted_human"] or item.get("remark_by_trusted", False))


# --- each way to say something, the event first and the attestation first ----------------------------------------------

@pytest.mark.parametrize("first", ["event", "attestation"])
@pytest.mark.parametrize(("how", "is_"), [
    ("no", {"kind": "reaction", "answer": "no"}), ("console no", {"kind": "reaction", "answer": "no", "via": "console"}),
    ("yes", {"kind": "reaction", "answer": "yes"}), ("console go", {"kind": "reaction", "answer": "yes", "via": "console"}),
    ("reply", {"kind": "mention"}), ("remark", {"kind": "remark"}), ("mention", {"kind": "mention"}), ("post", {"kind": "watched_channel"})])
async def test_what_a_person_says_comes_once_the_own_attestation_is_there(lane: Lane, how: str, is_: dict[str, Any],
                                                                         first: str) -> None:
    await lane.gone()
    if first == "attestation":
        await lane.back()
    await lane.says(how)
    if first == "event":
        await lane.waits()
        await lane.back()
    (got,) = await lane.read(count=1)
    if how == "reply":
        assert got["post"]["root_id"] == lane.pid
    else:
        assert is_.items() <= got.items()
    assert _woken(got) and await server._push_addressed(got) is (how != "post" or bool(got.get("for_crown")))
    if "answer" in is_:
        assert lane.counted() == is_["answer"] and lane.answered()
    await lane.nothing_more()


async def test_what_waits_comes_in_its_order(lane: Lane) -> None:
    await lane.gone()
    for how, text in (("mention", "one"), ("yes", ""), ("remark", "wait"), ("no", ""), ("mention", "two")):
        await lane.says(how, text=text)
    await lane.waits()
    await lane.back()
    got = await lane.read(count=5)
    assert [i.get("answer") or i["post"]["message"].split()[-1] for i in got] == ["one", "yes", "wait", "no", "two"]
    assert all(map(_woken, got)) and lane.counted() == "no"
    await lane.nothing_more()


async def test_a_withdrawal_that_waited_opens_the_ask_again(lane: Lane) -> None:
    await lane.says("yes")
    assert [i["answer"] for i in await lane.read(count=1)] == ["yes"] and lane.answered()
    await lane.gone()
    await lane.says("back")
    await lane.waits()
    await lane.back()
    (got,) = await lane.read(count=1)
    assert got["withdrawn"] is True and got["withdrawn_hint"] == server.WITHDRAWN_HINT and _woken(got)
    assert not lane.answered() and not lane.counted()
    await lane.nothing_more()


@pytest.mark.parametrize("first", ["event", "attestation"])
async def test_a_persons_direct_message_waits_too(lane: Lane, first: str) -> None:
    await lane.gone()
    if first == "attestation":
        await lane.back()
    await lane.says("dm")
    if first == "event":
        await lane.waits()
        await lane.w.dm("behind")
        await lane.back()
        assert [i["post"]["message"] for i in await lane.read(count=2)] == ["please look", "behind"]
    else:
        await lane.read(count=1)
    got = lane.items[0]
    assert (got["kind"], got["task_only"], got["from_trusted_human"], got.get("foreign")) == ("dm", True, True, None)
    await lane.nothing_more()


async def test_a_direct_message_goes_on_past_the_bound_and_approves_nothing(
        lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    await lane.gone()
    await lane.says("dm")
    (got,) = await lane.read(5.0, count=1)
    assert got["kind"] == "dm" and not got["from_trusted_human"]


# --- a host with pinned keys -------------------------------------------------------------------------------------------

def _keys_ran_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key list's record is past its end by the host's clock."""
    ahead = SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
    ahead.time = lambda: time.time() + 8 * 86400
    monkeypatch.setattr(ownerkeys, "time", ahead)


async def test_a_signed_no_after_a_signed_yes_comes_and_counts(pinned: Lane) -> None:
    await pinned.gone()
    await pinned.signs("go", 1)
    await pinned.signs("no", 2)
    await pinned.waits()
    await pinned.back()
    got = await pinned.read(count=2)
    assert [(i["answer"], i.get("signed"), _woken(i)) for i in got] == [("yes", True, True), ("no", True, True)]
    assert pinned.counted(OWNER) == "no"
    await pinned.nothing_more()


async def test_every_check_of_a_signed_yes_holds_after_the_wait(pinned: Lane) -> None:
    """Another key's, one that ran out, another person's, a used one and an unsigned one approve nothing. The
    one under another key fails the `certificate` rule of RT-6.56 step 5b (#1881): told once as a notice, `refused`,
    never `signed`, and no answer to the ask; the others stay a log line."""
    await pinned.gone()
    now = int(time.time())
    await pinned.signs("go", 1, key="k" * 43)
    await pinned.signs("go", 2, iat=now - 900, exp=now - 600)
    card, proof = _approval(pinned.w, signer=OWNER, nonce=b64u(bytes([3] * 16)))  # type: ignore[arg-type]
    await pinned.answers("go", card, proof, TRUSTED)
    await pinned.answers("go", card, b"", OWNER)
    await pinned.waits()
    await pinned.back()
    got = await pinned.read(1.5)
    assert [(i["answer"], i.get("refused"), i.get("unsigned"), i.get("not_approver"))
            for i in got if i["from_trusted_human"]] == [("yes", "certificate", None, None), ("yes", None, True, True)]
    assert not any({"signed", "signature_waived"} & set(i) for i in got)
    assert got[0]["refused_hint"] == server.REFUSED_HINTS["certificate"]
    assert not pinned.answered() and not pinned.counted(OWNER)
    await pinned.signs("go", 4)
    assert [i["signed"] for i in await pinned.read(count=1)] == [True]
    await pinned.gone()
    await pinned.signs("no", 5)
    await pinned.signs("go", 4)  # the nonce of the yes before
    await pinned.waits()
    await pinned.back()
    assert [i["answer"] for i in await pinned.read(1.5)] == ["no"] and pinned.counted(OWNER) == "no"


# --- queued already, not read yet, when the attestation runs out -------------------------------------------------------

async def _queued(lane: Lane, how: str, who: str = OWNER) -> None:
    """What `who` said waits in the inbox, and then the attestation runs out."""
    await (lane.signs(how.split()[1], 2) if how.startswith("signed") else lane.says(how, who))
    await until(lambda: server._get_inbox()._waiting(), what="the event queued")
    await lane.gone()


async def _pushed(seconds: float) -> list[dict[str, Any]]:
    """The other way to read, the channel's pusher."""
    items = await server._push_wait(seconds)
    for item in items:
        await server._push_delivered(item)
    return items


@pytest.mark.parametrize("push", [False, True])
@pytest.mark.parametrize("how", ["no", "console no", "signed no", "reply", "remark", "mention"])
async def test_what_is_queued_waits_there_and_others_go_on(pinned: Lane, how: str, push: bool) -> None:
    async def read(seconds: float) -> list[dict[str, Any]]:
        return await (_pushed(seconds) if push else pinned.read(seconds, count=1))

    await pinned.signs("go", 1)
    assert [i["answer"] for i in await pinned.read(count=1)] == ["yes"]
    await _queued(pinned, how)
    assert [i for i in await read(0.4) if i["kind"] != "hint"] == []
    await pinned.w.mention("meanwhile")
    assert [i["from_agent"] for i in await read(3.0) if i["kind"] != "hint"] == [True]
    assert server._get_inbox().people_wait and pinned.answered()
    await pinned.back()
    (got,) = await read(3.0)
    assert _woken(got) and not server._get_inbox().people_wait
    if "no" in how.split():
        assert got["answer"] == "no" and (push or pinned.counted(OWNER) == "no")
    await pinned.nothing_more()


@pytest.mark.parametrize("push", [False, True])
async def test_a_queued_withdrawal_waits_there_too(lane: Lane, push: bool) -> None:
    await lane.says("yes")
    assert [i["answer"] for i in await lane.read(count=1)] == ["yes"] and lane.counted() == "yes"
    await _queued(lane, "back", TRUSTED)
    assert [i for i in await (_pushed(0.4) if push else lane.read(0.4)) if i["kind"] != "hint"] == []
    await lane.back()
    (got,) = await (_pushed(3.0) if push else lane.read(count=1))
    assert got["withdrawn"] and _woken(got) and not lane.answered() and not lane.counted()


async def test_the_result_says_that_people_wait_and_a_cancelled_call_takes_nothing(lane: Lane) -> None:
    await _queued(lane, "no", TRUSTED)
    assert await server._wake_waiting() == ([], [])
    assert [(i["kind"], server.PEOPLE_WAIT in i["text"]) for i in json.loads(await server.wait_for_events(0.2))] == [
        ("hint", True)]
    call = asyncio.create_task(server.wait_for_events(30))
    await asyncio.sleep(0.3)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await lane.back()
    assert await server._wake_waiting() == (["reaction"], [])
    assert [i["answer"] for i in await lane.read(count=1)] == ["no"] and lane.counted() == "no"
    await lane.nothing_more()


@pytest.mark.parametrize("push", [False, True])
async def test_an_attestation_that_runs_out_while_it_is_read_puts_it_back(lane: Lane, monkeypatch: pytest.MonkeyPatch,
                                                                          push: bool) -> None:
    real, calls = server._event_items, []

    async def items(events: list[Any], raw: bool = False) -> list[dict[str, Any]]:
        calls.append(len(events))
        if len(calls) == 1:
            await lane.gone()
        return await real(events, raw)

    await lane.says("no")
    await until(lambda: server._get_inbox()._waiting(), what="the event queued")
    monkeypatch.setattr(server, "_event_items", items)
    got = await (_pushed(0.3) if push else lane.read(0.3))
    assert calls[0] == 1 and [i for i in got if i["kind"] != "hint"] == [] and server._get_inbox().people_wait
    await lane.back()
    got = await (_pushed(3.0) if push else lane.read(count=1))
    assert [(i["answer"], _woken(i)) for i in got] == [("no", True)]


async def test_past_the_bound_a_queued_remark_ends_a_yes(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 14: wherever it waits, here in the inbox: it may say "wait"."""
    await lane.says("yes")
    assert [i["answer"] for i in await lane.read(count=1)] == ["yes"] and lane.answered()
    await _queued(lane, "remark", TRUSTED)
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    told = [i for i in await lane.read(3.0, count=1) if i["kind"] != "hint"]
    assert [i["kind"] for i in told] == [stall.KIND] and not lane.answered() and not lane.counted()
    await lane.back()
    assert [i["kind"] for i in await lane.read(count=1)] == ["remark"] and not lane.answered()


async def test_past_the_bound_what_is_queued_ends_a_yes_and_a_direct_message_goes_on(
        lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    await lane.says("yes")
    assert [i["answer"] for i in await lane.read(count=1)] == ["yes"] and lane.answered()
    await lane.says("post")
    await _queued(lane, "no", TRUSTED)
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    told = [i for i in await lane.read(3.0, count=1) if i["kind"] != "hint"]
    assert [i["kind"] for i in told] == [stall.KIND] and not lane.answered() and not lane.counted()
    await lane.back()
    got = await lane.read(count=2)
    assert [i["answer"] for i in got if i["kind"] == "reaction"] == ["no"] and all(map(_woken, got))
    await _queued(lane, "dm", TRUSTED)
    (dm,) = [i for i in await lane.read(3.0, count=1) if i["kind"] != "hint"]
    assert dm["kind"] == "dm" and dm["from_trusted_human"] is False


# --- the owner's key list is not read, the own attestation is there (step 9b) -------------------------------------------

async def _says(lane: Lane, how: str, nonce: int = 7) -> int:
    return await (lane.signs(how.split()[1], nonce) if how.startswith("signed") else lane.says(how, OWNER))


def _keys_back() -> None:
    ownerkeys.offer(_rec(_entry(OWN), anchor=OWNER, iat=int(time.time()) + 8 * 86400), OWNER, 2)


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("how", ["no", "console no", "signed no"])
async def test_a_no_never_waits_for_the_key_list(pinned: Lane, monkeypatch: pytest.MonkeyPatch, how: str, before: bool) -> None:
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    if before:
        await pinned.signs("go", 1)
        assert [i["signed"] for i in await pinned.read(count=1)] == [True] and pinned.answered()
    _keys_ran_out(monkeypatch)
    assert trust.load().unread
    await _says(pinned, how)
    (got,) = await pinned.read(count=1)
    assert got["answer"] == "no" and _woken(got) and not got.get("signed") and not got.get("not_approver")
    assert await server._push_addressed(got) and pinned.counted(OWNER) == "no" and pinned.answered()
    await pinned.nothing_more()


async def test_what_else_needs_no_signature_does_not_wait_for_the_key_list(pinned: Lane,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    await pinned.says("yes", OWNER)
    await pinned.read(count=1)
    _keys_ran_out(monkeypatch)
    await pinned.says("back", OWNER)
    (got,) = await pinned.read(count=1)
    assert got["withdrawn"] and got["withdrawn_hint"] == server.WITHDRAWN_HINT and _woken(got)
    assert await server._push_addressed(got)
    await pinned.says("reply", OWNER, "yes, go")
    (got,) = await pinned.read(count=1)
    assert got["post"]["root_id"] == pinned.pid and await server._push_addressed(got) and not got["from_trusted_human"]
    await pinned.says("yes", OWNER)
    await pinned.says("no", TRUSTED)
    assert [(i["answer"], i["from_trusted_human"]) for i in await pinned.read(count=2)] == [("yes", False), ("no", False)]
    assert not pinned.answered() and not pinned.counted(OWNER)


async def test_only_a_plain_no_of_the_owner_counts_without_the_keys(pinned: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second of two alternatives is a choice, which is signed (RT-6.52)."""
    def says(emoji: str, who: str = OWNER, **kw: Any) -> str:
        return pinned.w.port.refuser(person_id(who), {"ask": pinned.pid, "emoji": emoji, **kw})

    assert not says("-1")
    _keys_ran_out(monkeypatch)
    assert says("-1") == OWNER and says("+1", withdrawn=True) == OWNER
    assert not says("+1") and not says("one") and not says("eyes") and not says("-1", TRUSTED)
    monkeypatch.setattr(asks, "answers_of", lambda *_a: ["blue", "green"])
    assert not says("-1")
    monkeypatch.setattr(asks, "answers_of", lambda *_a: [])
    assert says("-1") == OWNER
    await pinned.gone()
    assert not says("-1")


async def test_a_signed_yes_without_the_keys_is_refused_and_holds_nothing_up(pinned: Lane,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    _keys_ran_out(monkeypatch)
    await pinned.signs("go", 1)
    await _says(pinned, "signed no", 2)
    assert [i["answer"] for i in await pinned.read(count=1)] == ["no"]
    _keys_back()
    await pinned.nothing_more()


# --- the connection and the process end while something waits ----------------------------------------------------------

@pytest.mark.parametrize("ends", ["lost", "renewed"])
async def test_the_next_connection_brings_what_waited(lane: Lane, ends: str) -> None:
    """The first event of people on this session's lane, while the agents' lane goes on past it."""
    await lane.gone()
    seq = await lane.says("no")
    await lane.says("mention", text="after")
    await lane.waits()
    await lane.w.mention("meanwhile")
    assert ["meanwhile" in i["post"]["message"] for i in await lane.read(count=1)] == [True], "the other lanes go on"
    old = lane.bus._nc
    lane.bus._unjudged_since -= backlog.SETTLE_SEC
    assert lane.bus.people_overdue
    await (_drop(lane.bus) if ends == "lost" else asyncio.to_thread(lambda: None))
    if ends == "renewed":
        _renew(lane.bus)
    await until(lambda: lane.bus._nc not in (None, old) and lane.bus._connected, timeout=20, what="the next connection")
    assert lane.bus._last_seq["hu.home"] == seq - 1
    await lane.waits()
    assert not lane.bus.people_overdue, "the bound runs from this login"
    await lane.back()
    got = await lane.read(count=2)
    assert got[0]["answer"] == "no" and "after" in got[1]["post"]["message"] and lane.counted() == "no"
    await lane.nothing_more()


async def test_the_next_process_reads_what_waited_and_waits_as_well(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.65: neither the marks nor an agent's post move past it, and an own attestation of before that ran out gives
    no verdict, not past the bound either."""
    await lane.gone()
    seq = await lane.says("no")
    await lane.waits()
    await lane.w.mention("meanwhile")
    await lane.read(count=1)
    await lane.w.end()
    marks = backlog.load_marks(backlog.marks_path(lane.w.me))
    assert marks.seq[HOME] == seq - 1 and seq not in marks.done.get(HOME, [])
    server._start_nats()
    await lane.w.up()
    lane.looked(monkeypatch)
    held = lane.bus.backlog
    assert held is not None
    await lane.past_the_bound()
    assert [i.seq for i in held._chans[HOME].items] == [seq] and lane.bus.attestation_known(lane.w.me)
    await lane.back()
    got = await lane.read(5.0, count=1)
    assert [(i["answer"], _woken(i)) for i in got] == [("no", True)] and lane.counted() == "no"
    await lane.nothing_more()


async def test_a_new_process_without_an_own_attestation_waits_for_a_signed_no(pinned: Lane,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.65: others have their attestations, this session's comes only past the bound."""
    await pinned.signs("go")
    assert [i["answer"] for i in await pinned.read(count=1)] == ["yes"]
    card, proof = _approval(pinned.w, answer="no", signer=OWNER, nonce=b64u(bytes([2] * 16)))
    await pinned.w.end()
    await pinned.w.rig.admin.publish(f"presence.attest.{pinned.w.me}.v1", b"{}")  # none of its own; bob's is there
    await pinned.answers("no", card, proof, OWNER)
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    server._start_nats()
    await pinned.w.up()
    await until(lambda: not pinned.answered(), what="the yes of before lapsed")
    assert pinned.bus.people_overdue and pinned.bus.records_on() and not pinned.bus._own_attested
    await pinned.back()
    got = await pinned.read(5.0, count=2)
    assert [(i["answer"], i["signed"], _woken(i)) for i in got if i["kind"] == "reaction"] == [("no", True, True)]
    assert pinned.counted(OWNER) == "no"


async def test_more_than_the_client_holds_is_read_again(lane: Lane) -> None:
    await lane.gone()
    old = lane.bus._nc
    (sub,) = [s for s in lane.bus._feeds() if s.subject.endswith(".hu.home")]
    sub._pending_queue._maxsize = 2
    texts = [f"t{n}" for n in range(6)]
    for text in texts:
        await lane.says("mention", text=text)
    await until(lambda: lane.bus._nc not in (None, old) and lane.bus._connected, timeout=20, what="the next connection")
    await lane.back()
    got = await lane.read(5.0, count=6)
    assert [i["post"]["message"].split()[-1] for i in got] == texts
    await lane.nothing_more()


# --- past the bound ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("behind", [False, True])
@pytest.mark.parametrize(("how", "who"), [("no", TRUSTED), ("no", OWNER), ("back", TRUSTED), ("reply", TRUSTED),
                                          ("console no", TRUSTED), ("remark", TRUSTED)])
async def test_a_yes_lapses_while_a_later_word_waits(lane: Lane, monkeypatch: pytest.MonkeyPatch, how: str, who: str,
                                                     behind: bool) -> None:
    """The agent has the yes: it is told by an event that wakes it, and what waited comes once it can be judged."""
    lane.looked(monkeypatch)
    await lane.says("yes")
    assert [i["answer"] for i in await lane.read(count=1)] == ["yes"] and lane.answered()
    await lane.gone()
    if behind:
        await lane.says("post")
    await lane.says(how, who)
    (told,) = await lane.read(count=1)
    assert told["kind"] == stall.KIND and lane.pid in told["post"]["message"] and "approves nothing" in told["post"]["message"]
    assert await server._push_addressed(told) and not lane.answered() and not lane.counted()
    await lane.past_the_bound()
    assert await lane.read(0.3) == [], "told once, and nothing judged"
    assert server.PEOPLE_WAIT in (await server._no_bot_trust(server._get_client()))["attestation"]
    await lane.back()
    got = await lane.read(count=2 if behind else 1)
    is_ = {"back": lambda i: i.get("withdrawn"), "reply": lambda i: i["post"].get("root_id") == lane.pid,
           "remark": lambda i: i["kind"] == "remark"}.get(
        how, lambda i: i.get("answer") == "no")
    assert len([i for i in got if is_(i)]) == 1 and all(map(_woken, got))
    assert server.PEOPLE_WAIT not in (await server._no_bot_trust(server._get_client()))["attestation"]
    assert not lane.answered() or lane.counted(who) == "no" or how == "reply"  # a remark leaves the ask open


async def test_a_yes_in_words_lapses_too(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    lane.looked(monkeypatch)
    await lane.says("reply", text="yes, go")
    await lane.read(count=1)
    assert lane.answered() and not lane.counted()
    await lane.gone()
    await lane.says("no")
    assert [i["kind"] for i in await lane.read(count=1)] == [stall.KIND] and not lane.answered()


@pytest.mark.parametrize(("how", "who"), [("no", STRANGER), ("reply", STRANGER), ("remark", STRANGER), ("back", OWNER), ("yes", TRUSTED),
                                          ("post", TRUSTED)])
async def test_a_yes_stands_whatever_else_waits(lane: Lane, monkeypatch: pytest.MonkeyPatch, how: str, who: str) -> None:
    """A stranger's word, another person's withdrawal of what they never said, the same yes, a post on no ask."""
    lane.looked(monkeypatch)
    await lane.says("yes")
    await lane.read(count=1)
    await lane.gone()
    await lane.says(how, who)
    await lane.past_the_bound()
    assert lane.answered() and lane.counted() == "yes" and await lane.read(0.3) == []


async def test_nothing_that_waits_approves(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    lane.looked(monkeypatch)
    await lane.gone()
    await lane.says("yes")
    await lane.says("console go")
    await lane.past_the_bound()
    assert not lane.answered() and not lane.counted() and await lane.read(0.3) == []


async def test_a_no_that_counted_does_not_lapse(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    lane.looked(monkeypatch)
    await lane.says("no")
    await lane.read(count=1)
    await lane.gone()
    await lane.says("reply")
    await lane.past_the_bound()
    assert lane.answered() and lane.counted() == "no" and await lane.read(0.3) == []


async def test_a_yes_the_process_before_handed_on_lapses(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.65: what waits is the backlog of the next process."""
    await lane.says("yes")
    await lane.read(count=1)
    await lane.w.end()
    now = int(time.time())
    await lane.w.rig.admin.publish(f"presence.attest.{lane.w.me}.v1", json.dumps({
        "v": 1, "agent": lane.w.me, "home": HOME, "owner": {"anchor": OWNER, "name": OWNER}, "iat": now - 60, "exp": now - 1,
        "cut": False, "trusted": [{"anchor": TRUSTED, "name": TRUSTED}]}).encode())
    await lane.says("no")
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    server._start_nats()
    await lane.w.up()
    assert [i["kind"] for i in await lane.read(15.0, count=1)] == [stall.KIND] and not lane.answered()
    await lane.back()
    assert [i["answer"] for i in await lane.read(5.0, count=1)] == ["no"]


# --- the rule alone ----------------------------------------------------------------------------------------------------

def _hears(bus: NatsBus, seq: int, at: float | None = None) -> Any:
    body = json.dumps({"v": 1, "kind": "post", "text": "x", "name": TRUSTED, "mm": f"{seq:026d}".replace("0", "z")})
    reply = f"$JS.ACK.BUS.{bus.name}_hu_home.1.{seq}.{seq}.{int((at or time.time()) * 1e9)}.0"
    return bus._on_person_deliver("home", f"bus.hu.home.{TRUSTED}", reply, body.encode())


def _bus() -> tuple[NatsBus, list[PersonEvent]]:
    bus, _ = _unit_bus()
    got: list[PersonEvent] = []
    bus._on_person = got.append
    return bus, got


async def test_with_a_valid_attestation_nothing_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(_sec: float) -> None:
        raise AssertionError("it waits")

    bus, got = _bus()
    attested(bus)
    monkeypatch.setattr(natsbus.asyncio, "sleep", never)
    await _hears(bus, 5)
    assert [e.stream_seq for e in got] == [5] and bus._last_seq["hu.home"] == 5


async def test_a_login_service_without_attestations_is_not_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, got = _bus()
    task = asyncio.create_task(_hears(bus, 5))
    await until(lambda: bus._unjudged_since > 0, what="the wait for the stored presences")
    assert not got
    bus._note_synced()
    await asyncio.wait_for(task, natsbus.PEOPLE_GRACE_SEC + 2)
    monkeypatch.setattr(natsbus.asyncio, "sleep", None)
    await _hears(bus, 6)
    assert [e.stream_seq for e in got] == [5, 6]


async def test_a_session_that_never_had_one_waits_past_the_bound_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    bus, got = _bus()
    bus._note_synced()
    bus._synced_at -= 60
    bus._records_on = True  # others have theirs
    task = asyncio.create_task(_hears(bus, 5))
    await until(lambda: bus.people_overdue, what="the bound passed")
    assert not got and bus._last_seq["hu.home"] == 4
    attested(bus)
    await asyncio.wait_for(task, 5)
    assert [e.stream_seq for e in got] == [5] and not bus.people_overdue


@pytest.mark.parametrize("fails", ["the lapse", "the look behind"])
async def test_an_error_past_the_bound_does_not_end_the_wait(monkeypatch: pytest.MonkeyPatch, fails: str) -> None:
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.1)
    bus, got = _bus()
    bus._own_attested, looks = True, []

    def fail(*_a: Any) -> Any:
        looks.append(time.monotonic())
        raise OSError("disk full")

    bus.on_people_overdue = fail if fails == "the lapse" else lambda _ch, _items: None
    if fails == "the look behind":
        monkeypatch.setattr(bus, "_queued_behind", fail)
    task = asyncio.create_task(_hears(bus, 5))
    await until(lambda: len(looks) >= 3, what="the next looks")
    assert not task.done() and not got and all(b - a >= 0.1 for a, b in pairwise(looks))
    attested(bus)
    await asyncio.wait_for(task, 5)
    assert [e.stream_seq for e in got] == [5] and bus._last_seq["hu.home"] == 5


async def test_without_the_clients_queue_the_first_event_alone_is_looked_at(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backlog, "SETTLE_SEC", SOON)
    bus, got = _bus()
    bus._own_attested, seen = True, []
    subject = f"{natsbus.DELIVER}.{bus.name}.hu.home"
    monkeypatch.setattr(bus, "_feeds", lambda: [SimpleNamespace(subject=subject)])
    bus.on_people_overdue = lambda _ch, items: seen.append([i.seq for i in items])
    task = asyncio.create_task(_hears(bus, 5))
    await until(lambda: seen, what="the look")
    attested(bus)
    await asyncio.wait_for(task, 5)
    assert seen[0] == [5] and [e.stream_seq for e in got] == [5]


async def test_the_events_own_time_ends_an_attestation_and_an_older_one_brings_none_back() -> None:
    """The server's clock only goes forward: an event stored after the end waits, one read again changes nothing."""
    bus, got = _bus()
    now = time.time()
    attested(bus)
    ((seq, at, att),) = bus._attest[bus.name]
    bus._attest[bus.name][0] = (seq, at, dataclasses.replace(att, exp=now + 60))
    await _hears(bus, 5, now)
    await _hears(bus, 6, now - 3600)
    assert [e.stream_seq for e in got] == [5, 6] and bus.server_now >= now - 0.001 and bus.attestation_of(bus.name)
    task = asyncio.create_task(_hears(bus, 7, now + 61))
    await until(lambda: bus._unjudged_since > 0, what="the wait")
    bus._see(now)
    assert bus.attestation_of(bus.name) is None and len(got) == 2
    attested(bus)
    await asyncio.wait_for(task, 5)
    assert [e.stream_seq for e in got] == [5, 6, 7]


async def test_a_closed_connection_ends_the_wait_and_hands_nothing_on() -> None:
    bus, got = _bus()
    bus._nc = first = SimpleNamespace(is_closed=True)  # type: ignore[assignment]
    task = asyncio.create_task(_hears(bus, 5))
    dm = asyncio.create_task(bus._on_deliver(DM_SINCE, f"bus.hu.dm.{bus.name}.{TRUSTED}", _reply(bus, DM_SINCE, 9, 1),
                                             json.dumps({"v": 1, "kind": "post", "text": "x", "name": TRUSTED,
                                                         "mm": "m" * 26, "files": 0}).encode()))
    bus.on_person_dm = got.append
    await until(lambda: {"hu.home", DM_SINCE} <= set(bus._last_seq), what="both waits")
    bus._nc = SimpleNamespace(is_closed=False)  # type: ignore[assignment]
    attested(bus)
    await asyncio.wait_for(asyncio.gather(task, dm), 5)
    assert first is not bus._nc and not got and (bus._last_seq["hu.home"], bus._last_seq[DM_SINCE]) == (4, 8)


async def test_the_replay_of_a_gap_waits_as_well(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.42 step 12: what the bridge's history brings is told only once it can be judged."""
    from test_nats_port import make
    from test_people_over_nats import all_on

    from choirbus.model import Post

    port, _inner, fake = make()
    assert fake is not None
    all_on(fake)
    ready, asked = asyncio.Event(), asyncio.Event()

    async def known() -> bool:
        asked.set()
        await ready.wait()
        return True

    monkeypatch.setattr(fake, "people_known", known)
    now = int(time.time() * 1000)

    async def walk(*_a: Any, **_kw: Any) -> tuple[list[Post], bool]:
        return [Post(id="p" * 26, channel_id="c" * 26, user_id=person_id(TRUSTED), message="stop", create_at=now)], False

    async def people() -> dict[str, str]:
        return {"home": "c" * 26}

    monkeypatch.setattr(port, "_history_walk", walk)
    monkeypatch.setattr(port, "_people_map", people)
    q = port.subscribe()
    port._born_ms = now - 1000
    task = asyncio.create_task(port._replay("home", now - 1, 1))
    await asyncio.wait_for(asked.wait(), 5)
    assert q.empty() and not port._keys.held(("post", "p" * 26)), "the consumer's own copy is no repeat yet"
    ready.set()
    await asyncio.wait_for(task, 5)
    assert q.qsize() == 1


