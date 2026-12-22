"""Two installations on one login store (#1330, RT-6.55 step 6): each keeps its own memory of the
owner's keys; the one memory every installation shared before 0.131.0 is taken over by the
installation whose record names its console, or by none. Split from test_ownerkeys.py, whose
fixtures and helpers it uses."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_ownerkeys import MEM, _creds, _entry, _rec, _see, _state_now, make_host
from test_pinning import NOW, ORIGIN, OWN, OWN_PHONE, OWNER, Dev

from choirbus import keystore, ownerkeys, trust


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return make_host(tmp_path, monkeypatch)


INST_A = ("https://kc.example.test/realms/bus", "agent-bus")     # conftest's TEST_INSTALLATION
INST_B = ("https://sso.other.test/realms/team", "choirbus")
RP_B, ORIGIN_B = "console.other.test", "https://console.other.test"
B_KEY = Dev.make("owner-at-b")


def _at(inst: tuple[str, str] | None, raw: bytes | None = None) -> trust.State:
    """A session of installation `inst`: only that installation's record (if any) is read."""
    ownerkeys.reset()
    ownerkeys.bind_installation(lambda: inst)
    if raw is not None:
        _see(raw)
    return _state_now()


def _legacy_entry(raw: bytes) -> dict[str, Any]:
    """What a host before 0.131.0 wrote into the shared owner_keys for the record `raw`."""
    return ownerkeys.first_use(ownerkeys.parse_record(raw, NOW + 60), NOW)


def _write_legacy(host: Path, raw: bytes) -> bytes:
    ownerkeys.save_memory({OWNER: _legacy_entry(raw)}, name=ownerkeys.ENTRY)
    return (host / "owner_keys").read_bytes()


def _rec_b(*devs: Dev) -> bytes:
    return _rec(*(_entry(d) for d in devs), rp=RP_B, origin=ORIGIN_B)


def test_a_key_at_one_installation_leaves_the_other_as_a_new_host(host: Path) -> None:
    """#1330's four rows: B with no key on an empty store and after A's first use is unpinned (names),
    as on a new host; B with a key of its own pins its own key; each in its own memory."""
    assert not _at(INST_B).pinned                                       # row 1: unpinned, by names
    st = _at(INST_A, _rec(_entry(OWN)))                                 # row 2: A pins its one key
    assert st.pinned and _creds(st) == {OWN.cred}
    assert (host / keystore.owner_keys_entry(*INST_A)).exists() and not (host / "owner_keys").exists()
    assert not _at(INST_B).pinned                                       # row 3: no pin without pins
    st = _at(INST_B, _rec_b(B_KEY))                                     # row 4: B's own first use
    assert st.pinned and _creds(st) == {B_KEY.cred}
    assert _creds(_at(INST_A, _rec(_entry(OWN)))) == {OWN.cred}         # A unchanged


def test_the_shared_memory_goes_to_the_installation_its_record_names_and_is_never_written(host: Path) -> None:
    """#1330: an entry a host before 0.131.0 wrote into owner_keys is taken over whole by the
    installation whose record names its relying party id and origin, never a first use; the shared
    file stays byte for byte, for a host before 0.131.0 on the same store."""
    before = _write_legacy(host, _rec(_entry(OWN), _entry(OWN_PHONE)))
    st = _at(INST_A, _rec(_entry(OWN), _entry(OWN_PHONE)))
    assert _creds(st) == {OWN.cred, OWN_PHONE.cred}
    own = json.loads((host / keystore.owner_keys_entry(*INST_A)).read_text())["owners"][OWNER]
    # the old host's entry, not a first use at the takeover (NOW + 120)
    assert own["first_keys"] == [OWN.cred, OWN_PHONE.cred] and own["first_seen"] == NOW and own["origin"] == ORIGIN
    assert any("taken over" in c for c in ownerkeys.info().get("changes", []))
    assert (host / "owner_keys").read_bytes() == before


def test_the_other_installation_is_closed_before_the_takeover_and_a_new_host_after_it(host: Path) -> None:
    """#1330: B's record names another console than the shared entry: whose it is is not clear, so
    nothing counts and the problem says what to do; once A took the entry over, it is A's, and B is a
    new host: its own key counts, and with no key it is unpinned."""
    _write_legacy(host, _rec(_entry(OWN)))
    st = _at(INST_B, _rec_b(B_KEY))
    assert st.pinned and _creds(st) == set()
    assert "before 0.131.0" in st.problem and ORIGIN in st.problem and "CB_OWNER_PIN" in st.problem
    assert _at(INST_B).pinned and not _creds(_at(INST_B))               # no record yet: closed too
    _at(INST_A, _rec(_entry(OWN)))                                      # A's session takes it over
    assert _creds(_at(INST_B, _rec_b(B_KEY))) == {B_KEY.cred}
    ownerkeys.save_memory({}, name=keystore.owner_keys_entry(*INST_B))  # B before its first key
    assert not _at(INST_B).pinned


