"""RT-6.62 step 10: the roster shows an agent's `ad-hoc`, and an owner's older host that still wears the crown."""

from __future__ import annotations

from typing import Any

import pytest
from fakes import WORK
from names_world import AGENT_A, AGENT_B, _attest_body, _world
from test_natsbus import T0, _presence_reply, FakeMsg

from choirbus import lease, natsbus, tasks
from choirbus.natsbus import Attestation, PresenceCard, encode_presence


@pytest.fixture(autouse=True)
def _clean_lease() -> Any:
    yield
    lease.use_nats("", None)


def att(owner: str = "alice", home: str = "home", home_owner: str = "alice") -> Attestation:
    return Attestation(owner, owner, (), False, T0 + 900, home=home, home_owner=home_owner)


@pytest.mark.parametrize(("record", "shown"), [
    (att(), "ad-hoc"), (att(owner="bob"), ""), (att(home="other"), ""), (att(home_owner=""), ""), (None, ""),
])
def test_a_stated_pattern_shows_only_for_an_agent_of_the_home_s_owner(record: Attestation | None, shown: str) -> None:
    assert natsbus.home_pattern(PresenceCard(pattern="ad-hoc"), record, "home") == shown
    assert natsbus.home_pattern(PresenceCard(), record, "home") == ""


@pytest.mark.parametrize(("holder", "other", "stated", "despite"), [
    (att(), att(), None, True),
    (att(), att(), "ad-hoc", False),                # the holder states it: its claim is about to be withdrawn
    (att(owner="bob"), att(), None, False),         # another owner's agent keeps its crown's mark
    (att(), att(owner="bob"), None, False),         # another owner's word of `ad-hoc` says nothing
    (None, att(), None, False),
])
def test_the_crown_despite_ad_hoc(holder: Attestation | None, other: Attestation, stated: str | None,
                                  despite: bool) -> None:
    records = {"h": holder, "o": other}
    cards = {"h": PresenceCard(pattern=stated), "o": PresenceCard(pattern="ad-hoc")}
    assert natsbus.crown_despite_adhoc("h", ["h", "o"], cards.__getitem__, records.get, "home") is despite


@pytest.mark.parametrize("adhoc", [True, False])
async def test_the_roster_rows_show_it(adhoc: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    port, bus, inner = await _world(monkeypatch, claims=(AGENT_B,), attested=True)
    for n, who in enumerate((AGENT_A, AGENT_B), 70):
        await bus._on_presence_msg(FakeMsg(f"presence.attest.{who}.v1", _presence_reply(bus, n, n, T0),
                                           _attest_body(who, "home")))
    await bus._on_presence_msg(FakeMsg(f"presence.alice.{AGENT_A}", _presence_reply(bus, 80, 80, T0 + 1),
                                       encode_presence("online", adhoc=adhoc)))
    rows = tasks.roster(await lease.roster_in(inner, WORK, "home"), [], {})  # type: ignore[arg-type]
    by_agent = {r["agent"]: r for r in rows}
    stating, older = by_agent["bb-" + AGENT_A], by_agent[AGENT_B]
    assert stating.get("pattern") == ("ad-hoc" if adhoc else None) and "pattern" not in older
    assert older.get("crown_despite_ad_hoc") is (True if adhoc else None) and older["coordinator"] is True
    assert "crown_despite_ad_hoc" not in stating
