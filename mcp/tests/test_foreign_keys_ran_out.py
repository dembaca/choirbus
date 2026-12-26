"""RT-6.63 step 4, RT-6.55 step 2, #1635: the owner's key list record runs out in a running process. A list this host
no longer has counts as one not read yet, never as one it never had: a checked Nobody holds on, and a newer record
makes the signed setting count again at once. The process, the fixtures and the helpers are those of
`test_foreign_unattested`; only the host's wall clock is set ahead here, so a record's `exp` passes when a test says."""

from __future__ import annotations

import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from test_foreign_unattested import (ME, Process, _clock, _keys, _lasts, _set, _settled, asked,  # noqa: F401 — the fixtures
                                     start)
from test_ownerkeys import _entry, _rec
from test_pinning import OWN

from choirbus import foreignrecord, ownerkeys, trust


def _ahead(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The host's wall clock for the key list, the pins and the setting, set ahead by hand: a record's `exp` passes
    when the test says so, not when a slow machine happens to get there first."""
    ahead = [0.0]
    wall = SimpleNamespace(time=lambda: time.time() + ahead[0], monotonic=time.monotonic, sleep=time.sleep,
                           gmtime=time.gmtime, strftime=time.strftime)  # ownerkeys dates its reports (#1674)
    for module in (ownerkeys, trust, foreignrecord):
        monkeypatch.setattr(module, "time", wall)
    return ahead


async def _counts(level: str) -> None:
    """The signed setting counts as it is: no wait, no doubt, nothing ran out."""
    got = await foreignrecord.current()
    assert (got.level, got.wait, got.doubt) == (level, False, False) and "run out" not in got.why, got
    assert not trust.load().unread and "warning" not in ownerkeys.info()


async def test_a_running_process_keeps_a_checked_nobody_once_the_owner_s_key_list_ran_out(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.63 step 4, #1635: the owner's key list record runs out (`exp`) in a running process and no new one comes.
    A list this host no longer has is not one it never had, so the checked Nobody counts on, past the wait too."""
    clock, ahead = _clock(monkeypatch), _ahead(monkeypatch)
    p, now = start(), time.time()
    p.keys = (_keys(exp=int(now) + 600),)
    await p.replayed(now)
    await _set("nobody")
    await p.inbox.ensure_connected()
    await _counts("nobody")  # checked in this process before the list runs out
    ahead[0] = 601  # the record's `exp` passes on the host's own clock
    assert ownerkeys.info()["warning"].startswith("the newest key list record has run out")
    await p.dm(7, now + 4)
    await _settled()
    await _lasts(clock, foreignrecord.WAIT_SEC + 1)
    await p.dm(8, now + 5)
    await _settled()
    assert p.reached() == [] and not asked
    got = await foreignrecord.current()
    assert got.level == "nobody" and "run out" in got.why, got


async def test_a_newer_key_list_after_one_ran_out_makes_the_signed_nobody_count_again_at_once(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.63 step 4, #1635, the way back: the owner's list ran out in a running process and the checked Nobody
    held on; a newer record with a later `exp` comes, and the signed Nobody judges again with no wait, not in doubt."""
    clock, ahead = _clock(monkeypatch), _ahead(monkeypatch)
    p, now = start(), time.time()
    p.keys = (_keys(exp=int(now) + 600),)
    await p.replayed(now)
    raw = await _set("nobody")
    await p.inbox.ensure_connected()
    await _counts("nobody")  # checked in this process before the list runs out
    ahead[0] = 601  # the record's `exp` passes on the host's own clock
    await _lasts(clock, foreignrecord.WAIT_SEC + 1)
    held = await foreignrecord.current()
    assert held.level == "nobody" and "run out" in held.why, held
    # the login service's next record, a later `iat` and `exp`
    assert ownerkeys.offer(_rec(_entry(OWN), anchor=ME, iat=int(now) + 601), ME, 99)
    assert not trust.load().unread and "warning" not in ownerkeys.info()
    got = await foreignrecord.current()
    assert (got.level, got.why, got.wait, got.doubt, got.record) == ("nobody", "", False, False, raw), got
    await p.dm(7, now + 4)
    await _settled()
    assert p.reached() == [] and not asked
