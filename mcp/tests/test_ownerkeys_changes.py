"""RT-6.55 step 11 (#1674): what `bus_info.trust.keys.changes` says and for how long: each report with
its time, and no report that a key counts once the memory lists that key no more, also when another
process took the removal in. Never what counts. Split from test_ownerkeys.py, whose helpers it uses."""
from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_ownerkeys import MEM, _creds, _entry, _rec, _see, _state_now, make_host
from test_ownerkeys_login import _keys, _who
from test_pinning import BOB, BOB_PC, NOW, OWN, OWNER, Dev

from choirbus import ownerkeys, trust

HERE = ("https://kc.example.test/realms/bus", "agent-bus")   # conftest's TEST_INSTALLATION
# Two keys of one label: the label can be reused, the credential id cannot.
FIRST, SECOND = Dev.make("1-key"), Dev.make("2-key")
AT = "2027-01-15T08:02:00Z"  # NOW + 120, the time `_state_now` looks at

# A second server of the same installation: its own process on the same login store.
OTHER = """
import json, sys
from pathlib import Path
from choirbus import keystore, ownerkeys, trust
folder, owner, issuer, client, now = sys.argv[1:]
keystore.store_directory = lambda environ=None, folder_=None: Path(folder)
ownerkeys.bind(lambda: owner, lambda: owner)
ownerkeys.bind_installation(lambda: (issuer, client))
ownerkeys.offer(sys.stdin.buffer.read(), owner, 9, int(now))
ownerkeys.overlay(trust.UNPINNED, int(now))
print(json.dumps(ownerkeys.info(int(now))))
"""


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return make_host(tmp_path, monkeypatch)


def _labelled(dev: Dev) -> dict[str, Any]:
    return {**_entry(dev), "label": "laptop"}


def _other_process(host: Path, raw: bytes) -> list[str]:
    """Another process takes the record `raw` into the memory; its own `changes`."""
    ran = subprocess.run([sys.executable, "-c", OTHER, str(host), OWNER, *HERE, str(NOW + 120)],
                         input=raw, capture_output=True, timeout=60, check=True)
    return json.loads(ran.stdout)["changes"]


def _changes() -> list[str]:
    """What `bus_info` shows after a fresh look, as `trust.info` takes one."""
    _state_now()
    return ownerkeys.info(NOW + 120).get("changes", [])


def _new(dev: Dev) -> str:
    return f"{AT} new on the server: laptop ({dev.cred[:8]}): counts for following, waiting for a signed key-added " \
           "before it counts for approvals"


def _added() -> None:
    """This process remembers the owner's first key and takes in `FIRST`, added later."""
    _see(_rec(_entry(OWN)))
    _state_now()
    _see(_rec(_entry(OWN), _labelled(FIRST), iat=NOW + 5), seq=2)
    assert _changes() == [f"{AT} first use: the owner's 1 key(s) from the server's list are remembered", _new(FIRST)]


GONE = _rec(_entry(OWN), iat=NOW + 9, removed={FIRST.cred: NOW + 8})


@pytest.mark.parametrize("read_here_too", [False, True])
def test_a_removal_another_process_took_in_ends_the_new_report(host: Path, monkeypatch: pytest.MonkeyPatch,
                                                                read_here_too: bool) -> None:
    """The reported case, before and after this process reads the record of the removal itself."""
    _added()
    assert _other_process(host, GONE) == [f"{AT} removed on the server: {FIRST.cred[:8]}"]
    if read_here_too:
        _see(GONE, seq=9)
    monkeypatch.setattr(ownerkeys.time, "time", lambda: float(NOW + 120))
    shown = trust.info(NOW + 120)["keys"]                                    # as bus_info asks
    assert shown["keys"] == [OWN.name] and shown["changes"] == [
        f"{AT} first use: the owner's 1 key(s) from the server's list are remembered"]


def test_a_removal_this_process_took_in_leaves_the_removal_alone(host: Path) -> None:
    _added()
    _see(GONE, seq=3)
    assert _changes()[1:] == [f"{AT} removed on the server: {FIRST.cred[:8]}"]
    _see(_rec(_entry(OWN), _labelled(FIRST), iat=NOW + 12), seq=4)
    assert _changes()[-1].startswith(f"{AT} listed again after its removal: laptop")
    _see(_rec(_entry(OWN), iat=NOW + 15), seq=5)                             # listed again, then gone again
    assert not [c for c in _changes() if "counts for following" in c]


@pytest.mark.parametrize("elsewhere", [False, True])
def test_the_same_label_under_another_key_does_not_keep_the_old_report(host: Path, elsewhere: bool) -> None:
    _added()
    raw = _rec(_entry(OWN), _labelled(SECOND), iat=NOW + 9, removed={FIRST.cred: NOW + 8})
    if elsewhere:
        assert _new(SECOND) in _other_process(host, raw)
    _see(raw, seq=9)
    assert [c for c in _changes() if "new on the server" in c] == ([] if elsewhere else [_new(SECOND)])
    assert _creds(_state_now()) == {OWN.cred, SECOND.cred}


def _garbage(path: Path) -> None:
    path.write_text("{")


def _too_open(path: Path) -> None:
    path.chmod(0o644)


@pytest.mark.parametrize("break_it", [_garbage, _too_open])
def test_a_memory_that_cannot_be_read_ends_no_report(host: Path, break_it: Callable[[Path], None]) -> None:
    _added()
    path = host / MEM
    good = path.read_bytes()
    break_it(path)
    assert _new(FIRST) in _changes() and ownerkeys.info(NOW + 120)["problem"]
    path.write_bytes(good)
    path.chmod(0o600)
    assert _new(FIRST) in _changes() and "problem" not in ownerkeys.info(NOW + 120)
    _other_process(host, GONE)
    assert _new(FIRST) not in _changes()


def test_another_owner_of_this_host_ends_no_report_of_the_first(host: Path) -> None:
    _added()
    _who(BOB, BOB)
    _keys(BOB, BOB_PC)
    assert _new(FIRST) in _changes()                                         # the memory still lists it, under its owner


def test_the_newest_reports_are_kept_up_to_the_limit(host: Path) -> None:
    ownerkeys._note(NOW + 120, *(ownerkeys.Change(f"n{i}") for i in range(ownerkeys.CHANGES_KEPT + 5)))
    kept = ownerkeys.info(NOW + 120)["changes"]
    assert len(kept) == ownerkeys.CHANGES_KEPT and (kept[0], kept[-1]) == (f"{AT} n5", f"{AT} n24")
