"""#1329: the console reads the replay of a consumer the login service made anew for a new agent,
with one connection and across a renewal's overlap of two (RT-6.43 step 4)."""

from __future__ import annotations

from console_server.dedupe import Dedupe

C = "svc-own-name"


def reply(sseq: int, cseq: int) -> str:
    return f"$JS.ACK.PRESENCE.{C}.1.{sseq}.{cseq}.1700000000000000000.0"


def taken(d: Dedupe, conn: int, *pairs: tuple[int, int]) -> list[tuple[int, int]]:
    """The (sseq, cseq) of the deliveries on `conn` that are read."""
    return [(s, c) for s, c in pairs if d.take(reply(s, c), conn)]


def test_a_replay_on_the_same_connection_is_read_whole() -> None:
    d = Dedupe()
    d.join(1)
    assert taken(d, 1, (10, 1), (11, 2), (12, 3)) == [(10, 1), (11, 2), (12, 3)]
    assert taken(d, 1, (10, 1), (11, 2), (12, 3), (20, 4)) == [(10, 1), (11, 2), (12, 3), (20, 4)]


def test_the_other_connections_copy_during_an_overlap_is_dropped() -> None:
    d = Dedupe()
    d.join(1)
    assert taken(d, 1, (10, 1), (11, 2)) == [(10, 1), (11, 2)]
    d.join(2)                                   # the renewal's connection, after two were read
    assert taken(d, 1, (12, 3)) == [(12, 3)]
    assert taken(d, 2, (12, 3)) == []           # the same delivery on the second connection
    assert taken(d, 2, (13, 4)) == [(13, 4)]
    assert taken(d, 1, (13, 4)) == []


def test_the_replay_after_a_renewal_is_read_whole_with_equal_records() -> None:
    d = Dedupe()
    d.join(1)
    assert taken(d, 1, (10, 1), (11, 2), (12, 3)) == [(10, 1), (11, 2), (12, 3)]
    d.join(2)
    # the consumer is made anew; both connections get its replay from 1, the same records
    assert taken(d, 2, (10, 1), (11, 2), (12, 3)) == [(10, 1), (11, 2), (12, 3)]
    assert taken(d, 1, (10, 1), (11, 2), (12, 3)) == []     # the first connection's copies


def test_the_replay_after_a_renewal_is_read_whole_with_a_record_renewed_between() -> None:
    d = Dedupe()
    d.join(1)
    assert taken(d, 1, (10, 1), (11, 2), (12, 3)) == [(10, 1), (11, 2), (12, 3)]
    d.join(2)
    assert taken(d, 2, (10, 1), (12, 2), (15, 3)) == [(10, 1), (12, 2), (15, 3)]   # (11, 2) was renewed as 15
    assert taken(d, 1, (10, 1), (12, 2), (15, 3)) == []


def test_the_old_consumers_tail_on_the_other_connection_is_dropped() -> None:
    d = Dedupe()
    d.join(1)
    assert taken(d, 1, (10, 1), (11, 2)) == [(10, 1), (11, 2)]
    d.join(2)
    assert taken(d, 2, (10, 1), (11, 2)) == [(10, 1), (11, 2)]      # the new consumer, on the second
    assert taken(d, 1, (12, 3)) == []                               # the old consumer's late delivery


def test_another_consumers_delivery_is_dropped() -> None:
    d = Dedupe()
    d.join(1)
    assert d.take(reply(10, 1), 1) == C
    assert d.take(reply(11, 1).replace(C, "other"), 1) == ""


def test_a_connection_that_joined_before_the_new_consumer_was_read_is_not_left_behind() -> None:
    """#1767: the renewal's connect makes the consumer anew, the old connection reads it only after the
    new one joined. The new one is not taken for the old consumer's tail."""
    d = Dedupe()
    d.join(1)
    assert taken(d, 1, (10, 1), (11, 2)) == [(10, 1), (11, 2)]
    d.join(2)                                                       # the last consumer sequence: 2
    assert taken(d, 1, (10, 1), (11, 2), (12, 3), (13, 4)) == [(10, 1), (11, 2), (12, 3), (13, 4)]
    assert taken(d, 2, (14, 5)) == [(14, 5)]                        # its first delivery, after the replay
    assert taken(d, 1, (14, 5)) == []
    assert taken(d, 2, (15, 6)) == [(15, 6)]


def test_a_new_connection_that_read_before_the_old_one_read_the_new_consumer_is_not_left_behind() -> None:
    """#1767: the new connection reads a delivery of the consumer made anew before the old one reads the
    first of its replay."""
    d = Dedupe()
    d.join(1)
    assert taken(d, 1, (10, 1), (11, 2)) == [(10, 1), (11, 2)]
    d.join(2)
    assert taken(d, 2, (13, 4)) == [(13, 4)]                        # after the replay, above what was read
    assert taken(d, 1, (10, 1), (11, 2), (12, 3)) == [(10, 1), (11, 2), (12, 3)]
    assert taken(d, 2, (14, 5)) == [(14, 5)]
    assert taken(d, 1, (14, 5)) == []

