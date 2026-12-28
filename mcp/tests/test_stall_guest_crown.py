"""RT-6.19 step 6: the stall check and a guest channel of the mandate whose home has a coordinator of its own. The
crown there comes from the claims on the bus, through the session's real port; nothing of lease is patched."""

from __future__ import annotations

from typing import Any

import pytest
from test_crown_nats import HOME, NAME_A, NAME_B, NAME_ME, World, claimant, w  # noqa: F401 — w is the fixture
from test_stall import GUEST, HUMAN, NOW, Client, post

from choirbus import lease, mandate, natsbus, stall

CHANNEL = "proj-b"


def _coordinator(w: World, name: str, seq: int = 3) -> None:  # noqa: F811
    """`name` has proj-b as its home: a member there with a claim of its crown."""
    w.fake.presence[name] = "online"
    w.fake.members.add((CHANNEL, name))
    w.fake.claims.setdefault(CHANNEL, {})[name] = (seq, w.fake.server_now)


@pytest.fixture
def chat(w: World, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """This session holds its home's crown, a mandate of proj-b names that home, and a task there is stuck."""
    claimant(w.fake, NAME_ME, 5)
    w.fake.members.add((CHANNEL, NAME_ME))  # a guest there: a member without a claim

    async def held(_client: Any, now: float | None = None) -> tuple[list[dict[str, str]], set[str]]:
        return [{"id": GUEST, "name": CHANNEL}], set()

    chat = Client()
    chat.work_channel_name = HOME  # type: ignore[attr-defined]
    chat.names[NAME_ME] = "agent-coord"
    chat.guest_posts = [post(21, HUMAN, "TASK · Fix the build · @agent-bob", 60)]
    chat.woken = []  # type: ignore[attr-defined]
    monkeypatch.setattr(mandate, "held", held)
    monkeypatch.setattr(stall, "sink", lambda text: chat.woken.append(text) or True)  # type: ignore[attr-defined]
    monkeypatch.setattr(stall, "waiting", lambda: False)
    return chat


async def _woken(chat: Any, minute: int) -> bool:
    chat.woken.clear()
    await stall.check(chat, NAME_ME, NOW + minute * 60)
    return any(f"- ~{CHANNEL}: task" in text for text in chat.woken)


async def test_a_guest_with_a_reachable_coordinator_of_its_own_is_not_looked_at(w: World, chat: Any) -> None:  # noqa: F811
    _coordinator(w, NAME_A)
    assert lease.guest_crown(CHANNEL) == NAME_A
    assert not await _woken(chat, 0)
    assert "@" not in stall._path(NAME_ME).read_text()  # nothing saved for it


@pytest.mark.parametrize("gone", ["bye", "stale", "away", "no claim", "no member", "no login record"])
async def test_the_holder_steps_in_once_that_coordinator_is_gone(w: World, chat: Any, gone: str) -> None:  # noqa: F811
    _coordinator(w, NAME_A)
    assert not await _woken(chat, 0)
    if gone in ("bye", "away"):
        w.fake.presence[NAME_A] = gone
    elif gone == "stale":
        w.fake.seen_at[NAME_A] = w.fake.server_now - natsbus.PRESENCE_FRESH_SEC - 1
    elif gone == "no claim":
        del w.fake.claims[CHANNEL][NAME_A]
    elif gone == "no member":
        w.fake.members.discard((CHANNEL, NAME_A))
    else:
        kept = w.fake.attestation_of
        w.fake.attestation_of = lambda a: None if a == NAME_A else kept(a)  # type: ignore[method-assign]
    assert lease.guest_crown(CHANNEL) == ""
    assert await _woken(chat, 1)


async def test_the_next_claimant_there_is_its_coordinator(w: World, chat: Any) -> None:  # noqa: F811
    _coordinator(w, NAME_A)
    _coordinator(w, NAME_B, 4)
    w.fake.presence[NAME_A] = "bye"
    assert lease.guest_crown(CHANNEL) == NAME_B
    assert not await _woken(chat, 0)


async def test_a_guest_without_any_claim_is_looked_at(w: World, chat: Any) -> None:  # noqa: F811
    """This session's own crown, of its home, is none there."""
    assert lease.guest_crown(CHANNEL) == ""
    assert await _woken(chat, 0)


async def test_a_guest_whose_crown_cannot_be_read_is_not_judged(w: World, chat: Any) -> None:  # noqa: F811
    """Its saved state is kept, as after any failed read."""
    assert await _woken(chat, 0)
    before = stall._read(NAME_ME, GUEST)
    w.fake.synced = False
    with pytest.raises(RuntimeError):
        lease.guest_crown(CHANNEL)
    assert not await _woken(chat, 300)
    assert stall._read(NAME_ME, GUEST) == before
