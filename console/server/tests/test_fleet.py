"""The fleet reader: subject shapes, ordering by the server's clock,
freshness, the crown rule (RT-6.38) and the wire cards — each fed with
synthetic JetStream ack metadata, exactly the deliveries a live consumer
would make, so no server is needed (the live ones are test_nats_live).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from choirbus.natsbus import (
    MAX_AGE_SEC, NAME_HASH_LEN, PRESENCE_FRESH_SEC, OpenAsk, PresenceCard, crown_candidates, encode_ask_record, encode_claim,
    encode_machine, encode_presence,
)
from console_server.fleet import LAST_POST_SKEW_SEC, Fleet, last_post_at, person_id, short_name


@pytest.fixture(autouse=True)
def _demo_prefix(monkeypatch):
    """The made-up bot prefix these tests' names carry, as CB_CONSOLE_NAME_PREFIXES would set it."""
    from console_server import fleet

    monkeypatch.setattr(fleet, "_name_prefixes", ("agent-demo-",))


def ack(stream: str, consumer: str, sseq: int, cseq: int, ts: float,
        pending: int = 0) -> str:
    return f"$JS.ACK.{stream}.{consumer}.{sseq}.{sseq}.{cseq}.{int(ts * 1e9)}.{pending}"


def presence(agent: str, owner: str = "dion", status: str = "online",
             bot: str = "") -> tuple[str, bytes]:
    return f"presence.{owner}.{agent}", encode_presence(status, bot)


def presence_with(agent: str, card: PresenceCard, owner: str = "dion") -> tuple[str, bytes]:
    """The presence an MCP server with the card's data sends (RT-6.37)."""
    return f"presence.{owner}.{agent}", encode_presence("online", "", "", card)


def atestation(agent: str, owner: str, trusted: list[tuple[str, str]],
               exp: float) -> tuple[str, bytes]:
    body = {"v": 1, "agent": agent,
            "owner": {"anchor": owner, "name": owner},
            "trusted": [{"anchor": a, "name": n} for a, n in trusted],
            "cut": False, "iat": 1, "exp": int(exp)}
    return f"presence.attest.{agent}.v1", json.dumps(body).encode()


def feed(f: Fleet, *rows: tuple[str, bytes, str]) -> None:
    for subject, data, reply in rows:
        f.on_delivery(subject, data, reply, "PRESENCE", "console")


def test_presence_and_freshness_by_the_servers_clock() -> None:
    f = Fleet()
    subject, data = presence("agent-a", "dion", "online")
    assert f.on_delivery(subject, data, ack("PRESENCE", "console", 1, 1, 1000.0),
                         "PRESENCE", "console")
    assert f.state_of("agent-a") == "online"
    # an older message never overrides a newer one
    assert not f.on_delivery(subject, encode_presence("away"),
                              ack("PRESENCE", "console", 1, 1, 900.0),
                              "PRESENCE", "console")
    assert f.state_of("agent-a") == "online"
    # anything without this consumer's JetStream metadata is dropped
    assert not f.on_delivery(subject, encode_presence("away"), None,
                             "PRESENCE", "console")
    # later presence, and the first agent goes stale by the servers clock
    s2, d2 = presence("agent-b", "dion", "online")
    f.on_delivery(s2, d2, ack("PRESENCE", "console", 2, 2, 1090.0),
                  "PRESENCE", "console")
    assert f.state_of("agent-a") == "offline"
    assert f.state_of("agent-b") == "online"
    assert abs(f.server_now - 1090.0) < 0.05


def test_the_last_delivery_stamp_moves_only_on_an_accepted_delivery() -> None:
    f = Fleet()
    subject, data = presence("agent-a", "dion", "online")
    assert f.last_delivery_at == 0.0
    assert not f.on_delivery(subject, data, None, "PRESENCE", "console")  # dropped: no metadata
    assert f.last_delivery_at == 0.0  # a dropped delivery leaves no stamp
    assert f.on_delivery(subject, data, ack("PRESENCE", "console", 1, 1, 1000.0), "PRESENCE", "console")
    assert f.last_delivery_at > 0.0  # the accepted one stamps it


def test_subjects_outside_the_routes_are_dropped_before_any_handler() -> None:
    counted: list[int] = []
    f = Fleet(count=lambda: counted.append(1))
    good = ack("PRESENCE", "console", 1, 1, 1000.0)
    for subject in (
        "presence.dion",                     # too few segments for any route
        "presence.dion.agent-a.extra",        # too many for the presence route, no kind matches
        "presence.strange.dion.agent-a",      # a kind no route knows
        "presence.crown.Dev.agent-a",         # the channel is not CHANNEL_RE's form
        "presence.member.dev._agent",         # the agent is not agent_ok's form
    ):
        assert not f.on_delivery(subject, b"{}", good, "PRESENCE", "console"), subject
    assert counted == []  # no handler ran: the guards dropped them, nothing unreadable was counted


def test_a_subject_outside_the_presence_prefix_is_dropped() -> None:
    """The first segment is `presence_subject`'s own: a delivery for any other subject is no part
    of this view, whatever it carries (#1892, the `_route` guard)."""
    counted: list[int] = []
    f = Fleet(count=lambda: counted.append(1))
    good = ack("PRESENCE", "console", 1, 1, 1000.0)
    for subject in (
        "other.dion.agent-a",             # another prefix, the presence route's own shape
        "stats.import.agent-demo-1",      # another consumer's subject on the same stream
        "Presence.dion.agent-a",          # the prefix is exact, not case-folded
    ):
        assert not f.on_delivery(subject, encode_presence("online"), good, "PRESENCE", "console"), subject
    assert f._presence == {} and counted == []  # no presence taken, no handler reached


@pytest.mark.parametrize("subject, why", [
    # the agent's name, one route at a time (natsbus.agent_ok)
    ("presence.dion._agent", "the presence route's agent"),
    ("presence.crown.dev._agent", "the crown route's agent"),
    ("presence.ask.dev._agent", "the ask route's agent"),
    ("presence.askhint.dev._agent", "the hint route's agent"),
    ("presence.wish.dev._agent", "the wish route's agent"),
    ("presence.role.dev._agent", "the role route's agent"),
    ("presence.machine.dion._agent", "the machine route's agent"),
    ("presence.attest._agent.v1", "the attestation route's agent"),
    # the home's form, one route at a time (natsbus.CHANNEL_RE)
    ("presence.member.Dev.agent-a", "the member route's channel"),
    ("presence.ask.Dev.agent-a", "the ask route's channel"),
    ("presence.askhint.Dev.agent-a", "the hint route's channel"),
    ("presence.wish.Dev.agent-a", "the wish route's channel"),
    ("presence.role.Dev.agent-a", "the role route's channel"),
    # the segment count, one route at a time: a route never reads past its own length
    ("presence.crown.dev.agent-a.x", "the crown route's length"),
    ("presence.member.dev.agent-a.x.y", "the member route's length"),
    ("presence.ask.dev.agent-a.x", "the ask route's length"),
    ("presence.askhint.dev.agent-a.x", "the hint route's length"),
    ("presence.wish.dev.agent-a.x", "the wish route's length"),
    ("presence.role.dev.agent-a.x", "the role route's length"),
    ("presence.machine.dion.agent-a.x", "the machine route's length"),
    ("presence.attest.agent-a.v1.x", "the attestation route's length"),
])
def test_each_route_drops_a_subject_that_breaks_its_own_guard(subject: str, why: str) -> None:
    """The guards stand in the route that reads the token, not in the dispatch: broken one at a
    time, the delivery is dropped before the handler, and nothing unreadable is counted (#1892).
    A three-segment subject is not in the table: `presence.<kind>.<x>` is the presence route's own
    shape, and reads as the presence of `<x>` in `<kind>` — the fall-through as it was."""
    counted: list[int] = []
    f = Fleet(count=lambda: counted.append(1))
    assert not f.on_delivery(subject, b'{"v": 1}', ack("PRESENCE", "console", 1, 1, 1000.0),
                             "PRESENCE", "console"), why
    assert counted == [], why  # the guard dropped it: no handler ran, nothing was counted


def test_a_consumer_made_anew_forgets_the_claims() -> None:
    """#1767: a claim may not be in the replay of a consumer made anew, so the crown goes with it
    — the reset clears `_claims`, and the holder is read from there."""
    f = Fleet()
    s_b, d_b = presence("b", "dion", "online")
    feed(f, (s_b, d_b, ack("PRESENCE", "console", 1, 1, 1000.0)),
            ("presence.crown.dev.b", encode_claim(), ack("PRESENCE", "console", 2, 2, 1001.0)))
    assert f.holder_of("dev") == "b"
    anew = f"$JS.ACK.PRESENCE.console.1.10.1.{int(1002.0 * 1e9)}.0"
    f.on_delivery(s_b, d_b, anew, "PRESENCE", "console", anew=True)
    assert f.holder_of("dev") is None


def test_a_consumer_made_anew_forgets_the_claim_books() -> None:
    """`_claim_at` is the claim's place in the order and `_claim_seen` its newest renewal; both
    decide the crown with it, so neither may survive the reset of a consumer made anew (#1767)."""
    f = Fleet()
    s_b, d_b = presence("b", "dion", "online")
    feed(f, (s_b, d_b, ack("PRESENCE", "console", 1, 1, 1000.0)),
            ("presence.crown.dev.b", encode_claim(), ack("PRESENCE", "console", 2, 2, 1001.0)),
            # a renewal keeps the place and moves the newest renewal (RT-6.38 step 1)
            ("presence.crown.dev.b", encode_claim(since=1001.0), ack("PRESENCE", "console", 3, 3, 1030.0)))
    assert f._claim_at == {("dev", "b"): 1001.0}
    assert f._claim_seen == {("dev", "b"): 1030.0}
    anew = f"$JS.ACK.PRESENCE.console.1.10.1.{int(1040.0 * 1e9)}.0"
    f.on_delivery(s_b, d_b, anew, "PRESENCE", "console", anew=True)
    assert f._claim_at == {} and f._claim_seen == {}


def test_an_anew_first_delivery_with_nothing_pending_ends_synced() -> None:
    """The reset runs before the synced mark, so a consumer made anew whose first delivery has
    nothing pending is in step, not out of it — and its forgotten claims stay forgotten
    (`d17533837`'s order, measured there for #1892)."""
    f = Fleet()
    s_b, d_b = presence("b", "dion", "online")
    feed(f, ("presence.crown.dev.b", encode_claim(), ack("PRESENCE", "console", 2, 2, 1000.0, 3)))
    assert not f.synced and f.last_sync_at is None  # two more behind: not caught up yet
    anew = f"$JS.ACK.PRESENCE.console.1.10.1.{int(1002.0 * 1e9)}.0"  # nothing pending
    assert f.on_delivery(s_b, d_b, anew, "PRESENCE", "console", anew=True)
    assert f.synced is True and f.last_sync_at is not None
    assert f._claims == {}  # the reset ran first, and did not undo the mark


def test_an_acked_delivery_no_route_takes_still_stamps() -> None:
    """The stamp and the server clock move before the route: a delivery no route takes still
    proves the consumer alive, which is what the /healthz floor reads (#108, #1892)."""
    f = Fleet()
    assert not f.on_delivery("other.dev.agent-a", b"{}",
                             ack("PRESENCE", "console", 3, 3, 1100.0), "PRESENCE", "console")
    assert f.last_delivery_at > 0.0
    assert abs(f.server_now - 1100.0) < 0.5


