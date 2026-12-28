"""RT-6.19 step 6: the stall check and a guest channel of the mandate: its own coordinator, its agents at work and
the posts to them. The crown and the agents there come from the bus, through the session's real port; nothing of
lease is patched."""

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


# --- its agents, as at the home --------------------------------------------------------------------

@pytest.fixture
def agent(w: World, chat: Any) -> str:  # noqa: F811
    """agent-a has proj-b as its home and is no coordinator there: its owner is not the home's (RT-6.53 step 1)."""
    _coordinator(w, NAME_A)
    w.fake.attestations[NAME_A] = natsbus.Attestation("carol", "carol", (("carol", "carol"),), False,
                                                      w.fake.server_now + 3600, home_owner="alice")
    w.fake.owners[NAME_A] = "carol"
    chat.names |= {NAME_A: NAME_A, NAME_B: NAME_B}
    assert lease.guest_crown(CHANNEL) == "" and [r.user_id for r in lease.guest_roster(CHANNEL)] == [NAME_A]
    return NAME_A


@pytest.mark.parametrize("busy", [{"state": "working"}, {"state": "idle", "background": (1, 0)}])
async def test_an_agent_at_work_there_is_activity(w: World, chat: Any, agent: str, busy: dict[str, Any]) -> None:  # noqa: F811
    w.fake.cards[agent] = natsbus.PresenceCard(**busy)
    assert not await _woken(chat, 0)
    w.fake.cards[agent] = natsbus.PresenceCard(state="idle")
    assert not await _woken(chat, 9)
    assert await _woken(chat, 11)


async def test_a_visitor_at_work_is_no_activity_there(w: World, chat: Any, agent: str) -> None:  # noqa: F811
    """This session and any other guest work for their own homes."""
    w.fake.presence[NAME_B] = "online"
    w.fake.members.add((CHANNEL, NAME_B))
    w.fake.homes[NAME_B] = HOME
    w.fake.cards |= {NAME_ME: natsbus.PresenceCard(state="working"), NAME_B: natsbus.PresenceCard(state="working")}
    assert await _woken(chat, 0)


async def test_an_unanswered_post_to_an_agent_there_is_listed(w: World, chat: Any, agent: str) -> None:  # noqa: F811
    chat.guest_posts = [post(31, HUMAN, f"@{agent} which port?", 50)]
    await _woken(chat, 0)
    [text] = chat.woken
    assert f"- ~{CHANNEL}: post " in text and f"next: {agent}" in text
    chat.guest_posts.append(post(32, agent, "4222", -1, root=31))
    await _woken(chat, 60)
    assert chat.woken == []


@pytest.mark.parametrize("cut", ["connected", "synced", "echo"])
async def test_an_agent_there_is_not_gone_while_the_bus_cannot_be_read(
        w: World, chat: Any, agent: str, cut: str) -> None:  # noqa: F811
    """No read, no judgement: its post is neither dropped nor told, and the backoff stands."""
    chat.guest_posts = [post(31, HUMAN, f"@{agent} which port?", 50)]
    await _woken(chat, 0)
    before = stall._read(NAME_ME, GUEST)
    assert before["WAKES"] == 1
    if cut == "echo":
        w.fake.echo_age = natsbus.OWN_ECHO_SEC + 1
    else:
        setattr(w.fake, cut, False)
        with pytest.raises(RuntimeError):
            lease.guest_roster(CHANNEL)
    await _woken(chat, 300)
    assert chat.woken == [] and stall._read(NAME_ME, GUEST) == before
    w.fake.connected = w.fake.synced = True
    w.fake.echo_age = 0.0
    await _woken(chat, 301)
    assert len(chat.woken) == 1 and f"next: {agent}" in chat.woken[0]
