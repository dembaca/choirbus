"""RT-6.63 step 4: another process holds the lock of the memory of the owner's keys (RT-6.55 step 6) for longer than
`ownerkeys.LOCK_SEC`. Nothing counts for that look, and it passes: a request waits as while the key list is not read. A
lock file or a memory that cannot be used stays so: today's rule. The process and its records are test_foreign_unattested's."""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from test_foreign_unattested import (Process, _clock, _earlier, _set, _settled, asked,  # noqa: F401  # fixtures
                                     start)
from test_natsbus import until
from test_ownerkeys import _creds, _entry, _rec, host  # noqa: F401  # host: a fixture
from test_ownerkeys_installations import INST_A, _at, _write_legacy
from test_pinning import OWN

from choirbus import asks, foreignrecord, foreignsweep, gate, ownerkeys, trust


class Lock:
    """The lock of a memory in the login store, as another process holds it."""

    def __init__(self, store: Path) -> None:
        self.store, self.fd = store, -1

    def hold(self, name: str) -> None:
        self.store.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.fd = os.open(self.store / f"{name}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)

    def release(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
        self.fd = -1


@pytest.fixture
def lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Lock]:
    monkeypatch.setattr(ownerkeys, "LOCK_SEC", 0.01)
    out = Lock(tmp_path / "login")
    yield out
    out.release()


async def _known(start: Callable[[], Process], now: float) -> bytes:  # noqa: F811
    """An earlier process read a setting, which the host's login store notes."""
    p = start()
    await p.replayed(now)
    raw = await _set()
    await p.end()
    return raw


async def test_a_request_waits_while_another_process_holds_the_memory_s_lock(
        start: Callable[[], Process], asked: list[str], lock: Lock) -> None:  # noqa: F811
    now = time.time()
    raw = await _known(start, now)
    p = start()
    lock.hold(ownerkeys.memory_name())
    await p.replayed(now + 1, raw)
    await p.inbox.ensure_connected()
    assert "held by another process" in trust.load().problem and trust.trusted() == {}
    assert (await foreignrecord.current()).wait and await gate.active(p.inbox.client)
    post = await p.dm(7, now + 2)
    await until(lambda: p.kept(post) is not None, what="the held entry")
    await _settled()
    assert p.reached() == [] and not asked
    lock.release()
    await until(lambda: bool(asked), what="the ask")
    await _settled()
    assert len(asked) == 1 and p.reached() == [] and p.kept(post).ask == asked[0]


async def test_the_first_sweep_is_not_done_while_the_memory_s_lock_is_held(
        start: Callable[[], Process], asked: list[str], lock: Lock) -> None:  # noqa: F811
    now = time.time()
    raw, post = await _earlier(start, asked, now)
    p = start()
    lock.hold(ownerkeys.memory_name())
    await p.replayed(now + 2, raw)
    await p.dm(7, now + 1)
    await p.inbox.ensure_connected()
    await _settled()
    assert p.me not in foreignsweep._SWEPT and p.kept(post).ask == asked[0] and asks.is_open(p.me, asked[0])
    lock.release()
    await until(lambda: len(asked) == 2, what="the new ask")
    await _settled()
    await p.inbox._foreign.connected()
    await _settled()
    assert len(asked) == 2 and p.kept(post).ask == asked[1] and p.me in foreignsweep._SWEPT and p.reached() == []


async def test_past_the_wait_for_the_lock_today_s_rule_holds(
        start: Callable[[], Process], lock: Lock, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    clock, now = _clock(monkeypatch), time.time()
    raw = await _known(start, now)
    p = start()
    lock.hold(ownerkeys.memory_name())
    await p.replayed(now + 1, raw)
    assert (await foreignrecord.current()).wait
    for _ in range(int(foreignrecord.WAIT_SEC // 60) + 1):  # looked at all the while, as a held post's timer does
        clock[0] += 60
        got = await foreignrecord.current()
    assert not got.wait and got.level == foreignrecord.AS_TODAY


async def test_a_host_that_knows_no_setting_waits_for_no_lock(
        start: Callable[[], Process], lock: Lock) -> None:  # noqa: F811
    p = start()
    lock.hold(ownerkeys.memory_name())
    await p.replayed(time.time())
    assert trust.load().unread and not (await foreignrecord.current()).wait


async def test_a_lock_file_that_cannot_be_opened_is_no_wait(
        start: Callable[[], Process], tmp_path: Path) -> None:  # noqa: F811
    """It does not pass by itself: a link stays one."""
    now = time.time()
    raw = await _known(start, now)
    path = tmp_path / "login" / f"{ownerkeys.memory_name()}.lock"
    path.unlink(missing_ok=True)
    path.symlink_to(tmp_path / "elsewhere")
    p = start()
    await p.replayed(now + 1, raw)
    state = trust.load()
    assert "cannot be opened" in state.problem and not state.unread and not (await foreignrecord.current()).wait


def test_the_held_lock_of_the_memory_from_before_0_131_is_such_a_wait_too(host: Path, lock: Lock) -> None:  # noqa: F811
    """The shared memory an installation takes its entry over from (#1330)."""
    _write_legacy(host, _rec(_entry(OWN)))
    lock.hold(ownerkeys.ENTRY)
    st = _at(INST_A, _rec(_entry(OWN)))
    assert st.unread and "before 0.131.0" in st.problem
    lock.release()
    st = _at(INST_A, _rec(_entry(OWN)))
    assert _creds(st) == {OWN.cred} and not st.unread


def test_a_lock_file_of_that_memory_that_cannot_be_opened_is_none(host: Path, tmp_path: Path) -> None:  # noqa: F811
    _write_legacy(host, _rec(_entry(OWN)))
    (host / f"{ownerkeys.ENTRY}.lock").unlink(missing_ok=True)
    (host / f"{ownerkeys.ENTRY}.lock").symlink_to(tmp_path / "elsewhere")
    st = _at(INST_A, _rec(_entry(OWN)))
    assert "cannot be opened" in st.problem and not st.unread