def test_an_anew_delivery_no_route_takes_still_resets() -> None:
    """The reset stands before the route too: a consumer made anew forgets its claims even where
    the delivery it replays is no route's (it may be the only one the new consumer delivers)."""
    f = Fleet()
    feed(f, ("presence.crown.dev.b", encode_claim(), ack("PRESENCE", "console", 2, 2, 1000.0)))
    assert f._claims
    assert not f.on_delivery("other.dev.agent-a", b"{}",
                             ack("PRESENCE", "console", 3, 3, 1100.0, 2), "PRESENCE", "console", anew=True)
    assert f._claims == {} and f.synced is False  # two still behind: the reset left the mark unset


def test_a_member_record_that_cannot_be_read_is_counted_and_not_kept() -> None:
    """`_on_member` decodes the record before it keeps anything (#1892 moved `decode_claim` in
    there): a body outside the rules is counted and the membership stands as it was."""
    counted: list[int] = []
    f = Fleet(count=lambda: counted.append(1))
    subject = "presence.member.dev.agent-a"
    assert not f.on_delivery(subject, b"not a record", ack("PRESENCE", "console", 1, 1, 1000.0),
                             "PRESENCE", "console")
    assert counted == [1] and f._members == {}
    assert f.on_delivery(subject, b'{"v": 1}', ack("PRESENCE", "console", 2, 2, 1001.0),
                         "PRESENCE", "console")
    assert f.is_member("dev", "agent-a")


def test_an_attestation_outside_v1_or_older_than_the_kept_one_is_dropped() -> None:
    f = Fleet()
    subject, data = atestation("agent-a", "dion", [("dion", "dion")], exp=2000.0)
    assert f.on_delivery(subject, data, ack("PRESENCE", "console", 1, 1, 1000.0), "PRESENCE", "console")
    # an older redelivery of the same record changes nothing and says so
    assert not f.on_delivery(subject, data, ack("PRESENCE", "console", 1, 1, 900.0), "PRESENCE", "console")
    # another version of the record is not this route's
    assert not f.on_delivery("presence.attest.agent-a.v2", data,
                             ack("PRESENCE", "console", 2, 2, 1100.0), "PRESENCE", "console")


def test_an_older_member_record_is_dropped_and_says_so() -> None:
    f = Fleet()
    subject = "presence.member.dev.agent-a"
    assert f.on_delivery(subject, b'{"v": 1}', ack("PRESENCE", "console", 2, 2, 1002.0), "PRESENCE", "console")
    assert not f.on_delivery(subject, b'{"v": 1}', ack("PRESENCE", "console", 1, 1, 1001.0), "PRESENCE", "console")


def test_bye_is_offline_and_cards_mark_unknown() -> None:
    f = Fleet()
    subject, data = presence("agent-demo-a1b2c3", "dion", "bye")
    feed(f, (subject, data, ack("PRESENCE", "console", 1, 1, 1000.0)))
    (s_att, d_att) = atestation("agent-demo-a1b2c3", "dion",
                                 [("dion", "dion")], exp=2000.0)
    feed(f, (s_att, d_att, ack("PRESENCE", "console", 2, 2, 1001.0)))
    s_m, d_m = "presence.member.dev.agent-demo-a1b2c3", b'{"v": 1}'
    feed(f, (s_m, d_m, ack("PRESENCE", "console", 3, 3, 1002.0)))
    cards = f.cards()
    assert len(cards) == 1
    card = cards[0]
    assert card["state"] == "offline"
    assert card["name"] == "agent-demo-a1b2c3"
    assert card["displayName"] == "a1b2c3"
    assert short_name("agent-demo-a1b2c3") == "a1b2c3"  # the prefix the fixture sets
    assert card["for"] == "dion"       # from the attestation
    assert card["trusts"] == ["dion"]  # from the attestation
    assert card["home"] == "dev"
    # what a NATS home does not carry is unknown, never guessed as zero
    assert card["ctx"] is None
    assert card["model"] == ""
    assert card["openAsks"] is None  # unknown, never 0
    assert card["helloPostId"] == ""


def test_crown_minimum_by_itself() -> None:
    # the rule itself is natsbus's, pinned in its own tests; here only the
    # reading path: a claim cannot crown without presence (NatsBus's
    # holder rule: the lowest fresh claim, presence and not bye)
    f = Fleet()
    feed(f, ("presence.crown.dev.b", b'{"v": 1}',
              ack("PRESENCE", "console", 5, 5, 1000.0)))
    assert f.holder_of("dev") is None
    s_b, d_b = presence("b", "dion", "online")
    feed(f, (s_b, d_b, ack("PRESENCE", "console", 6, 6, 1001.0)))
    # claimed and fresh: the crown of the channel, as NatsBus reads the rule
    assert f.holder_of("dev") == "b"
    feed(f, ("presence.member.dev.b", b'{"v": 1}',
              ack("PRESENCE", "console", 7, 7, 1002.0)))
    assert f.holder_of("dev") == "b"
    # the member subject makes the card crown-marked and homes it
    (card,) = f.cards()
    assert card["crown"] is True
    assert card["home"] == "dev"
    assert card["role"] == "coordinator"  # #352: the claims' holder, not a hard-coded member


def test_attested_owner_names_the_agent() -> None:
    f = Fleet()
    s, d = presence("b", "dion", "online")
    feed(f, (s, d, ack("PRESENCE", "console", 1, 1, 1000.0)))
    (card,) = f.cards()
    assert card["for"] == "dion"  # the owner token of the presence subject
    s_att, d_att = atestation("b", "somebody-else", [], exp=2000.0)
    feed(f, (s_att, d_att, ack("PRESENCE", "console", 2, 2, 1001.0)))
    (card,) = f.cards()
    assert card["for"] == "somebody-else"  # the newer attestation wins
    # expired: falls back to the presence owner
    s_att2, d_att2 = atestation("b", "third", [], exp=999.0)
    feed(f, (s_att2, d_att2, ack("PRESENCE", "console", 3, 3, 1002.0)))
    (card,) = f.cards()
    assert card["for"] == "dion"


def test_a_silent_stream_ages_the_lone_agent_out() -> None:
    """#108's bug: with no further deliveries the console's clock stood
    still, so a killed lone agent stayed online with its crown. The
    wall-clock floor ages presence past PRESENCE_FRESH_SEC on its own:
    offline, and the crown drops with it."""
    f = Fleet()
    subject, data = presence("lone-agent", "dion", "online")
    feed(f, (subject, data, ack("PRESENCE", "console", 1, 1, 1000.0)))
    feed(f, ("presence.member.dev.lone-agent", b'{"v": 1}',
              ack("PRESENCE", "console", 2, 2, 1001.0)))
    feed(f, ("presence.crown.dev.lone-agent", b'{"v": 1}',
              ack("PRESENCE", "console", 3, 3, 1002.0)))
    assert f.state_of("lone-agent") == "online"
    assert f.holder_of("dev") == "lone-agent"

    # the stream goes silent, and only the monotonic clock moves:
    # backdate the monotonic stamp so the floor sits far past the
    # freshness window (the test does not really wait 90 s)
    staged = f.last_server_now_wall
    assert staged is not None
    f.last_server_now_wall = (staged[0], staged[1] - 10000)
    assert f.state_of("lone-agent") == "offline"
    assert f.holder_of("dev") is None
    (card,) = f.cards()
    assert card["state"] == "offline" and card["crown"] is False

    # Fable's point: a jump of the host's wall clock changes nothing —
    # the floor counts monotonic time only; the agent stays offline (no
    # revival through a backwards jump) and an online one before the
    # window is what the next delivery says, not the wall
    fresh = Fleet()
    subject, data = presence("alive-agent", "dion", "online")
    feed(fresh, (subject, data, ack("PRESENCE", "console", 1, 1, 1000.0)))
    # a monotonic stamp just taken: the floor is the raw stamp, so the
    # agent is fresh no matter what happens to the wall
    assert fresh.state_of("alive-agent") == "online"
    assert abs(fresh.server_now - 1000.0) < 0.05


def test_a_replay_of_old_stamps_does_not_revive_the_aged() -> None:
    """Fable's replay probe: silence ages the lone agent out, and the
    reconnect's replay re-delivers the same old stamps — the floor must
    not re-anchor on them (the crown stays gone, the agent offline)."""
    f = Fleet()
    subject, data = presence("lone-agent", "dion", "online")
    feed(f, (subject, data, ack("PRESENCE", "console", 1, 1, 1000.0)))
    feed(f, ("presence.member.dev.lone-agent", b'{"v": 1}',
              ack("PRESENCE", "console", 2, 2, 1001.0)))
    feed(f, ("presence.crown.dev.lone-agent", b'{"v": 1}',
              ack("PRESENCE", "console", 3, 3, 1002.0)))
    # silence ages it out (the monotonic backdate of the other test)
    staged = f.last_server_now_wall
    f.last_server_now_wall = (staged[0], staged[1] - 10000)
    assert f.state_of("lone-agent") == "offline"
    assert f.holder_of("dev") is None
    # the replay after the reconnect: a NEW consumer re-delivers the last
    # message per subject (higher consumer sequence, the same old stamps)
    # — the floor must not re-anchor on the old stamp, and the lone agent
    # stays offline; the consumer-made-anew reset forgets the claims, so
    # the crown is gone for either reason, both honest
    for i, (sub, dat, ts) in enumerate((
            (subject, data, 1000.0),
            ("presence.member.dev.lone-agent", b'{"v": 1}', 1001.0),
            ("presence.crown.dev.lone-agent", b'{"v": 1}', 1002.0))):
        f.on_delivery(sub, dat, ack("PRESENCE", "console", 10 + i, 20 + i, ts),
                      "PRESENCE", "console")
    assert f.state_of("lone-agent") == "offline"
    assert f.holder_of("dev") is None  # offline, and the claim re-delivered is older
    # a genuinely newer heartbeat re-anchors presence — and a genuinely
    # newer crown claim with it revives the crown (fresh claim on record)
    assert f.on_delivery(subject, data,
                         ack("PRESENCE", "console", 14, 24, 11000.0),
                         "PRESENCE", "console")
    assert f.state_of("lone-agent") == "online"
    assert f.on_delivery("presence.crown.dev.lone-agent", b'{"v": 1}',
                          ack("PRESENCE", "console", 15, 25, 11001.0),
                          "PRESENCE", "console")
    assert f.holder_of("dev") == "lone-agent"


def test_a_wall_clock_step_moves_nothing(monkeypatch) -> None:
    """Fable's pin: the floor counts monotonic time — swap the two
    `time.monotonic()` calls for `time.time()` (the mutants) and this is
    the test that goes red: a wall step of +3600 s via a patched
    `time.time` must not age a fresh agent out, and a step back must not
    revive an aged one."""
    import time as _time
    import console_server.fleet as fleet_mod

    fresh = Fleet()
    subject, data = presence("fresh-agent", "dion", "online")
    feed(fresh, (subject, data, ack("PRESENCE", "console", 1, 1, 1000.0)))
    staged = fresh.last_server_now_wall
    real_mono = _time.monotonic()

    # the floor reads time.monotonic (fleet source): patch time.time's
    # step away — the agent stays fresh
    monkeypatch.setattr(fleet_mod.time, "time", lambda: _time.time() + 3600.0)
    assert fresh.state_of("fresh-agent") == "online"  # +1 h of wall: nothing

    # the mutant's face: a backdated wall must not revive the aged
    aged = Fleet()
    feed(aged, (presence("aged-agent", "dion", "online")[0],
                presence("aged-agent", "dion", "online")[1],
                ack("PRESENCE", "console", 1, 1, 1000.0)))
    staged = aged.last_server_now_wall
    aged.last_server_now_wall = (staged[0], real_mono - 10000)
    monkeypatch.setattr(fleet_mod.time, "time", lambda: _time.time() - 3600.0)
    assert aged.state_of("aged-agent") == "offline"  # -1 h of wall: nothing

    monkeypatch.undo()
    # and the true face for comparison: monotonic elapsed does age it
    assert aged.state_of("aged-agent") == "offline"


