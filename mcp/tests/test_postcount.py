"""RT-6.37 step 6 (#1644): how often the agent posted in its home in the last 24 hours, as its presence states it:
right, also across a restart, or not stated; and never in the way of a post."""

from __future__ import annotations

import errno
import re
import stat
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from choirbus import a2a, compose, natsbus, ownpost, postcount, server, session_file, stats
from choirbus.model import Post

from test_ownpost import DM, UID, WORK, _Chat

T = 1_790_000_100  # the start of five minutes
DAY = 24 * 3600


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(postcount, "_kept", None)


class _Clock:
    """The host's clocks, for the counter alone."""

    now: float = T
    wrong: float = 0  # how far somebody set the wall clock ahead

    def time(self) -> float:
        return self.now + self.wrong

    def clock_gettime(self, _which: int) -> float:
        return self.now - T


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    it = _Clock()
    monkeypatch.setattr(postcount, "time", it)
    return it


_ids = iter(range(10**6))


def _post(clock: _Clock, kind: str | None = None, channel: str = WORK) -> None:
    ownpost.record(UID, channel, Post(id=f"n1:home:{next(_ids) + 1}", channel_id=channel, kind=kind, message="on it",
                                      create_at=int(clock.now * 1000)))


def _stated(channel: str = WORK) -> tuple[int, str | None] | None:
    return postcount.stated(UID, channel, ownpost.read(UID))


def _restart(monkeypatch: pytest.MonkeyPatch) -> None:
    postcount.flush(5)
    monkeypatch.setattr(postcount, "_kept", None)


def test_a_session_that_never_posted_states_none_and_then_each_post(clock: _Clock) -> None:
    assert T % postcount.BUCKET_SEC == 0
    assert _stated() == (0, None)
    _post(clock)
    _post(clock)
    assert _stated() == (2, "000000000002")
    clock.now += 299
    assert _stated() == (2, "000000000002")
    clock.now += 1
    _post(clock)
    assert _stated() == (3, "000000000021")
    clock.now = T + 11 * 300
    assert _stated() == (3, "210000000000")
    clock.now = T + 13 * 300
    assert _stated() == (3, None)
    clock.now = T + DAY - 1
    assert _stated() == (3, None)
    clock.now = T + DAY
    assert _stated() == (1, None)
    clock.now = T + DAY + 300
    assert _stated() == (0, None)


def test_more_than_35_posts_in_five_minutes_are_one_digit_and_all_counted(clock: _Clock) -> None:
    for _ in range(40):
        _post(clock)
    assert _stated() == (40, "00000000000z")


@pytest.mark.parametrize("kind", [a2a.ASK, a2a.PERMISSION, a2a.ASK_LINK, a2a.ASK_MODE, a2a.MANDATE, *a2a.SERVER_OWN])
def test_an_ask_and_the_servers_own_lines_are_no_posts(clock: _Clock, kind: str) -> None:
    _post(clock)
    _post(clock, kind=kind)
    assert _stated() == (1, "000000000001")


