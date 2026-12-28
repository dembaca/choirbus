"""RT-6.19 step 2: the stall check knows an agent by its NATS name, also where the roster shows it by its bridge bot
(`mm-<NATS name>`). The roster comes from the bus, through the session's real port; nothing of lease is patched."""

from __future__ import annotations

from typing import Any

import pytest
from test_crown_nats import HOME, NAME_A, NAME_B, NAME_ME, PREFIX, World, _two, claimant, w  # noqa: F401 — w is the fixture
from test_stall import HUMAN, NOW, Client, post

from choirbus import a2a, lease, mandate, natsbus, server, stall


@pytest.fixture
async def home(w: World, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """This session holds the crown; it and agent-a have a bridge bot, agent-b has none."""
    await _two(w, me_first=True)
    claimant(w.fake, NAME_B, 20, owner="alice")
    w.fake.cards |= {n: natsbus.PresenceCard(state="idle") for n in (NAME_ME, NAME_A, NAME_B)}

    async def held(_client: Any, now: float | None = None) -> tuple[list[dict[str, str]], set[str]]:
        return [], set()

    chat = Client()
    chat.work_channel_name = HOME  # type: ignore[attr-defined]
    chat.names |= {n: n for n in (NAME_ME, NAME_A, NAME_B)}
    chat.woken = []  # type: ignore[attr-defined]
    monkeypatch.setattr(mandate, "held", held)
    monkeypatch.setattr(stall, "sink", lambda text: chat.woken.append(text) or True)  # type: ignore[attr-defined]
    monkeypatch.setattr(stall, "waiting", lambda: False)
    assert {r.username for r in await lease.roster(chat)} == {PREFIX + NAME_ME, PREFIX + NAME_A, NAME_B}  # type: ignore[arg-type]
    return chat


@pytest.mark.parametrize("named", [PREFIX + NAME_A, NAME_A, (PREFIX + NAME_A).upper()])
@pytest.mark.parametrize("answers", [NAME_A, NAME_B, None])
async def test_a_post_is_answered_by_the_agent_it_names(home: Any, named: str, answers: str | None) -> None:
    """By its bridge bot's name or its NATS name; another agent's reply leaves the post open."""
    home.posts = [post(1, HUMAN, f"@{named} which port?", 50)]
    if answers:
        home.posts.append(post(2, answers, "4222", 45, root=1))
    await stall.check(home, NAME_ME, NOW)
    assert len(home.woken) == (answers != NAME_A)
    if home.woken:
        assert f"next: {NAME_A} " in home.woken[0]


async def test_an_agent_that_names_itself_by_its_bot_waits_for_nobody(home: Any) -> None:
    home.posts = [post(1, NAME_A, f"which port does @{PREFIX}{NAME_A} use?", 50)]
    await stall.check(home, NAME_ME, NOW)
    assert home.woken == []


@pytest.mark.parametrize("busy", [{"state": "working"}, {"state": "idle", "background": (1, 0)}])
@pytest.mark.parametrize("who", [NAME_ME, NAME_A, NAME_B])
async def test_only_another_agent_at_work_is_activity(w: World, home: Any, who: str, busy: dict[str, Any]) -> None:  # noqa: F811
    home.posts = [post(1, HUMAN, f"@{NAME_A} which port?", 50)]
    w.fake.cards[who] = natsbus.PresenceCard(**busy)
    await stall.check(home, NAME_ME, NOW)
    assert bool(home.woken) == (who == NAME_ME)


async def test_an_ask_of_an_agent_with_a_bridge_bot_is_reminded(home: Any) -> None:
    """As before: its agent is on the roster, so the ask wakes nobody."""
    home.posts = [post(1, NAME_A, "\U0001F64B @dembaca — **Merge PR #4?**", 50, kind=a2a.ASK)]
    await stall.check(home, NAME_ME, NOW)
    assert home.woken == []


@pytest.mark.parametrize("closer", [NAME_ME, NAME_A])
async def test_only_the_coordinator_closes_a_task_somebody_else_posted(home: Any, closer: str) -> None:
    """RT-6.14 step 3, in the stall check and in coordinator("tasks") alike; both closers have a bridge bot, and
    a 👑 in the text or the props is no authority."""
    home.posts = [post(1, HUMAN, f"TASK · Fix it · @{NAME_B}", 60), post(2, NAME_B, "ACK · on it", 55, root=1),
                  post(3, closer, a2a.with_crown("DONE · merged"), 50, root=1)]
    await stall.check(home, NAME_ME, NOW)
    assert bool(home.woken) == (closer != NAME_ME)
    [row] = await server._tasks(home, home.posts, home.names)
    assert row["status"] == ("done" if closer == NAME_ME else "active")