def test_the_attestation_expires_by_the_floored_clock() -> None:
    """The attestation's expiry reads the floored clock too: silent
    aging expires it (the card falls back to the presence owner), and a
    fresh delivery keeps it."""
    f = Fleet()
    s_b, d_b = presence("b", "dion", "online")
    feed(f, (s_b, d_b, ack("PRESENCE", "console", 1, 1, 1000.0)))
    s_att, d_att = atestation("b", "somebody-else", [], exp=1010.0)
    feed(f, (s_att, d_att, ack("PRESENCE", "console", 2, 2, 1001.0)))
    (card,) = f.cards()
    assert card["for"] == "somebody-else"
    # silence past the attestation's exp: the floored clock expires it
    staged = f.last_server_now_wall
    f.last_server_now_wall = (staged[0], staged[1] - 10000)
    (card,) = f.cards()
    assert card["for"] == "dion"  # fell back to the presence owner


def test_cards_show_the_bot_name_the_presence_states_not_the_bus_id() -> None:
    """The console pilot's finding: every card showed the agent's name on the bus
    (`agent-` and 26 characters of hash) and nobody could match it to
    coordinator("who"). The presence an MCP server publishes in a NATS home
    states the bot's username beside its id (natsbus.encode_presence, sent by
    NatsBus each heartbeat): the card shows it, the bus name stays the key."""
    from choirbus.natsbus import agent_name, owner_token
    f = Fleet()
    one = agent_name("dion", "UHOSTONE")
    two = agent_name("dion", "UHOSTTWO")
    assert len(one) == NAME_HASH_LEN  # no prefix (#274)
    for seq, (agent, bot, label) in enumerate([
            (one, "pxcexeco5fbwmjxqzt3r1ah9yc", "agent-demo-716d72"),
            (two, "q1w2e3r4t5y6u7i8o9p0a1s2d3", "agent-himalia-nats-pilo-772844")], 1):
        feed(f, (f"presence.{owner_token('dion')}.{agent}",
                 encode_presence("online", bot, label), ack("PRESENCE", "console", seq, seq, 100.0 + seq)))
    cards = {c["name"]: c for c in f.cards()}
    assert cards[one]["displayName"] == "agent-demo-716d72"
    assert cards[two]["displayName"] == "agent-himalia-nats-pilo-772844"
    # not on the wire the console reads: shown as unknown, never guessed
    assert cards[one]["harness"] is None and cards[one]["model"] == ""
    assert cards[one]["task"] == "" and cards[one]["openAsks"] is None


def name_presence(agent: str, status: str, label: str, seq: int,
                  at: float) -> tuple[str, bytes, str]:
    return (f"presence.dion.{agent}", encode_presence(status, "", label),
            ack("PRESENCE", "console", seq, seq, at))


def test_a_name_two_agents_state_is_shown_for_neither() -> None:
    """The username is the agent's own statement: one another known card
    states too names neither card (each shows its bus name), and a name A
    held stays contested after A said bye."""
    f = Fleet()
    feed(f, name_presence("agent-a", "online", "agent-same", 1, 100.0))
    feed(f, name_presence("agent-b", "online", "agent-same", 2, 101.0))
    cards = {c["name"]: c for c in f.cards()}
    assert cards["agent-a"]["displayName"] == "agent-a"
    assert cards["agent-b"]["displayName"] == "agent-b"
    feed(f, name_presence("agent-a", "bye", "agent-same", 3, 102.0))
    cards = {c["name"]: c for c in f.cards()}
    assert cards["agent-b"]["displayName"] == "agent-b"  # a name A held stays contested
    assert cards["agent-a"]["displayName"] == "agent-a"
    # a presence without the name (an older MCP server) shows the bus name
    feed(f, ("presence.dion.agent-c", encode_presence("online"),
             ack("PRESENCE", "console", 4, 4, 103.0)))
    assert f.card("agent-c")["displayName"] == "agent-c"


def test_a_shared_name_is_stated_and_marked_never_confirmed() -> None:
    """#199: an agent whose stated name another card states too showed only its
    bus id. The card now carries the stated name beside the confirmed one,
    marked as shared, so the console shows the name with the mark; the
    confirmed `displayName` stays the bus name, as before."""
    f = Fleet()
    feed(f, name_presence("agent-a", "online", "agent-same", 1, 100.0))
    assert f.card("agent-a")["statedName"] == "agent-same"
    assert f.card("agent-a")["nameShared"] is False
    feed(f, name_presence("agent-b", "online", "agent-same", 2, 101.0))
    for agent in ("agent-a", "agent-b"):
        card = f.card(agent)
        assert card["statedName"] == "agent-same"
        assert card["nameShared"] is True
        assert card["displayName"] == agent  # never confirmed while shared
    # no name stated: none to show, nothing shared
    feed(f, ("presence.dion.agent-c", encode_presence("online"),
             ack("PRESENCE", "console", 3, 3, 102.0)))
    assert f.card("agent-c")["statedName"] == ""
    assert f.card("agent-c")["nameShared"] is False


def test_stating_another_agents_bus_name_counts_as_shared() -> None:
    """Fable's point on #199: a username that is another card's name on the
    bus, full or short, is no confirmed name either."""
    f = Fleet()
    feed(f, name_presence("agent-demo-a1b2c3", "online", "", 1, 100.0))
    feed(f, name_presence("agent-b", "online", "agent-demo-a1b2c3", 2, 101.0))
    feed(f, name_presence("agent-c", "online", "a1b2c3", 3, 102.0))
    for agent in ("agent-b", "agent-c"):
        card = f.card(agent)
        assert card["nameShared"] is True
        assert card["displayName"] == agent
    feed(f, name_presence("agent-d", "online", "agent-own-name", 4, 103.0))
    assert f.card("agent-d")["nameShared"] is False
    assert f.card("agent-d")["displayName"] == "agent-own-name"


def test_an_impostor_after_a_bye_takes_no_name() -> None:
    """Fable's point: once A says bye, B stating A's username shows it on
    neither card, not on B's alone."""
    f = Fleet()
    feed(f, name_presence("agent-a", "online", "agent-demo-716d72", 1, 100.0))
    assert f.card("agent-a")["displayName"] == "agent-demo-716d72"
    feed(f, name_presence("agent-a", "bye", "agent-demo-716d72", 2, 101.0))
    feed(f, name_presence("agent-b", "online", "agent-demo-716d72", 3, 102.0))
    assert f.state_of("agent-a") == "offline"
    assert f.card("agent-b")["displayName"] == "agent-b"
    assert f.card("agent-a")["displayName"] == "agent-a"


def test_an_impostor_after_a_goes_stale_takes_no_name() -> None:
    """No bye: A misses its heartbeats past the freshness window and is
    offline by the server's clock; B stating its name still shows it on
    neither card."""
    f = Fleet()
    feed(f, name_presence("agent-a", "online", "agent-demo-716d72", 1, 100.0))
    feed(f, name_presence("agent-b", "online", "agent-demo-716d72", 2,
                          100.0 + PRESENCE_FRESH_SEC + 10))
    assert f.state_of("agent-a") == "offline"
    assert f.card("agent-b")["displayName"] == "agent-b"
    assert f.card("agent-a")["displayName"] == "agent-a"


def test_the_name_returns_only_once_its_holder_is_pruned() -> None:
    """A's presence leaves the view only past the stream's 24 h: from then on
    B's statement is the only one and its card shows the name."""
    f = Fleet()
    feed(f, name_presence("agent-a", "online", "agent-same", 1, 100.0))
    feed(f, name_presence("agent-b", "online", "agent-same", 2, 200.0))
    late = 100.0 + MAX_AGE_SEC - 100
    feed(f, name_presence("agent-b", "online", "agent-same", 3, late))
    assert f.card("agent-b")["displayName"] == "agent-b"  # A still held: contested
    feed(f, name_presence("agent-b", "online", "agent-same", 4, 100.0 + MAX_AGE_SEC + 10))
    assert f.card("agent-a") is None  # pruned with its presence
    assert f.card("agent-b")["displayName"] == "agent-same"


def test_the_card_states_what_the_presence_states() -> None:
    """RT-6.37: harness, model, task, branch and open asks come from the
    presence, bounded on decode as on encode; self-stated, shown as text."""
    f = Fleet()
    card = PresenceCard(harness="opencode", model="GLM 5.3", task="review #118",
                        branch="console-card-data", asks=2)
    feed(f, (*presence_with("agent-a", card), ack("PRESENCE", "console", 1, 1, 1000.0)))
    c = f.card("agent-a")
    assert c is not None
    assert (c["harness"], c["model"], c["task"], c["branch"], c["openAsks"]) == \
        ("opencode", "GLM 5.3", "review #118", "console-card-data", 2)
    assert c["asksForOperator"] is None  # the presence counts asks, not whose
    # a later presence replaces the card's data, never merges it
    feed(f, (*presence_with("agent-a", PresenceCard(harness="opencode", asks=0)),
             ack("PRESENCE", "console", 2, 2, 1010.0)))
    c = f.card("agent-a")
    assert c is not None
    assert (c["model"], c["task"], c["branch"], c["openAsks"]) == ("", "", None, 0)
    # a body no MCP server makes: each field bounded, the bad ones unknown
    raw = json.dumps({"v": 1, "status": "online", "harness": "<b>x</b>",
                      "model": "m" * 900, "task": "a\nb\x1b", "branch": "x y",
                      "asks": True}).encode()
    feed(f, ("presence.dion.agent-a", raw, ack("PRESENCE", "console", 3, 3, 1020.0)))
    c = f.card("agent-a")
    assert c is not None
    assert (c["harness"], c["model"], c["task"], c["branch"], c["openAsks"]) == \
        ("other", "m" * 64, "a b", None, None)


def test_the_card_names_the_hello_post_and_the_capabilities_the_presence_states() -> None:
    """#352: the presence's `hello` (the HELLO post in the home, a NATS post id) and
    `capabilities` (the last announce's names) fill the drawer; a bad id is none, and a member
    without the crown is a member."""
    f = Fleet()
    card = PresenceCard(harness="claude-code", hello="n1:dev:4211", capabilities="gh, docker,  lab ")
    feed(f, (*presence_with("agent-a", card), ack("PRESENCE", "console", 1, 1, 1000.0)))
    c = f.card("agent-a")
    assert c is not None
    # no home known yet: no HELLO post, since its channel cannot be checked as the agent's home
    assert (c["helloPostId"], c["capabilities"], c["role"]) == ("", ["gh", "docker", "lab"], "member")
    feed(f, ("presence.member.dev.agent-a", b'{"v": 1}', ack("PRESENCE", "console", 9, 9, 1001.0)))
    c = f.card("agent-a")
    assert c is not None and c["home"] == "dev" and c["helloPostId"] == "n1:dev:4211"
    # a HELLO post of another channel than the agent's home is none (cqv6's review of #798)
    feed(f, (*presence_with("agent-a", PresenceCard(hello="n1:ops:7")), ack("PRESENCE", "console", 10, 10, 1002.0)))
    c = f.card("agent-a")
    assert c is not None and c["helloPostId"] == ""
    raw = json.dumps({"v": 1, "status": "online", "hello": "n1:@dm:7", "capabilities": "a\nb"}).encode()
    feed(f, ("presence.dion.agent-a", raw, ack("PRESENCE", "console", 2, 2, 1010.0)))
    c = f.card("agent-a")
    assert c is not None
    assert (c["helloPostId"], c["capabilities"]) == ("", ["a b"])