def test_the_count_goes_on_after_a_restart_and_the_file_holds_numbers_only(
        clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    _post(clock)
    clock.now += 600
    _post(clock)
    _post(clock, kind=a2a.ASK)  # the latest own post, though not counted
    _restart(monkeypatch)
    clock.now += 60
    assert _stated() == (2, "000000000101")
    _post(clock)
    assert _stated() == (3, "000000000102")
    postcount.flush(5)
    kept = postcount.path(UID)
    assert re.fullmatch(r"SINCE=\d+\nAT=\d+\nTOTAL=\d+\n(\d+ \d+\n)+", kept.read_text())
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    clock.now = T + 2 * DAY
    _post(clock)
    postcount.flush(5)
    assert len(kept.read_text().splitlines()) == 4  # what is older than a day is gone


def test_the_successor_of_a_session_takes_the_count_over() -> None:
    """RT-6.2 step 9: a restarted session has a new name and gets its state copied, the count with the rest."""
    assert "posts" in session_file.STATE_KINDS


def _missing(p: Path) -> None:
    p.unlink()


def _with(text: str) -> Any:
    return lambda p: p.write_text(text)


def _a_directory(p: Path) -> None:
    p.unlink()
    p.mkdir()


@pytest.mark.parametrize("spoil", [
    _missing, _a_directory, _with(""), _with("junk"), _with("SINCE=0\nAT=x\nTOTAL=0\n"),
    lambda p: p.write_bytes(b"\xff\xfe\x00"),
    lambda p: p.write_text(p.read_text()[:-2]),                                     # cut off
    lambda p: p.write_text(re.sub(r"\n\d+ 2", f"\n{T + DAY} 2", p.read_text())),    # of a day to come
    lambda p: p.write_text(re.sub(r"AT=\d+", "AT=1", p.read_text())),               # posts it does not know
])
def test_a_file_missing_or_broken_states_no_number_for_a_day_and_fails_no_post(
        clock: _Clock, monkeypatch: pytest.MonkeyPatch, spoil: Any) -> None:
    _post(clock)
    _post(clock)
    assert _stated() == (2, "000000000002")
    postcount.flush(5)
    spoil(postcount.path(UID))
    _restart(monkeypatch)
    clock.now += 600
    assert _stated() is None
    _post(clock)
    assert ownpost.read(UID)["AT"] == str(clock.now * 1000)  # the post was remembered
    assert _stated() is None
    clock.now += DAY - 1
    assert _stated() is None
    clock.now += 1
    _post(clock)
    assert _stated() == (1, "000000000001")


def test_the_day_that_began_anew_goes_on_after_another_restart(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    _post(clock)
    postcount.flush(5)
    postcount.path(UID).unlink()
    _restart(monkeypatch)
    clock.now += 600
    assert _stated() is None  # the day begins, before any post
    _restart(monkeypatch)
    clock.now += DAY
    assert _stated() == (0, None)


def test_two_servers_under_one_name_state_no_part_as_the_whole(
        clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    _post(clock)
    first = postcount._kept
    _restart(monkeypatch)  # the second server; the first one lives on
    clock.now += 60
    _post(clock)
    assert _stated() == (2, "000000000002")  # it took the file over and has seen every post
    second = postcount._kept
    monkeypatch.setattr(postcount, "_kept", first)
    clock.now += 60
    assert _stated() is None  # one post of the other's is not in its count
    _post(clock)
    monkeypatch.setattr(postcount, "_kept", second)
    assert _stated() is None
    _restart(monkeypatch)
    clock.now += DAY - 1
    assert _stated() is None  # nor does the server after them take a part for the whole
    clock.now += 1
    assert _stated() is not None


@pytest.mark.parametrize("wrong", [2 * DAY, 3600, -3600])
def test_a_clock_set_and_set_right_again_is_no_day_without_posts(clock: _Clock, wrong: int) -> None:
    _post(clock)
    assert _stated() == (1, "000000000001")
    clock.now += 60
    clock.wrong = wrong
    assert _stated() is None
    clock.now += 60
    clock.wrong = 0
    assert _stated() is None
    clock.now += DAY
    assert _stated() == (0, None)


def test_a_clock_corrected_by_seconds_and_a_host_asleep_keep_the_count(clock: _Clock) -> None:
    _post(clock)
    clock.now += 60
    clock.wrong = -20
    assert _stated() == (1, "000000000001")
    clock.now += 8 * 3600  # both clocks run on while the host sleeps
    assert _stated() == (1, None)
    # time.monotonic() would not: the steady clock is the one that does
    assert postcount._STEADY == getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)


def test_the_count_is_of_one_home(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    _post(clock)
    _restart(monkeypatch)
    assert _stated("other") is None and _stated("") is None and postcount.stated("", WORK, {}) is None


def test_a_full_disk_fails_no_post_and_the_next_server_states_no_number(
        clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    _post(clock)
    postcount.flush(5)
    whole = session_file.write_private

    def full(p: Path, text: str) -> None:
        if p.name.startswith("posts-"):
            raise OSError(errno.ENOSPC, "No space left on device")
        whole(p, text)

    monkeypatch.setattr(session_file, "write_private", full)
    clock.now += 600
    _post(clock)
    assert ownpost.read(UID)["AT"] == str(clock.now * 1000)
    assert _stated() == (2, "000000000101")  # this process knows
    _restart(monkeypatch)
    assert postcount.path(UID).read_text() == ""
    assert _stated() is None


def test_a_disk_that_hangs_holds_no_post_back(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = threading.Event()
    monkeypatch.setattr(postcount, "_write", lambda p, text: gate.wait(20))
    try:
        start = time.monotonic()
        for _ in range(3):
            _post(clock)
        assert _stated() == (3, "000000000003")
        assert time.monotonic() - start < 1
    finally:
        gate.set()
        postcount.flush(5)


@pytest.mark.asyncio
async def test_the_goodbye_remembered_twice_is_one_post(clock: _Clock) -> None:
    client = compose.Remembered(_Chat())
    await client.post("HELLO @agent-me", props={"a2a": a2a.annotate("HELLO")})
    assert await ownpost.bye(client, UID) == "BYE posted"  # by the client and by bye() itself
    assert _stated() == (2, "000000000002")


@pytest.mark.asyncio
async def test_a_post_in_the_home_sends_the_presence_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.37 step 1: what the presence states of a post goes out with it, not with the next heartbeat. Not for a
    direct message or a line of the server's own, nor for a goodbye: the bye that follows says it."""
    soon: list[int] = []

    class _Nats:
        def presence_soon(self) -> None:
            assert ownpost.read(UID)["MSG"]  # the presence reads the post it is sent for
            soon.append(1)

    monkeypatch.setattr(compose, "nats_port_of", lambda port: _Nats())
    client = compose.Remembered(_Chat())
    await client.post("PROGRESS · on it", root_id="r" * 26)
    assert len(soon) == 1
    await client.post("may I?", props={"a2a": {"kind": a2a.ASK}})
    assert len(soon) == 2
    await client.post("hi", channel_id=DM)
    await client.post("still open", props={"a2a": {"kind": a2a.REMINDER}})
    await client.post("`BYE` · done")
    assert len(soon) == 2


def test_the_presence_states_the_count(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stats, "_uid", UID)
    monkeypatch.setattr(server, "_hello", {})
    _post(clock)
    card = server._presence_card(WORK)
    assert (card.posts, card.post_curve) == (1, "000000000001")
    assert natsbus.decode_presence_card(natsbus.encode_presence("online", card=card)).posts == 1
    assert server._presence_card().posts is None  # the home's id not read


def test_the_exit_waits_for_the_file(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """The process leaves with os._exit, which waits for no thread: what the goodbye counted is written before."""
    class _Client:
        token = None

        def shutdown_sync(self) -> str:
            return "no session"

    whole = session_file.write_private

    def slow(p: Path, text: str) -> None:
        if p.name.startswith("posts-"):
            time.sleep(0.2)
        whole(p, text)

    monkeypatch.setattr(session_file, "write_private", slow)
    monkeypatch.setattr(server, "_client", _Client())
    monkeypatch.setattr(server, "_exit_handled", False)
    monkeypatch.setattr(server, "_nats_bye_sync", lambda: _post(clock))
    server._cleanup_on_exit()
    assert "TOTAL=1\n" in postcount.path(UID).read_text()