def test_a_console_that_moved_before_or_after_the_takeover_stays_closed(host: Path) -> None:
    """#1330, the check within one installation unchanged: a record of another relying party or
    origin than the shared entry is taken over by nobody (before), and one other than this
    installation's own memory counts nothing (after)."""
    _write_legacy(host, _rec(_entry(OWN)))
    moved = _rec(_entry(OWN), rp="new.example.test", origin="https://new.example.test")
    st = _at(INST_A, moved)                                             # before: no takeover, closed
    assert st.pinned and _creds(st) == set() and not (host / keystore.owner_keys_entry(*INST_A)).exists()
    _at(INST_A, _rec(_entry(OWN)))                                      # the takeover
    st = _at(INST_A, moved)                                             # after: its own check
    assert st.pinned and _creds(st) == set() and "another relying party id or origin" in st.problem


def test_a_withheld_record_within_one_installation_counts_nothing_and_says_whose_memory(host: Path) -> None:
    """#1330: with a memory and no record read, nothing counts, and bus_info names the console."""
    _at(INST_A, _rec(_entry(OWN)))
    st = _at(INST_A)
    assert st.pinned and _creds(st) == set()
    assert "no record read yet" in ownerkeys.info()["problem"] and ORIGIN in ownerkeys.info()["problem"]


def test_each_installation_has_its_own_lock(host: Path) -> None:
    """#1330: a held lock of A's memory closes A (tried again, not cached) and never B."""
    _at(INST_A, _rec(_entry(OWN)))
    held = os.open(host / (keystore.owner_keys_entry(*INST_A) + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        import fcntl
        fcntl.flock(held, fcntl.LOCK_EX)
        assert _creds(_at(INST_B, _rec_b(B_KEY))) == {B_KEY.cred}
        assert _creds(_at(INST_A, _rec(_entry(OWN)))) == set()
    finally:
        os.close(held)


def test_an_installation_not_known_counts_nothing_unless_nothing_is_there(host: Path) -> None:
    """#1330: without a running login the memory has no name: no record and no memory is names, as
    before; anything else counts nothing and is tried again."""
    assert not _at(None).pinned
    st = _at(None, _rec(_entry(OWN)))
    assert st.pinned and _creds(st) == set() and "installation is not known" in st.problem


def test_the_same_console_under_another_issuer_or_client_keeps_the_remembered_keys(host: Path) -> None:
    """#1330, the review: the console's issuer or client id changed (a moved realm), so the
    installation's name changed, the console did not. Its entry is taken over from the other file
    whole, and a key new on the server without a `key-added` follows but never approves, as before."""
    _at(INST_A, _rec(_entry(OWN)))
    moved = ("https://kc.example.test/realms/moved", "agent-bus")
    st = _at(moved, _rec(_entry(OWN), _entry(OWN_PHONE), iat=NOW + 9))
    assert _creds(st) == {OWN.cred, OWN_PHONE.cred}
    assert st.pins[0].approves == frozenset({OWN.cred})                    # no first use for the new key
    own = json.loads((host / keystore.owner_keys_entry(*moved)).read_text())["owners"][OWNER]
    at_a = json.loads((host / MEM).read_text())["owners"][OWNER]
    assert own["first_keys"] == [OWN.cred] and own["first_seen"] == at_a["first_seen"]
    assert any("another issuer or client" in c for c in ownerkeys.info().get("changes", []))
    st = _at(INST_B, _rec_b(B_KEY))                                        # another console: no takeover
    assert _creds(st) == {B_KEY.cred} and st.pins[0].approves == frozenset({B_KEY.cred})


def test_a_held_lock_of_the_shared_memory_is_tried_again(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1330, the review: a held lock of the shared owner_keys closes this look only, not until the
    next record."""
    import fcntl

    monkeypatch.setattr(ownerkeys, "LOCK_SEC", 0.1)
    _write_legacy(host, _rec(_entry(OWN)))
    held = os.open(host / "owner_keys.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    st = _at(INST_A, _rec(_entry(OWN)))
    assert st.pinned and _creds(st) == set() and "before 0.131.0" in st.problem
    os.close(held)                                                         # released: no new record
    assert _creds(_state_now()) == {OWN.cred}


def test_a_full_memory_takes_no_entry_over(host: Path) -> None:
    """#1330, uqfn's read: a memory with eight owners takes no ninth, by first use or by takeover."""
    _write_legacy(host, _rec(_entry(OWN)))
    full = {f"anchor-{i}": _legacy_entry(_rec(_entry(OWN))) for i in range(ownerkeys.MAX_ANCHORS)}
    ownerkeys.save_memory(full, name=MEM)
    st = _at(INST_A, _rec(_entry(OWN)))
    assert st.pinned and _creds(st) == set() and "eight owners" in ownerkeys.info().get("problem", st.problem)
    assert OWNER not in json.loads((host / MEM).read_text())["owners"]