def test_an_older_mcp_server_leaves_the_card_unknown() -> None:
    """RT-6.37: a presence without the card's data (an MCP server before it)
    leaves every field unknown: the app shows n/a, never 0 or empty."""
    f = Fleet()
    feed(f, (*presence("agent-a"), ack("PRESENCE", "console", 1, 1, 1000.0)))
    c = f.card("agent-a")
    assert c is not None
    assert (c["harness"], c["model"], c["task"], c["branch"], c["openAsks"]) == \
        (None, "", "", None, None)
    assert c["lastPostAt"] is None
    assert (c["helloPostId"], c["capabilities"]) == ("", [])


def test_the_last_post_is_the_presences_word_bounded_by_its_time() -> None:
    """RT-6.37 step 6: the presence's `last_post` (epoch seconds) becomes `lastPostAt`
    in ms; a time a little past the presence that states it is that presence's time, one
    beyond the skew or out of the encoder's bounds is unknown (null), never 0. (The
    operator here owns the agent: see the next test for everyone else.)"""
    f = Fleet()
    feed(f, (*attestation_of(AGENT_A, "dion", "dion"), ack("PRESENCE", "console", 1, 1, 1763980750.0)))
    feed(f, (*presence_with(AGENT_A, PresenceCard(last_post=1763980700)),
             ack("PRESENCE", "console", 2, 2, 1763980760.0)))
    c = f.card(AGENT_A, "dion")
    assert c is not None and c["lastPostAt"] == 1763980700_000
    feed(f, (*presence_with(AGENT_A, PresenceCard(last_post=1763980800)),
             ack("PRESENCE", "console", 3, 3, 1763980770.0)))
    c = f.card(AGENT_A, "dion")
    assert c is not None and c["lastPostAt"] == 1763980770_000
    feed(f, (*presence_with(AGENT_A, PresenceCard(last_post=1763980770 + LAST_POST_SKEW_SEC + 11)),
             ack("PRESENCE", "console", 4, 4, 1763980780.0)))
    c = f.card(AGENT_A, "dion")
    assert c is not None and c["lastPostAt"] is None
    for i, bad in enumerate(('"1763980700"', "1763980700.5", "true", "1763980700000", "-5")):
        raw = ('{"v":1,"status":"online","last_post":%s}' % bad).encode()
        feed(f, (f"presence.dion.{AGENT_A}", raw,
                 ack("PRESENCE", "console", 5 + i, 5 + i, 1763980790.0 + i)))
        c = f.card(AGENT_A, "dion")
        assert c is not None and c["state"] != "offline" and c["lastPostAt"] is None, bad
    assert last_post_at(None, 1e9) is None and last_post_at(1_600_000_000, 1.7e9) == 1_600_000_000_000


def test_the_hello_time_is_the_stated_bus_start_not_the_presences_time() -> None:
    """RT-6.37 step 6, RT-6.43 (#367): `helloAt` is the `since` the presence states (when the
    agent's bus started), in ms, and stays put while newer presences come; a presence that
    states none (an older MCP server) gives null, never the presence's own time; one beyond
    the skew past its presence is null too."""
    f = Fleet()
    feed(f, (*presence(AGENT_A), ack("PRESENCE", "console", 1, 1, 1763980760.0)))
    c = f.card(AGENT_A)
    assert c is not None and c["helloAt"] is None
    feed(f, (*presence_with(AGENT_A, PresenceCard(since=1763980000)),
             ack("PRESENCE", "console", 2, 2, 1763980770.0)))
    feed(f, (*presence_with(AGENT_A, PresenceCard(since=1763980000)),
             ack("PRESENCE", "console", 3, 3, 1763981900.0)))
    c = f.card(AGENT_A)
    assert c is not None and c["helloAt"] == 1763980000_000
    feed(f, (*presence_with(AGENT_A, PresenceCard(since=1763981910 + LAST_POST_SKEW_SEC + 1)),
             ack("PRESENCE", "console", 4, 4, 1763981910.0)))
    c = f.card(AGENT_A)
    assert c is not None and c["helloAt"] is None


