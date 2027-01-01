"""RT-6.70 (#1643): the crown holder measures its role record before it writes (`roles.fit_role_record`).
It drops expired outcomes first, then the oldest by the order the holder recorded them, never a
reviewer and never a `used` outcome whose wish is still valid; the result always decodes."""
from __future__ import annotations

import random

import pytest

from choirbus import roles
from choirbus.roles import HeldOutcome, Outcome, Reviewer

N = 1800000000


def _name(prefix: str) -> str:
    return (prefix + "-").ljust(128, "q")


def _reviewers(count: int = 8) -> list[Reviewer]:
    return [Reviewer(agent=_name(f"rev{i}"), since=N - i, state="ending", until=N + 28800) for i in range(count)]


def _held(i: int, outcome: str = "declined", until: int = N + 3600, role: str = "reviewer") -> HeldOutcome:
    why = "ä" * 120 if outcome == "declined" else None
    return HeldOutcome(Outcome(agent=_name(f"own{i}"), role=role, iat=N, outcome=outcome, why=why), until)


def _decoded(raw: bytes) -> roles.RoleRecord:
    assert len(raw) <= roles.MAX_ROLE_RECORD_BYTES
    record = roles.decode_role_record(raw, N, N)
    assert isinstance(record, roles.RoleRecord), record
    return record


def _agents(record: roles.RoleRecord) -> list[str]:
    return [o.agent for o in record.wishes]


def test_everything_fits_unchanged() -> None:
    wishes = [_held(0, "done"), _held(1, "used", role="crown")]
    record = _decoded(roles.fit_role_record(_reviewers(2), wishes, N))
    assert record.wishes == tuple(h.outcome for h in wishes)
    assert len(record.reviewers) == 2


def test_expired_go_first_then_the_oldest() -> None:
    """Twelve declined outcomes with long names: about seven fit. The expired ones (positions 5 and
    9) go before any valid one, then the valid ones from the front of the holder's order."""
    wishes = [_held(i, until=N if i in (5, 9) else N + 3600) for i in range(12)]
    record = _decoded(roles.fit_role_record(_reviewers(), wishes, N))
    kept = _agents(record)
    assert _name("own5") not in kept and _name("own9") not in kept
    positions = [i for i in range(12) if _name(f"own{i}") in kept]
    valid = [i for i in range(12) if i not in (5, 9)]
    assert 0 < len(positions) < len(valid) and positions == valid[len(valid) - len(positions):]  # the newest stay


def test_order_is_the_holders_not_iat() -> None:
    """An outcome's iat is the wish's identifier from the console's clock, never compared as a time:
    the first-recorded goes first even with the highest iat."""
    wishes = [HeldOutcome(Outcome(agent=_name(f"own{i}"), role="reviewer", iat=N + 1000 - i, outcome="declined",
                                  why="ä" * 120), N + 3600) for i in range(12)]
    kept = _agents(_decoded(roles.fit_role_record(_reviewers(), wishes, N)))
    assert _name("own0") not in kept and _name("own11") in kept


def test_reviewers_are_never_dropped() -> None:
    reviewers = _reviewers()
    wishes = [_held(i) for i in range(16)]
    record = _decoded(roles.fit_role_record(reviewers, wishes, N))
    assert record.reviewers == tuple(reviewers)


def test_a_valid_used_survives_as_the_oldest() -> None:
    wishes = [_held(0, "used", role="crown")] + [_held(i) for i in range(1, 16)]
    kept = _agents(_decoded(roles.fit_role_record(_reviewers(), wishes, N)))
    assert kept[0] == _name("own0") and _name("own1") not in kept


def test_an_expired_used_may_go() -> None:
    wishes = [_held(0, "used", until=N, role="crown")] + [_held(i) for i in range(1, 16)]
    kept = _agents(_decoded(roles.fit_role_record(_reviewers(), wishes, N)))
    assert _name("own0") not in kept


def test_at_most_sixteen_outcomes_by_the_same_order() -> None:
    reviewers = [Reviewer(agent="r", since=N, state="active")]
    wishes = [HeldOutcome(Outcome(agent=f"a{i}", role="reviewer", iat=N, outcome="done"),
                          N if i == 10 else N + 3600) for i in range(20)]
    kept = _agents(_decoded(roles.fit_role_record(reviewers, wishes, N)))
    assert len(kept) == roles.MAX_OUTCOMES
    assert kept == [f"a{i}" for i in range(20) if i not in (0, 1, 2, 10)]


def test_too_many_valid_used_raises() -> None:
    """Twelve valid `used` outcomes with long names beside eight long reviewers do not fit; the holder
    gets an error and writes nothing rather than drop a crown wish's `used`."""
    wishes = [_held(i, "used", role="crown") for i in range(12)]
    with pytest.raises(roles.RecordTooLarge):
        roles.fit_role_record(_reviewers(), wishes, N)
    assert _decoded(roles.fit_role_record(_reviewers(), wishes[:11], N))


def test_more_than_eight_reviewers_raises() -> None:
    with pytest.raises(roles.RecordTooLarge):
        roles.fit_role_record(_reviewers(9), [], N)


def _random_input(rng: random.Random) -> tuple[list[Reviewer], list[HeldOutcome]]:
    reviewers = [Reviewer(agent=f"r{i}-" + "x" * rng.randrange(1, 124), since=N - rng.randrange(10**6),
                          state="ending", until=N + rng.randrange(1, 28800)) if rng.random() < 0.5 else
                 Reviewer(agent=f"r{i}-" + "x" * rng.randrange(1, 124), since=N, state="active")
                 for i in range(rng.randrange(9))]
    wishes = []
    for i in range(rng.randrange(40)):
        outcome = rng.choice(roles.OUTCOMES)
        role = "crown" if outcome == "used" else rng.choice(roles.ROLES)
        why = rng.choice(["ä", "€", "😀", "x"]) * rng.randrange(1, 61) if outcome == "declined" else None
        until = N + rng.randrange(-3600, 3600)
        if outcome == "used" and rng.random() < 0.8:
            until = N - rng.randrange(3600)  # most used wishes long past, so the protected ones fit
        wishes.append(HeldOutcome(Outcome(agent=f"w{i}-" + "y" * rng.randrange(1, 124), role=role,
                                          iat=N - rng.randrange(7200), outcome=outcome, why=why), until))
    return reviewers, wishes


def test_random_large_inputs_always_decode() -> None:
    rng = random.Random(1643)
    for _ in range(500):
        reviewers, wishes = _random_input(rng)
        try:
            raw = roles.fit_role_record(reviewers, wishes, N)
        except roles.RecordTooLarge:
            protected = [h for h in wishes if h.outcome.outcome == "used" and h.until > N]
            assert len(roles.encode_role_record(reviewers, [h.outcome for h in protected])) > roles.MAX_ROLE_RECORD_BYTES \
                or len(protected) > roles.MAX_OUTCOMES
            continue
        record = _decoded(raw)
        assert record.reviewers == tuple(r for r in reviewers if r.until is None or r.until > N)
        kept = set(record.wishes)
        assert all(h.outcome in kept for h in wishes if h.outcome.outcome == "used" and h.until > N)
        assert [o for o in (h.outcome for h in wishes) if o in kept] == list(record.wishes)  # order kept
        if any(h.outcome not in kept and h.until > N for h in wishes):  # a valid one went: no expired stayed
            assert not any(h.outcome in kept and h.until <= N and not (h.outcome.outcome == "used" and h.until > N)
                           for h in wishes)
