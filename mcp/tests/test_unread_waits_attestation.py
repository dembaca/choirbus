"""RT-6.42 step 9a with RT-6.65 step 4: an entry of a person that cannot be read waits for the session's own attestation as
everything people send does; in doubt it is a no, so past the bound the yes of its person lapses, and nobody else's."""

from __future__ import annotations

import pytest
from test_answers_wait_attestation import STRANGER, TRUSTED, Lane, lane  # noqa: F401 — the fixture
from test_leave_rejoin_live import HOME, world  # noqa: F401 — the fixture

from choirbus import a2a, asks


@pytest.mark.parametrize("who", [TRUSTED, STRANGER])
async def test_a_yes_lapses_while_what_cannot_be_read_waits(lane: Lane, monkeypatch: pytest.MonkeyPatch, who: str) -> None:  # noqa: F811
    lane.looked(monkeypatch)
    await lane.says("yes")
    assert [i["answer"] for i in await lane.read(count=1)] == ["yes"]
    await lane.gone()
    await lane.w.rig.admin.publish(f"bus.hu.{HOME}.{who}", b"{}")
    await lane.past_the_bound()
    kinds = [a2a.ASK_LAPSED] if who == TRUSTED else []
    assert [i["kind"] for i in await lane.read(1.0, count=1)] == kinds and bool(asks.lapsed_asks(lane.w.me)) == bool(kinds)
    await lane.back()
    assert await lane.read(0.5) == [], "told once"