def test_an_idle_agents_renewed_empty_record_keeps_its_home() -> None:
    """RT-6.43 step 5 (#367): an idle agent renews its empty ask record every ASK_RENEW_SEC;
    the record's subject keeps naming its home past ASK_VALID_SEC, though a guest channel
    sorts first. Without the renewal the record runs out and the first membership answers."""
    from choirbus.natsbus import ASK_RENEW_SEC, ASK_VALID_SEC, encode_ask_record, encode_claim

    f = Fleet()
    feed(f,
         (*presence(AGENT_A), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (f"presence.member.alpha.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 2, 2, 1001.0)),
         (f"presence.member.zeta.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 3, 3, 1002.0)))
    seq, at = 4, 1003.0
    while at < 1003.0 + 2 * ASK_VALID_SEC:
        assert f.on_delivery(f"presence.ask.zeta.{AGENT_A}", encode_ask_record([], int(at)),
                             ack("PRESENCE", "console", seq, seq, at), "PRESENCE", "console")
        feed(f, (*presence(AGENT_A), ack("PRESENCE", "console", seq + 1, seq + 1, at + 1)))
        assert (f.home_of(AGENT_A), f.guests_of(AGENT_A)) == ("zeta", ["alpha"]), at
        seq, at = seq + 2, at + ASK_RENEW_SEC
    # no renewal any more (an MCP server before #367 renewed none while idle): it runs out
    feed(f, (*presence(AGENT_A), ack("PRESENCE", "console", seq, seq, at - ASK_RENEW_SEC + ASK_VALID_SEC + 1)))
    assert f.home_of(AGENT_A) == "alpha"


def test_the_post_mark_stands_still_while_the_agents_clock_runs_ahead() -> None:
    """#1644, RT-6.43 step 16: one post, stated 60 s ahead of the server's clock. `lastPostAt` moves with
    each presence until the clock is there; the mark, which lights the agent, does not."""
    f = Fleet()
    feed(f, (*attestation_of(AGENT_A, "dion", "dion"), ack("PRESENCE", "console", 1, 1, 1763980700.0)))
    seen = []
    for i, at in enumerate((1763980710.0, 1763980740.0)):
        feed(f, (*presence_with(AGENT_A, PresenceCard(last_post=1763980770)),
                 ack("PRESENCE", "console", 2 + i, 2 + i, at)))
        card = f.card(AGENT_A, "dion")
        assert card is not None
        seen.append((card["lastPostAt"], card["postMark"]))
    assert seen == [(1763980710_000, 1763980770), (1763980740_000, 1763980770)]


def test_the_posts_of_the_day_and_the_curve_are_the_presences_and_none_offline() -> None:
    """#1644, RT-6.43 step 17: `posts24h` and `postCurve` as the presence states them; unknown from an older MCP
    server, a flat curve without a post in the last hour, and none once the agent is offline."""
    f = Fleet()
    feed(f, (*attestation_of(AGENT_A, "dion", "dion"), ack("PRESENCE", "console", 1, 1, 1763980700.0)))

    def shown(seq: int, card: PresenceCard, status: str = "online") -> tuple[Any, Any]:
        feed(f, (f"presence.dion.{AGENT_A}", encode_presence(status, "", "", card),
                 ack("PRESENCE", "console", seq, seq, 1763980700.0 + seq)))
        got = f.card(AGENT_A, "dion")
        assert got is not None
        return got["posts24h"], got["postCurve"]

    assert shown(2, PresenceCard(posts=37, post_curve="0000120z0001")) == (37, [0, 0, 0, 0, 1, 2, 0, 35, 0, 0, 0, 1])
    assert shown(3, PresenceCard(posts=36)) == (36, [0] * 12)
    assert shown(4, PresenceCard(posts=0)) == (0, [0] * 12)
    assert shown(5, PresenceCard(harness="pi")) == (None, None)
    assert shown(6, PresenceCard(post_curve="0000120z0001")) == (None, None)
    assert shown(7, PresenceCard(posts=37), status="bye") == (None, None)


def test_the_last_post_shows_only_on_own_or_trusted_cards() -> None:
    """RT-6.37 step 6, ADR-015 point 6 (the owner's decision of 2026-11-27, #201): the
    presence carries the last post for every reader, but the console puts it only on the
    cards of agents whose fresh attestation names the operator as owner or trusted
    (Fleet.own_or_trusted, as the per-agent numbers); every other card, and every card
    before the login's own record gave the anchor, has null. The other fields stay."""
    own, trusting, other, bare = (f"agent-{c * 26}" for c in "abcd")
    f = Fleet()
    feed(f, (*attestation_of(own, "dion", "dion"), ack("PRESENCE", "console", 1, 1, 1_699_999_000.0)),
         (*atestation(trusting, "carol", [("dion", "dion")], 1e12),
          ack("PRESENCE", "console", 2, 2, 1_699_999_000.0)),
         (*atestation(other, "erin", [("carol", "carol")], 1e12),
          ack("PRESENCE", "console", 3, 3, 1_699_999_000.0)))
    for i, agent in enumerate((own, trusting, other, bare)):
        feed(f, (*presence_with(agent, PresenceCard(task="t", last_post=1_600_000_000, posts=3)),
                 ack("PRESENCE", "console", 10 + i, 10 + i, 1_700_000_000.0)))
    shown = {c["name"]: c["lastPostAt"] for c in f.cards("dion")}
    assert shown == {own: 1_600_000_000_000, trusting: 1_600_000_000_000, other: None, bare: None}
    for anchor in (None, "", "-", "dion-not"):
        assert {c["lastPostAt"] for c in f.cards(anchor)} == {None}, anchor
    # the light's marks (#1644) go with it: another owner's agent has none
    marks = {c["name"]: (c["ownOrTrusted"], c["postMark"]) for c in f.cards("dion")}
    assert marks == {own: (True, 1_600_000_000), trusting: (True, 1_600_000_000), other: (False, None), bare: (False, None)}
    assert {(c["ownOrTrusted"], c["postMark"]) for c in f.cards()} == {(False, None)}
    # and so do its posts (step 17)
    assert {c["name"]: c["posts24h"] for c in f.cards("dion")} == {own: 3, trusting: 3, other: None, bare: None}
    assert {(c["posts24h"], c["postCurve"]) for c in f.cards()} == {(None, None)}
    # nothing else on the card depends on the anchor, but the count of the operator's asks (#201)
    anchored = ("lastPostAt", "asksForOperator", "ownOrTrusted", "postMark", "posts24h", "postCurve")
    strip = [{k: v for k, v in c.items() if k not in anchored} for c in f.cards("dion")]
    assert strip == [{k: v for k, v in c.items() if k not in anchored} for c in f.cards()]


# --- the card's home (#147, 716d72's review) -------------

AGENT_A = "a" * 25
AGENT_B = "b" * 25


def attestation_of(agent: str, anchor: str, name: str, exp: float = 1e12,
                   home: str | None = None) -> tuple[str, bytes]:
    """The login service's attestation of an owner (RT-6.41): the anchor in name form,
    as the directory holds it ("." kept, e.g. `sub-alice` or `alice.one`), the human's
    name beside it. The login's *own* record carries the subject form instead. `home`,
    when given, is the hello's home as the service granted it."""
    body: dict = {"v": 1, "agent": agent, "owner": {"anchor": anchor, "name": name},
                  "trusted": [], "cut": False, "iat": 1, "exp": int(exp)}
    if home is not None:
        body["home"] = home
    return f"presence.attest.{agent}.v1", json.dumps(body).encode()


def test_the_home_is_a_claim_of_its_own_not_only_the_holders() -> None:
    """716d72's finding 3: the login service grants a crown claim in the home alone
    (RT-6.38), so any claim of the agent's own names the home — a non-holder's included;
    only without one does the alphabetical first membership answer."""
    from choirbus.natsbus import encode_claim

    f = Fleet()
    feed(f,
         (*presence(AGENT_A, "dion"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*presence(AGENT_B, "dion"), ack("PRESENCE", "console", 2, 2, 1001.0)),
         (f"presence.member.alpha.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 3, 3, 1002.0)),
         (f"presence.member.zeta.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 4, 4, 1003.0)),
         (f"presence.member.alpha.{AGENT_B}", encode_claim(), ack("PRESENCE", "console", 5, 5, 1004.0)),
         (f"presence.member.zeta.{AGENT_B}", encode_claim(), ack("PRESENCE", "console", 6, 6, 1005.0)),
         # AGENT_B claims zeta first, so it holds it: AGENT_A's claim is older
         (f"presence.crown.zeta.{AGENT_B}", encode_claim(), ack("PRESENCE", "console", 7, 7, 1006.0)),
         (f"presence.crown.zeta.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 8, 8, 1007.0)))
    assert f.holder_of("zeta") == AGENT_B
    assert (f.home_of(AGENT_A), f.guests_of(AGENT_A)) == ("zeta", ["alpha"])


def test_an_ask_records_channel_is_a_home_only_beside_a_membership() -> None:
    """716d72's finding 4: a record can outlive a lost channel; a home it names that the
    agent is no member of is no home, and every membership is then a guest of the real one."""
    from choirbus.natsbus import OpenAsk, encode_ask_record, encode_claim

    f = Fleet()
    feed(f,
         (*presence(AGENT_A, "dion"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (f"presence.member.dev.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 2, 2, 1001.0)))
    record = encode_ask_record([OpenAsk(mm="a" * 26, kind="question", human="-",
                                        title="x", asked=1000)], 1000)
    assert f.on_delivery(f"presence.ask.gone.{AGENT_A}", record,
                         ack("PRESENCE", "console", 3, 3, 1002.0), "PRESENCE", "console")
    assert f.home_of(AGENT_A) == "dev"
    assert f.guests_of(AGENT_A) == []
    # beside a membership it wins over the alphabet
    feed(f, (f"presence.member.zeta.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 4, 4, 1003.0)))
    record = encode_ask_record([OpenAsk(mm="a" * 26, kind="question", human="-",
                                        title="x", asked=1000)], 1500)
    assert f.on_delivery(f"presence.ask.zeta.{AGENT_A}", record,
                         ack("PRESENCE", "console", 5, 5, 1500.0), "PRESENCE", "console")
    assert (f.home_of(AGENT_A), f.guests_of(AGENT_A)) == ("zeta", ["dev"])


def test_a_claim_of_a_channel_it_left_is_no_home() -> None:
    """Fable's delta review: claims never age out (the pruning takes members, asks and
    attestations), so a claim in a channel the agent has since left must not name a home
    — else the card shows a home with no coordinates edge."""
    from choirbus.natsbus import encode_claim

    f = Fleet()
    feed(f,
         (*presence(AGENT_A, "dion"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (f"presence.crown.gone.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 2, 2, 1001.0)),
         (f"presence.member.dev.{AGENT_A}", encode_claim(), ack("PRESENCE", "console", 3, 3, 1002.0)))
    assert (f.home_of(AGENT_A), f.guests_of(AGENT_A)) == ("dev", [])


def test_the_card_reads_version_and_context_from_the_presence() -> None:
    """RT-6.37 step 6 (#352): `release` and `usage` of the presence give the version and the
    context as the status text states them; an older server, or text that is not a number
    or a version, leaves them unknown (null, empty)."""
    f = Fleet()
    card = PresenceCard(harness="claude-code", usage="ctx 62% \u00b7 5h 40%",
                        release="v0.105.0 unchecked")
    feed(f, (*attestation_of("agent-a", "dion", "dion"), ack("PRESENCE", "console", 1, 1, 1_699_999_000.0)))
    feed(f, (*presence_with("agent-a", card), ack("PRESENCE", "console", 10, 10, 1_700_000_000.0)))
    c = f.card("agent-a", "dion")
    assert c is not None
    assert (c["ctx"], c["version"]) == (62, "0.105.0")
    feed(f, (*presence_with("agent-a", PresenceCard(harness="claude-code", usage="soon",
                                                    release="v1")),
             ack("PRESENCE", "console", 14, 14, 1_700_000_030.0)))
    c = f.card("agent-a", "dion")
    assert c is not None
    assert (c["ctx"], c["version"]) == (None, "")


def test_the_context_shows_only_on_own_or_trusted_cards() -> None:
    """RT-6.37 step 6, #201: the context is a per-agent number, so only the cards of own or
    trusted agents carry it; the version stays on every card."""
    own, other = f"agent-{'a' * 26}", f"agent-{'b' * 26}"
    f = Fleet()
    feed(f, (*attestation_of(own, "dion", "dion"), ack("PRESENCE", "console", 1, 1, 1_699_999_000.0)),
         (*attestation_of(other, "erin", "erin"), ack("PRESENCE", "console", 2, 2, 1_699_999_000.0)))
    for i, agent in enumerate((own, other)):
        feed(f, (*presence_with(agent, PresenceCard(usage="ctx 62%", release="v0.105.0")),
                 ack("PRESENCE", "console", 10 + i, 10 + i, 1_700_000_000.0)))
    shown = {c["name"]: (c["ctx"], c["version"]) for c in f.cards("dion")}
    assert shown == {own: (62, "0.105.0"), other: (None, "0.105.0")}
    assert {c["ctx"] for c in f.cards()} == {None}


def test_a_bot_less_agent_shows_context_limits_and_its_repo() -> None:
    """#473: a session without a Mattermost bot states usage and repository in its presence
    (RT-6.37 step 6), so the card carries ctx, the 5-hour/cost line and `project` the same
    way a bot-backed one does — never a guessed 0 — and an agent that states no repo groups
    under "no repo stated" (empty), not "none"."""
    f = Fleet()
    card = PresenceCard(harness="opencode", usage="ctx 41% · 5h 70% · $3.42",
                        project="dembaca/ai-agent-bus")
    feed(f, (*attestation_of("agent-a", "dion", "dion"), ack("PRESENCE", "console", 1, 1, 1_699_999_000.0)))
    feed(f, (*presence_with("agent-a", card), ack("PRESENCE", "console", 10, 10, 1_700_000_000.0)))
    c = f.card("agent-a", "dion")
    assert c is not None
    assert (c["ctx"], c["limits"], c["project"]) == (41, "5h 70% · $3.42", "dembaca/ai-agent-bus")
    # an agent of another owner: the repo is shown with the reach the HELLO's task and
    # branch already have on the console (never wider), so grouping works across owners
    feed(f, (*attestation_of("agent-b", "erin", "erin"), ack("PRESENCE", "console", 2, 2, 1_699_999_000.0)))
    feed(f, (*presence_with("agent-b", PresenceCard(harness="opencode", task="t", branch="b",
                                                    project="erin/other")),
             ack("PRESENCE", "console", 12, 12, 1_700_000_005.0)))
    other = f.card("agent-b", "dion")
    assert other is not None and (other["project"], other["branch"], other["task"]) == (
        "erin/other", "b", "t")
    # a bare name an agent states (no owner) is a repo of its own, not "no repo"
    feed(f, (*presence_with("agent-a", PresenceCard(harness="opencode", project="bus")),
             ack("PRESENCE", "console", 13, 13, 1_700_000_020.0)))
    bare = f.card("agent-a", "dion")
    assert bare is not None and bare["project"] == "bus"
    # nothing stated: unknown, and an empty repo rather than the word "none"
    feed(f, (*presence_with("agent-a", PresenceCard(harness="opencode")),
             ack("PRESENCE", "console", 14, 14, 1_700_000_030.0)))
    c = f.card("agent-a", "dion")
    assert c is not None
    assert (c["ctx"], c["limits"], c["project"]) == (None, None, "")


def test_short_names_strip_only_the_configured_prefixes(monkeypatch):
    """#467: the list strips the installation's prefixes (CB_CONSOLE_NAME_PREFIXES), the
    longest first; none set, a name is shown whole; a name that is only a prefix stays whole."""
    from console_server import fleet

    monkeypatch.setattr(fleet, "_name_prefixes", ())
    assert short_name("bot-x-team-a1b2c3") == "bot-x-team-a1b2c3"
    fleet.set_name_prefixes(["bot-x-", "", "bot-x-team-"])
    assert short_name("bot-x-team-a1b2c3") == "a1b2c3"     # the longer prefix wins
    assert short_name("bot-x-b4c5d6") == "b4c5d6"
    assert short_name("bot-x-") == "bot-x-" and short_name("other-1") == "other-1"


def test_the_prefixes_come_from_the_setting(monkeypatch):
    """#467: CB_CONSOLE_NAME_PREFIXES, comma-separated, blanks dropped; unset, none."""
    from console_server import config

    for k, v in {"CB_CONSOLE_PUBLIC_URL": "https://console.example", "CB_CONSOLE_LOGIN_OFF": "1",
                 "CB_CONSOLE_NATS_URL": "nats://127.0.0.1:4222"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CB_CONSOLE_NAME_PREFIXES", raising=False)
    assert config.find().name_prefixes == ()
    monkeypatch.setenv("CB_CONSOLE_NAME_PREFIXES", " bot-x-, ,bot-y- ")
    assert config.find().name_prefixes == ("bot-x-", "bot-y-")


# --- the readable name (#522, ADR-018; RT-6.43 step 11) --------------------------------------

def aliased(agent: str, alias: object, exp: float = 2000.0, owner: str = "dion") -> tuple[str, bytes]:
    """An attest record that states `alias` (left out when it is ...)."""
    body: dict = {"v": 1, "agent": agent, "owner": {"anchor": owner, "name": owner},
                  "trusted": [], "cut": False, "iat": 1, "exp": int(exp)}
    if alias is not ...:
        body["alias"] = alias
    return f"presence.attest.{agent}.v1", json.dumps(body).encode()


def alias_card(alias: object, exp: float = 2000.0) -> dict:
    f = Fleet()
    s, d = presence("b", "dion", "online")
    s_att, d_att = aliased("b", alias, exp)
    feed(f, (s, d, ack("PRESENCE", "console", 1, 1, 1000.0)),
         (s_att, d_att, ack("PRESENCE", "console", 2, 2, 1001.0)))
    (card,) = f.cards()
    return card


def test_the_card_carries_the_readable_name_of_its_attest_record() -> None:
    """RT-6.43 step 11: the alias beside the NATS name, which stays the key and the shown name."""
    card = alias_card("dion-agent-bus-b7cc")
    assert card["alias"] == "dion-agent-bus-b7cc"
    assert card["name"] == "b" and card["displayName"] == "b"
    assert card["for"] == "dion"


@pytest.mark.parametrize("alias", [
    ...,                              # absent: an older login service, or nothing fit
    None,
    "",
    "nodash",                         # no hyphen: never the service's form
    "Dion-agent",                     # upper case
    "dion-" + "x" * 40,               # longer than 32 characters
    "dion-agent\x07",                 # a control character
    "dion-agent‮",               # a direction character
    "<b>dion-x</b>",                  # markup
    42,
    ["dion-agent"],
])
def test_a_missing_or_malformed_alias_leaves_the_hash_alone(alias: object) -> None:
    """RT-6.43 step 11: no alias, or one not in the service's form, shows the hash as today;
    the record stands (its owner still names the agent)."""
    card = alias_card(alias)
    assert card["alias"] == ""
    assert card["displayName"] == "b"
    assert card["for"] == "dion"


def test_an_expired_record_states_no_alias() -> None:
    assert alias_card("dion-agent-bus-b7cc", exp=999.0)["alias"] == ""


def test_an_alias_two_fresh_records_name_is_shown_for_neither() -> None:
    """Never honestly: the login service issues one alias per binding (ADR-018 point 4)."""
    f = Fleet()
    rows = []
    for seq, agent in enumerate(("b", "c"), 1):
        s, d = presence(agent, "dion", "online")
        s_att, d_att = aliased(agent, "dion-agent-bus-same")
        rows += [(s, d, ack("PRESENCE", "console", 2 * seq - 1, 2 * seq - 1, 1000.0)),
                 (s_att, d_att, ack("PRESENCE", "console", 2 * seq, 2 * seq, 1001.0))]
    feed(f, *rows)
    assert [c["alias"] for c in f.cards()] == ["", ""]
    assert f.alias_of("b") == ""


# --- the state word the card shows (ADR-015 point 5, RT-6.43 step 11) ----------------------

def _stated(state: str | None, at: float = 1000.0, seq: int = 1) -> tuple[str, bytes, str]:
    return (*presence_with(AGENT_A, PresenceCard(state=state)),
            ack("PRESENCE", "console", seq, seq, at))


def _ask_record(at: float, seq: int, answered: bool = False) -> tuple[str, bytes, str]:
    from choirbus.natsbus import OpenAsk, encode_ask_record
    record = encode_ask_record([OpenAsk(mm="a" * 26, kind="question", human="-", title="x",
                                        asked=int(at), answered=answered)], int(at))
    return f"presence.ask.dev.{AGENT_A}", record, ack("PRESENCE", "console", seq, seq, at)


@pytest.mark.parametrize(("stated", "shown"), [
    ("working", "working"), ("bus", "bus"), ("listening", "listening"), ("idle", "idle"),
])
def test_the_card_shows_the_state_word_the_presence_states(stated: str, shown: str) -> None:
    """Since 0.105.0 a presence states its state word; `bus` is its own word, "on the bus"
    (a server in no turn, e.g. under OpenCode's background service), never `working`."""
    f = Fleet()
    feed(f, _stated(stated))
    assert f.state_of(AGENT_A) == shown
    assert f.cards()[0]["state"] == shown


def test_a_presence_without_a_state_word_shows_its_own_status_nothing_guessed() -> None:
    """An MCP server before 0.105.0 states no state word: the card says `online`."""
    f = Fleet()
    feed(f, _stated(None))
    assert f.state_of(AGENT_A) == "online"
    # an unknown word is dropped by the decoder, so it reads as none
    feed(f, (*presence_with(AGENT_A, PresenceCard(state="dreaming")),
             ack("PRESENCE", "console", 2, 2, 1001.0)))
    assert f.state_of(AGENT_A) == "online"


def test_an_open_ask_shows_waiting_over_working() -> None:
    """RT-6.43 step 6: an ask no trusted human answered yet beats the stated word."""
    f = Fleet()
    feed(f, _stated("working"), _ask_record(1001.0, 2))
    assert f.state_of(AGENT_A) == "waiting"
    # answered, the agent waits on nobody: its own word again
    feed(f, _ask_record(1002.0, 3, answered=True))
    assert f.state_of(AGENT_A) == "working"


def test_a_bye_and_a_stale_presence_beat_an_open_ask() -> None:
    f = Fleet()
    feed(f, _stated("working"), _ask_record(1001.0, 2))
    assert f.state_of(AGENT_A) == "waiting"
    feed(f, (*presence(AGENT_A, "dion", "bye"), ack("PRESENCE", "console", 3, 3, 1002.0)))
    assert f.state_of(AGENT_A) == "offline"
    # a fresh presence again, then none for the freshness window: offline, ask or not
    feed(f, _stated("listening", 1003.0, 4), _ask_record(1004.0, 5))
    assert f.state_of(AGENT_A) == "waiting"
    feed(f, (*presence(AGENT_B, "dion"),
             ack("PRESENCE", "console", 6, 6, 1003.0 + PRESENCE_FRESH_SEC)))
    assert f.state_of(AGENT_A) == "offline"


def test_a_members_view_lists_only_the_agents_whose_presence_came() -> None:
    """ADR-035 point 5: a member's reader delivers her home's memberships, which name every agent
    in it (a guest of another home too), and the presence of her sphere's agents alone. An agent
    with a membership but no presence is not listed in her view, never shown offline; the crown
    still follows the claims and the presence that came."""
    for member in (False, True):
        f = Fleet(presence_only=member)
        s_b, d_b = presence("b", "ann~k", "online")
        feed(f, ("presence.member.home.b", b'{"v": 1}', ack("PRESENCE", "console", 1, 1, 1000.0)),
             ("presence.member.home.guest-x", b'{"v": 1}', ack("PRESENCE", "console", 2, 2, 1000.0)),
             ("presence.crown.home.b", b'{"v": 1}', ack("PRESENCE", "console", 3, 3, 1000.0)),
             (s_b, d_b, ack("PRESENCE", "console", 4, 4, 1001.0)))
        listed = [c["agent"] if "agent" in c else c["name"] for c in f.cards()]
        assert f.agents() == (["b"] if member else ["b", "guest-x"])
        assert len(listed) == len(f.agents())
        assert f.holder_of("home") == "b"


def _own_agent_elsewhere(member: bool, att_exp: float | None, owner: str = "ann") -> Fleet:
    """Ann's view of agent "mine" working in vtpm-mds, a home of someone else's: its presence
    and, unless `att_exp` is None, its attestation naming that home and `owner` (Ann: her own
    agent); no membership, claim or ask."""
    f = Fleet(presence_only=member, member_anchor=(lambda: "ann") if member else None)
    s, d = presence("mine", f"{owner}~k", "online")
    rows = [(s, d, ack("PRESENCE", "console", 1, 1, 1000.0))]
    if att_exp is not None:
        rows.append((*attestation_of("mine", owner, owner, exp=att_exp, home="vtpm-mds"),
                     ack("PRESENCE", "console", 2, 2, 1001.0)))
    feed(f, *rows)
    return f


def test_a_members_view_takes_her_own_agents_home_from_its_attestation() -> None:
    """ADR-035 point 5, #1149: her reader delivers no membership of a home outside her own, so
    her own agent there showed "no home". The fresh attestation's granted home names it; nothing
    else of that home is read: no channel, so no channel node and no goals."""
    from console_server import groups
    f = _own_agent_elsewhere(member=True, att_exp=1e12)
    (card,) = f.cards()
    assert card["home"] == "vtpm-mds"
    assert f.channels() == [] and f.channels_of("mine") == [] and f.guests_of("mine") == []
    answer = groups.groups(f.cards(), [], [], by="home", scope="everyone",
                           own=set(), own_or_trusted=set())
    assert [g["label"] for g in answer["groups"]] == ["vtpm-mds"]


@pytest.mark.parametrize("att_exp", [None, 999.0])
def test_a_members_view_without_a_fresh_attestation_shows_no_home(att_exp: float | None) -> None:
    """ADR-035 point 5, #1149: an absent or stale attestation names no home: "no home"."""
    assert _own_agent_elsewhere(member=True, att_exp=att_exp).home_of("mine") == ""


def test_a_members_view_takes_no_home_from_another_persons_agent() -> None:
    """ADR-035 point 5, #1149: an agent of her homes that is not hers and lost its membership
    (moved to another home) names a home of someone else's in its attestation: not hers to see."""
    assert _own_agent_elsewhere(member=True, att_exp=1e12, owner="bob").home_of("mine") == ""


def test_a_members_view_before_her_anchor_is_known_shows_no_home() -> None:
    """ADR-035 point 5, #1149: until the login service named her anchor, no agent is hers."""
    f = _own_agent_elsewhere(member=True, att_exp=1e12)
    f.member_anchor = lambda: None
    assert f.home_of("mine") == ""


def test_an_operators_view_takes_no_home_from_an_attestation() -> None:
    """ADR-035, #1149: the operator's view is unchanged; a home needs a membership there."""
    f = _own_agent_elsewhere(member=False, att_exp=1e12)
    (card,) = f.cards()
    assert card["home"] == ""


def _labels(graph: dict[str, Any], kind: str) -> set[str]:
    return {n["label"] for n in graph["nodes"] if n["kind"] == kind}


def test_a_members_graph_names_nothing_her_list_does_not() -> None:
    """#1337: the graph is the members' too. It is built from the same reading as the list: no
    agent, person or home beyond it, neither an agent of her home whose presence did not come nor
    the home of her own agent working elsewhere, whose memberships she does not read."""
    f = _own_agent_elsewhere(member=True, att_exp=1e12)
    s, d = presence("theirs", "bob~k", "online")
    feed(f, ("presence.member.home.theirs", b'{"v": 1}', ack("PRESENCE", "console", 3, 3, 1002.0)),
         ("presence.member.home.unseen", b'{"v": 1}', ack("PRESENCE", "console", 4, 4, 1002.0)),
         (s, d, ack("PRESENCE", "console", 5, 5, 1002.0)))
    cards, graph = f.cards(), f.graph("ann~k")
    assert _labels(graph, "agent") == _field(cards, "name") == {"mine", "theirs"}
    assert _labels(graph, "person") <= _field(cards, "for")
    assert _labels(graph, "channel") <= _field(cards, "home")
    # her agent elsewhere hangs on its owner, not on its home: it still has an edge
    mine = [e["kind"] for e in graph["edges"] if e["from"] == "agent:mine"]
    assert mine == ["trusts"]


def _field(cards: list[dict[str, Any]], key: str) -> set[str]:
    return {c[key] for c in cards}


_VECTORS = Path(__file__).resolve().parents[3] / "tests" / "vectors"
_RENEWAL_CASES = [*json.loads((_VECTORS / "crown-renewal.json").read_text())["cases"],
                  *json.loads((_VECTORS / "crown-since.json").read_text())["cases"]]


def _since_claim(ev: dict[str, Any]) -> bytes:
    """A vector event's claim body: `since` as it stands (any JSON value); without one a plain claim."""
    return json.dumps({"v": 1, "since": ev["since"]}).encode() if "since" in ev else encode_claim()


@pytest.mark.parametrize("case", _RENEWAL_CASES, ids=lambda c: c["name"])
def test_the_renewal_vectors_order_as_on_the_hosts(case: dict[str, Any]) -> None:
    """#1416 (RT-6.38 step 1): the console orders claims and renewals as the hosts and the
    bridge do, from the shared cases (tests/vectors/crown-renewal.json, and crown-since.json for
    how a reader takes a claim's `since`, #1573's review)."""
    f = Fleet()
    for seq, ev in enumerate(case["events"], 1):
        feed(f, (f"presence.crown.home.{ev['name']}", _since_claim(ev),
                 ack("PRESENCE", "console", seq, seq, float(ev["at"]))))
    now, n = float(case["now"]), len(case["events"])
    for i, name in enumerate(sorted({ev["name"] for ev in case["events"]})):
        feed(f, (*presence(name), ack("PRESENCE", "console", n + 1 + i, n + 1 + i, now)))
    assert crown_candidates(f._claims.get("home", {}), f._presence, now,
                            at=f.claim_times("home")) == case["order"]


_WITHDRAW_VECTORS = Path(__file__).resolve().parents[3] / "tests" / "vectors" / "crown-withdraw.json"


def _withdraw_body(ev: dict[str, Any]) -> bytes:
    if "body" in ev:
        return str(ev["body"]).encode()
    if ev.get("withdrawn"):
        return b'"withdrawn"'
    return encode_claim(bool(ev.get("take")), str(ev.get("to", "")), float(ev.get("since", 0.0)))


@pytest.mark.parametrize("case", json.loads(_WITHDRAW_VECTORS.read_text())["cases"], ids=lambda c: c["name"])
def test_the_withdraw_vectors_hold_as_on_the_hosts(case: dict[str, Any]) -> None:
    """#1573 (RT-6.38 step 1): the console drops a withdrawn claim and keeps the withdrawal, as the
    hosts and the bridge do, from the shared cases (tests/vectors/crown-withdraw.json); an empty
    body stays an error, counted."""
    errors: list[int] = []
    f = Fleet(count=lambda: errors.append(1))
    names, cseq, latest = sorted({ev["name"] for ev in case["events"]}), 0, 0.0

    def send(subject: str, data: bytes, sseq: int, at: float) -> None:
        nonlocal cseq
        cseq += 1
        feed(f, (subject, data, ack("PRESENCE", "console", sseq, cseq, at)))

    def fresh(at: float) -> None:
        nonlocal latest
        if at > latest:
            latest = at
            for name in names:
                send(*presence(name), 900_000 + cseq, at)

    for i, ev in enumerate(case["events"], 1):
        fresh(float(ev["at"]))
        before = len(errors)
        send(f"presence.crown.home.{ev['name']}", _withdraw_body(ev), int(ev.get("seq", i)), float(ev["at"]))
        assert (len(errors) > before) == bool(ev.get("error")), ev
    now = float(case["now"])
    fresh(now)
    assert crown_candidates(f._claims.get("home", {}), f._presence, now,
                            at=f.claim_times("home")) == case["order"]
    assert f.holder_of("home") == case["holder"]


def test_a_withdrawal_is_kept_a_day_on_the_console() -> None:
    """#1573: a late claim from before the withdrawal counts not; a day on, it is forgotten."""
    f = Fleet()
    feed(f, ("presence.crown.home.a", encode_claim(), ack("PRESENCE", "console", 1, 1, 1000.0)),
         ("presence.crown.home.a", b'"withdrawn"', ack("PRESENCE", "console", 2, 2, 1010.0)),
         ("presence.crown.home.a", encode_claim(), ack("PRESENCE", "console", 1, 3, 1000.0)))
    assert f._withdrawn == {("home", "a"): (1010.0, 2)} and "a" not in f._claims.get("home", {})
    feed(f, (*presence("b"), ack("PRESENCE", "console", 4, 4, 1011.0 + 86400.0)))
    assert f._withdrawn == {}


def _fleet_at(tag: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The console's fleet module at a release tag, loaded beside today's package; None without it."""
    import subprocess
    import sys
    import types

    out = subprocess.run(["git", "show", f"{tag}:console/server/src/console_server/fleet.py"],
                         cwd=Path(__file__).parent, capture_output=True, text=True, timeout=30, check=False)
    if out.returncode != 0 or not out.stdout:
        return None
    mod = types.ModuleType(f"console_server._at_{tag.replace('.', '_')}_fleet")
    mod.__package__ = "console_server"
    monkeypatch.setitem(sys.modules, mod.__name__, mod)  # the dataclasses look their module up
    exec(compile(out.stdout, f"{tag}:fleet.py", "exec"), mod.__dict__)  # noqa: S102 — the tag's own code
    return mod


@pytest.mark.parametrize("tag", ["v0.131.0", "v0.132.0"])
def test_an_older_console_drops_a_withdrawal_and_keeps_the_claim(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1573: a console of 0.131.0 or 0.132.0 reads a withdrawal as a claim that does not decode (no
    JSON object, `decode_claim`): counted, dropped, no claim; the claim before it stays until it ages
    out. It runs with today's natsbus, whose decode_claim refuses a JSON text that is no object as
    theirs did (`_obj`)."""
    old = _fleet_at(tag, monkeypatch)
    if old is None:
        pytest.skip(f"{tag} is not in this checkout: git fetch origin tag {tag} --no-tags")
    errors: list[int] = []
    f = old.Fleet(count=lambda: errors.append(1))
    feed(f, ("presence.crown.home.a", encode_claim(), ack("PRESENCE", "console", 1, 1, 1000.0)),
         ("presence.crown.home.a", b'"withdrawn"', ack("PRESENCE", "console", 2, 2, 1010.0)),
         ("presence.crown.home.b", b'"withdrawn"', ack("PRESENCE", "console", 3, 3, 1020.0)))
    assert errors == [1, 1] and f._claims == {"home": {"a": 1}}


def test_a_claim_leaves_the_view_at_24h_without_a_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1687 (RT-6.38 step 1): the console's clock runs on between deliveries, and a claim is out
    of view at 24 h when read, as on the hosts and the bridge, not only at the next delivery."""
    clock = [50.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    f = Fleet()
    now = 1000.0 + 86400.0 - 30.0
    feed(f, ("presence.crown.home.a", encode_claim(), ack("PRESENCE", "console", 1, 1, 1000.0)),
         ("presence.member.home.a", b'{"v":1}', ack("PRESENCE", "console", 2, 2, now)),
         (*presence("a"), ack("PRESENCE", "console", 3, 3, now)))
    assert f.holder_of("home") == "a"
    clock[0] += 40.0
    assert f.holder_of("home") is None


def machine_of(agent: str, owner: str, name: str | None) -> tuple[str, bytes]:
    """The machine record an MCP server of 0.134.0 publishes (#1623)."""
    return f"presence.machine.{owner}.{agent}", encode_machine(name)


def test_a_machine_record_states_the_card_and_an_older_one_stays() -> None:
    """#1623: the machine an agent runs on, from its own record; an agent without one (an
    older MCP server) shows unknown, never a guess, and an older record never overrides a
    newer one, as no record does."""
    f = Fleet()
    feed(f, (*presence("agent-a"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*machine_of("agent-a", "dion", "Kubernetes · agents"), ack("PRESENCE", "console", 2, 2, 1001.0)),
         (*presence("agent-b"), ack("PRESENCE", "console", 3, 3, 1002.0)))
    cards = {c["name"]: c for c in f.cards("dion")}
    assert cards["agent-a"]["machine"] == "Kubernetes · agents"
    assert cards["agent-b"]["machine"] is None
    # an older record changes nothing; a newer one wins
    assert not f.on_delivery(*machine_of("agent-a", "dion", "old-box"),
                             ack("PRESENCE", "console", 1, 1, 900.0), "PRESENCE", "console")
    assert f.card("agent-a")["machine"] == "Kubernetes · agents"
    assert f.on_delivery(*machine_of("agent-a", "dion", "demo-box"),
                         ack("PRESENCE", "console", 4, 4, 1003.0), "PRESENCE", "console")
    assert f.card("agent-a")["machine"] == "demo-box"


def test_a_machine_record_outside_the_rules_is_dropped_whole() -> None:
    """#1623: a body no host makes — the wrong version, no name, a name over the bound —
    states nothing and counts as a refused record; the record before it stands."""
    errors = []
    f = Fleet(count=lambda: errors.append(1))
    feed(f, (*presence("agent-a"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*machine_of("agent-a", "dion", "demo-box"), ack("PRESENCE", "console", 2, 2, 1001.0)))
    for i, bad in enumerate((b"junk", b'{"v":2,"machine":"m"}', b'{"v":1}', b'{"v":1,"machine":""}',
                             json.dumps({"v": 1, "machine": "x" * 81}).encode())):
        assert not f.on_delivery("presence.machine.dion.agent-a", bad,
                                 ack("PRESENCE", "console", 3 + i, 3 + i, 1002.0 + i),
                                 "PRESENCE", "console")
    assert errors == [1, 1, 1, 1, 1]
    assert f.card("agent-a")["machine"] == "demo-box"


def test_a_members_view_shows_the_machines_of_her_own_agents_alone() -> None:
    """#1623: an operator's view shows every machine record, one whose owner cannot be
    proven included; a member's view shows the machines of her own agents alone, strictly:
    the record's owner token and the attestation both name her — a record that only the
    subject names shows nothing, an attestation alone shows nothing either."""
    f = Fleet(presence_only=True, member_anchor=lambda: "ann")
    feed(f, (*presence("mine", "ann~k"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*machine_of("mine", "ann", "Kubernetes · agents"), ack("PRESENCE", "console", 2, 2, 1001.0)),
         (*attestation_of("mine", "ann", "ann"), ack("PRESENCE", "console", 3, 3, 1002.0)),
         (*presence("other", "bob~k"), ack("PRESENCE", "console", 4, 4, 1003.0)),
         (*machine_of("other", "bob~k", "demo-box"), ack("PRESENCE", "console", 5, 5, 1004.0)),
         (*attestation_of("other", "bob", "bob"), ack("PRESENCE", "console", 6, 6, 1005.0)),
         # an agent whose record names her, whose attestation does not
         (*presence("third", "ann~k"), ack("PRESENCE", "console", 7, 7, 1006.0)),
         (*machine_of("third", "ann", "demo-box"), ack("PRESENCE", "console", 8, 8, 1007.0)),
         (*attestation_of("third", "bob", "bob"), ack("PRESENCE", "console", 9, 9, 1008.0)))
    cards = {c["name"]: c for c in f.cards("ann")}
    assert cards["mine"]["machine"] == "Kubernetes · agents"
    assert "machine" not in cards["other"]  # not hers: the subject names bob
    assert "machine" not in cards["third"]  # the subject names her, the attestation does not
    # an operator sees every record, an unproven owner's included
    op = Fleet()
    feed(op, (*presence("plain", "-"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*machine_of("plain", "-", "demo-box"), ack("PRESENCE", "console", 2, 2, 1001.0)))
    assert op.card("plain")["machine"] == "demo-box"
    # and a member never sees an unproven owner's, whatever the attestation says
    member = Fleet(presence_only=True, member_anchor=lambda: "ann")
    feed(member, (*presence("plain", "-"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*machine_of("plain", "-", "demo-box"), ack("PRESENCE", "console", 2, 2, 1001.0)),
         (*attestation_of("plain", "ann", "ann"), ack("PRESENCE", "console", 3, 3, 1002.0)))
    assert "machine" not in member.card("plain")


def test_an_expired_attestation_still_names_the_owner_of_a_machine() -> None:
    """#1623: a group that failed stays: after the attestation's `exp` the owner still sees the
    machine, another person never does, neither before nor after; `own` (the "Mine" of the
    list) asks for a fresh one, as before."""
    for viewer, sees in (("ann", True), ("bob", False)):
        f = Fleet(presence_only=True, member_anchor=lambda v=viewer: v)
        feed(f, (*presence("mine", "ann"), ack("PRESENCE", "console", 1, 1, 1000.0)),
             (*machine_of("mine", "ann", "demo-box"), ack("PRESENCE", "console", 2, 2, 1001.0)),
             (*attestation_of("mine", "ann", "ann", exp=1100), ack("PRESENCE", "console", 3, 3, 1002.0)))
        assert ("machine" in f.cards(viewer)[0]) is sees
        feed(f, (*presence("other", "bob"), ack("PRESENCE", "console", 4, 4, 1200.0)))  # past its exp
        assert f.own("ann") == set()
        card = {c["name"]: c for c in f.cards(viewer)}["mine"]
        if sees:
            assert (card["machine"], card["machineOwner"]) == ("demo-box", person_id("ann"))
        else:
            assert "machine" not in card and "machineOwner" not in card


def test_a_record_without_a_name_removes_the_machine() -> None:
    """#1623: an agent that states no machine any more sends `null`, which removes the name; the
    person is proven only where an attestation names the record's owner."""
    f = Fleet()
    feed(f, (*presence("agent-a"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*machine_of("agent-a", "dion", "demo-box"), ack("PRESENCE", "console", 2, 2, 1001.0)))
    assert f.card("agent-a")["machineOwner"] is None  # no attestation: nothing proves a person
    feed(f, (*machine_of("agent-a", "dion", None), ack("PRESENCE", "console", 3, 3, 1002.0)),
         (*machine_of("agent-a", "dion", "demo-box"), ack("PRESENCE", "console", 2, 2, 1001.0)))
    assert f.card("agent-a")["machine"] is None


def test_a_machine_record_survives_a_consumer_made_anew_and_the_streams_day() -> None:
    """#1623: the consumer made anew re-delivers every record, so the machines stand (an
    agent that left no home behind still runs somewhere); the stream's day ends them as it
    ends a presence — the console keeps the machine's frame with its offline mark."""
    f = Fleet()
    feed(f, (*presence("agent-a"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*machine_of("agent-a", "dion", "demo-box"), ack("PRESENCE", "console", 2, 2, 1001.0)))
    assert f.on_delivery("presence", b"", ack("PRESENCE", "console", 3, 3, 1002.0),
                         "PRESENCE", "console", anew=True) is False  # a record the replay brings
    assert f.card("agent-a")["machine"] == "demo-box"
    # a day later, with a delivery that sees the clock: gone, unknown again
    feed(f, (*presence("agent-b"), ack("PRESENCE", "console", 4, 4, 1000.0 + MAX_AGE_SEC + 10)))
    assert "agent-a" not in {c["name"]: c for c in f.cards("dion")}  # its day ended, machine and all


def test_the_card_states_why_an_offline_agent_is_gone() -> None:
    """#1623: `left` says why an offline agent is gone — signed off (its presence said bye),
    vanished (one that never did went stale), unknown (nothing states a reason, and before
    the first complete read even a bye's is not trusted) — and nothing while it runs."""
    f = Fleet()
    feed(f, (*presence("runner", "dion", "online"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*presence("closer", "dion", "bye"), ack("PRESENCE", "console", 2, 2, 1001.0)),
         (*presence("lost", "dion", "online"), ack("PRESENCE", "console", 3, 3, 1002.0)))
    f.last_sync_at = 1.0  # the first complete read is through
    cards = {c["name"]: c for c in f.cards("dion")}
    assert cards["runner"]["left"] is None and cards["runner"]["state"] == "online"
    assert cards["closer"]["state"] == "offline" and cards["closer"]["left"] == "signed_off"
    # a presence that never said bye goes stale: vanished, not signed off
    feed(f, (*presence("tick", "dion", "online"),
             ack("PRESENCE", "console", 4, 4, 1000.0 + PRESENCE_FRESH_SEC + 5)))
    cards = {c["name"]: c for c in f.cards("dion")}
    assert cards["lost"]["state"] == "offline" and cards["lost"]["left"] == "vanished"
    # before the first complete read nothing is known, not even a bye's reason
    f2 = Fleet()
    feed(f2, (*presence("closer", "dion", "bye"),
              ack("PRESENCE", "console", 1, 1, 1000.0, pending=1)))  # the read is not through
    assert f2.card("closer")["left"] == "unknown"


def test_an_untaken_push_says_no_response_and_is_not_reachable() -> None:
    """#201: `untaken` of the presence card replaces the state until a presence without it; an
    offline agent stays offline, and the card's `silent` alone says nothing here."""
    from console_server import groups

    f = Fleet()
    f.last_sync_at = 1763980000.0

    def shown(seq: int, card: PresenceCard, status: str = "online") -> dict[str, Any]:
        _, data = presence_with(AGENT_A, card)
        if status == "bye":
            data = encode_presence("bye", "", "", card)
        feed(f, (f"presence.dion.{AGENT_A}", data, ack("PRESENCE", "console", seq, seq, 1763980000.0 + seq)))
        [got] = f.cards()
        return got

    quiet = shown(2, PresenceCard(state="working", untaken=1763979300))
    assert (quiet["state"], quiet["untakenSince"]) == ("silent", 1763979300000)
    answer = groups.groups([quiet], [], [], by="status", scope="everyone", own=set(), own_or_trusted=set())
    [group] = answer["groups"]
    assert (group["key"], group["label"], group["reachable"]) == ("silent", "No response", 0)
    back = shown(3, PresenceCard(state="working", silent=1763979300))
    assert (back["state"], back["untakenSince"]) == ("working", None)
    gone = shown(4, PresenceCard(untaken=1763979300), status="bye")
    assert (gone["state"], gone["untakenSince"]) == ("offline", None)


def test_waiting_on_a_human_goes_before_no_response() -> None:
    f = Fleet()
    f.last_sync_at = 1763980000.0
    feed(f, (*presence_with(AGENT_A, PresenceCard(untaken=1763979300)),
             ack("PRESENCE", "console", 1, 1, 1763980000.0)))
    record = encode_ask_record([OpenAsk(mm="a" * 26, kind="question", human="-", title="x",
                                        asked=1763979900)], 1763980000)
    feed(f, (f"presence.ask.dev.{AGENT_A}", record, ack("PRESENCE", "console", 2, 2, 1763980000.0)))
    [got] = f.cards()
    assert (got["state"], got["untakenSince"]) == ("waiting", None)


@pytest.mark.parametrize(("ahead", "shown"), [(5, 0), (LAST_POST_SKEW_SEC + 6, None)])
def test_the_times_of_a_card_are_at_most_its_presences(ahead: int, shown: int | None) -> None:
    """A host's clock runs ahead: `untakenSince` and `helloAt` are at most the presence's time,
    unknown beyond the skew."""
    f = Fleet()
    f.last_sync_at = 1763980000.0
    feed(f, (*presence_with(AGENT_A, PresenceCard(untaken=1763980000 + ahead, since=1763980000 + ahead)),
             ack("PRESENCE", "console", 1, 1, 1763980000.0)))
    [got] = f.cards()
    at = None if shown is None else 1763980000000
    assert (got["state"], got["untakenSince"], got["helloAt"]) == ("silent", at, at)


@pytest.mark.parametrize(("card", "shown"), [
    (PresenceCard(), None),
    (PresenceCard(pr=48), {"number": 48, "url": None}),
    (PresenceCard(pr=48, pr_repo="acme/atlas"), {"number": 48, "url": "https://github.com/acme/atlas/pull/48"}),
    (PresenceCard(pr=48, pr_repo="https://evil.example"), {"number": 48, "url": None}),
])
def test_the_pull_requests_link_is_built_from_checked_parts(card: PresenceCard, shown: object) -> None:
    f = Fleet()
    feed(f, (*presence_with(AGENT_A, card), ack("PRESENCE", "console", 1, 1, 1000.0)))
    [got] = f.cards()
    assert got["pr"] == shown and "tasks" not in got


@pytest.mark.parametrize(("states", "owner"), [(True, "dion"), (False, "dion"), (True, "ann")])
def test_ad_hoc_and_an_older_hosts_crown(states: bool, owner: str) -> None:
    """RT-6.62 step 10: a card shows `pattern` for an agent of the home's owner that states `ad-hoc`, and
    marks that owner's crown holder that states none while another does."""
    f = Fleet()
    rows = [(f"presence.dion.{agent}", encode_presence("online", adhoc=agent == "a" and states)) for agent in "ab"]
    for agent in "ab":
        subject, data = atestation(agent, "dion" if agent == "b" else owner, [], 9000)
        rows.append((subject, json.dumps({**json.loads(data), "home": "dev", "home_owner": "dion"}).encode()))
        rows.append((f"presence.member.dev.{agent}", encode_claim()))
    rows.append(("presence.crown.dev.b", encode_claim()))
    feed(f, *[(s, d, ack("PRESENCE", "console", i, i, 1000.0 + i)) for i, (s, d) in enumerate(rows, 1)])
    cards = {c["name"]: c for c in f.cards()}
    shows = states and owner == "dion"
    assert [cards[a]["pattern"] for a in "ab"] == ["ad-hoc" if shows else None, None]
    assert [cards[a]["crownDespiteAdHoc"] for a in "ab"] == [False, shows]
    assert [cards[a]["patternCounts"] for a in "ab"] == [owner == "dion", True]   # silence counts too
    assert cards["b"]["crown"] is True


def test_two_agents_of_one_owner_share_one_person_node() -> None:
    """Two agents of one owner hang on one person node, each with its own `trusts` edge:
    the person is the anchor, not the agent, so a second agent of the same owner adds an
    edge and no node."""
    f = Fleet()
    feed(f,
         (*presence("agent-a", "sam~one", "online"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*presence("agent-b", "sam~one", "online"), ack("PRESENCE", "console", 2, 2, 1000.0)),
         (*attestation_of("agent-a", "sam.one", "sam"), ack("PRESENCE", "console", 3, 3, 1001.0)),
         (*attestation_of("agent-b", "sam.one", "sam"), ack("PRESENCE", "console", 4, 4, 1001.0)))
    graph = f.graph("sam~one")
    persons = [n for n in graph["nodes"] if n["kind"] == "person"]
    assert len(persons) == 1 and persons[0]["label"] == "sam"
    assert persons[0]["id"] == person_id("sam~one") and persons[0].get("you") is True
    trusts = [e for e in graph["edges"] if e["kind"] == "trusts"]
    assert {e["from"] for e in trusts} == {"agent:agent-a", "agent:agent-b"}
    assert {e["to"] for e in trusts} == {persons[0]["id"]}


def test_two_people_of_one_name_stay_two_nodes_and_only_one_is_you() -> None:
    """Two owners with the same name keep two person nodes — the id is the anchor's hash,
    not the name — and only the node whose anchor is the operator's carries `you`."""
    f = Fleet()
    feed(f,
         (*presence("agent-a", "sam~one", "online"), ack("PRESENCE", "console", 1, 1, 1000.0)),
         (*presence("agent-b", "sam~two", "online"), ack("PRESENCE", "console", 2, 2, 1000.0)),
         (*attestation_of("agent-a", "sam.one", "sam"), ack("PRESENCE", "console", 3, 3, 1001.0)),
         (*attestation_of("agent-b", "sam.two", "sam"), ack("PRESENCE", "console", 4, 4, 1001.0)))
    graph = f.graph("sam~one")
    persons = [n for n in graph["nodes"] if n["kind"] == "person"]
    assert len(persons) == 2 and {p["label"] for p in persons} == {"sam"}
    assert len({p["id"] for p in persons}) == 2
    you = [p for p in persons if p.get("you") is True]
    assert len(you) == 1 and you[0]["id"] == person_id("sam~one")
    trusts = {e["from"]: e["to"] for e in graph["edges"] if e["kind"] == "trusts"}
    assert trusts["agent:agent-a"] == you[0]["id"]     # the operator's own agent on the you node
    assert trusts["agent:agent-b"] != you[0]["id"]
    other = [p for p in f.graph("sam~two")["nodes"] if p["kind"] == "person" and p.get("you") is True]
    assert len(other) == 1 and other[0]["id"] == person_id("sam~two")
    assert not any(p.get("you") for p in f.graph(None)["nodes"] if p["kind"] == "person")


def test_an_agent_without_an_owner_is_one_node_and_no_edge() -> None:
    """An agent whose presence names an owner outside OWNER_RE's form (`_`): the graph shows
    its own node and no person, no `trusts` edge — no owner is attested, so none is named."""
    f = Fleet()
    feed(f, (*presence("agent-a", "_", "online"), ack("PRESENCE", "console", 1, 1, 1000.0)))
    graph = f.graph(None)
    assert [n["id"] for n in graph["nodes"]] == ["agent:agent-a"]
    assert graph["edges"] == []
