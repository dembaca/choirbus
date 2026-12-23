"""RT-6.55 step 7a (#1397): the owner the login service attests must be the person of the host's own
Keycloak login, compared by the anchor. A captured login service writes the attestation; what it can
and cannot do with the owner's name, the anchor, the trusted list and the time is pinned here."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_natsbus import _unit_bus
from test_ownerkeys import MEM, _creds, _entry, _pin_line, _rec, _see, _state_now, make_host
from test_pinning import ANN_PC, BOB_PC, NOW, OWN

from choirbus import keystore, ownerkeys, ownerpin, trust
from choirbus.natsbus import Attestation, NatsBus

ALICE, BOB = "alice", "bob"
SUB = "6f1c0f0e-6f5e-4a53-9f0e-0c6f3f1f9a11"  # an anchor that is the person's `sub` (RISK-19)


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = make_host(tmp_path, monkeypatch)
    _who(ALICE, ALICE)
    return folder


def _who(attested: str, login: str) -> None:
    ownerkeys.bind(lambda: attested, lambda: login)


def _keys(anchor: str, *devs: Any, iat: int = NOW, seq: int = 1) -> None:
    _see(_rec(*(_entry(d) for d in devs), anchor=anchor, iat=iat), seq=seq, anchor=anchor)


def _owners(folder: Path) -> dict[str, Any]:
    return json.loads((folder / MEM).read_text())["owners"]


def _nothing_counts(st: trust.State) -> bool:
    return st.pinned and bool(st.problem) and st.pins == () and st.trusted(NOW + 120) == {}


# --- another owner than the login's ------------------------------------------------------------

@pytest.mark.parametrize("bob_has_keys", [False, True])
@pytest.mark.parametrize("remembered", [False, True])
def test_another_owner_than_the_hosts_own_login_counts_nothing(host: Path, bob_has_keys: bool, remembered: bool) -> None:
    """The reported case: pinned for alice, then bob attested. Closed with and without a memory, also
    when bob has a key list (no silent first use of it); `bus_info` names both; alice counts again after."""
    if remembered:
        _keys(ALICE, OWN)
        assert _creds(_state_now()) == {OWN.cred}
    before = (host / MEM).read_bytes() if remembered else None
    if bob_has_keys:
        _keys(BOB, BOB_PC)
    _who(BOB, ALICE)
    assert _nothing_counts(_state_now())
    shown = ownerkeys.info(NOW + 120)
    assert (shown["attested_owner"], shown["own_login"]) == (BOB, ALICE)
    assert BOB in shown["problem"] and ALICE in shown["problem"]
    assert ((host / MEM).read_bytes() if (host / MEM).exists() else None) == before
    _who(ALICE, ALICE)
    st = _state_now()
    assert _creds(st) == ({OWN.cred} if remembered else set()) and st.pinned is remembered
    assert "own_login" not in ownerkeys.info(NOW + 120)


async def test_an_unsigned_yes_does_not_approve_when_the_attestation_names_another_owner(host: Path) -> None:
    """#1397's run: pinned for alice, bob attested with alice still in the trusted list."""
    from test_planb_piece4 import _attest, _world

    port, _inner, fake = _world()
    _keys(ALICE, OWN)
    assert trust.pinned()
    _who(BOB, ALICE)
    _attest(fake, fake.name, (BOB, "bob"), ((ALICE, "alice"),))
    assert port.permission_approves(ALICE) is False and port.permission_refuses(ALICE) is False
    assert await port.trusted_humans() == {}


def _bus(login: str = ALICE) -> NatsBus:
    """A real NatsBus, which binds its own attestation and its own login."""
    bus, _events = _unit_bus()
    assert bus._owner == ALICE
    bus._owner = login
    bus._server_now = float(NOW)
    return bus


def _attested(bus: NatsBus, seq: int, anchor: str, name: str, *, exp: float = NOW + 3600,
              trusted: tuple[tuple[str, str], ...] = ()) -> None:
    bus._keep_attestation(bus.name, seq, NOW + seq, Attestation(anchor, name, trusted, False, exp))


@pytest.mark.parametrize("anchor, name, counts", [
    (ALICE, "alice", True),
    (ALICE, "bob", True),        # the name alone changes nothing: the keys hang on the anchor
    (BOB, "alice", False),       # the right name beside a foreign anchor
    (SUB, "alice", False),       # alice's `sub`: her host would have stopped with NameMismatch (RISK-19)
    ("alice.", "alice", False), ("alic", "alice", False),
])
def test_the_attested_anchor_decides_and_never_the_name_beside_it(host: Path, anchor: str, name: str, counts: bool) -> None:
    bus = _bus()
    _keys(ALICE, OWN)
    _keys(anchor, OWN if counts else BOB_PC)
    _attested(bus, 1, anchor, name)
    st = _state_now()
    assert _creds(st) == ({OWN.cred} if counts else set()) and st.pinned
    if not counts:
        assert _nothing_counts(st) and not (host / MEM).exists()


def test_the_comparison_folds_no_case(host: Path) -> None:
    """The agent's name is made of both as they are, so a host that starts has them byte for byte alike."""
    bus = _bus("Alice")
    _keys(ALICE, OWN)
    _attested(bus, 1, ALICE, "alice")
    assert _nothing_counts(_state_now())


# --- what a captured login service can still do -------------------------------------------------

def test_switching_the_owner_back_and_forth_opens_nothing_and_changes_no_memory(host: Path) -> None:
    bus = _bus()
    _keys(ALICE, OWN)
    _keys(BOB, BOB_PC)
    _attested(bus, 1, ALICE, "alice")
    assert _creds(_state_now()) == {OWN.cred}
    before = (host / MEM).read_bytes()
    for seq in range(2, 8):
        foreign = seq % 2 == 0
        _attested(bus, seq, BOB if foreign else ALICE, "alice")
        st = _state_now()
        assert _nothing_counts(st) if foreign else _creds(st) == {OWN.cred}
        assert (host / MEM).read_bytes() == before


def test_an_attestation_that_runs_out_or_is_withheld_opens_nothing(host: Path) -> None:
    bus = _bus()
    assert _state_now() == trust.UNPINNED                                    # a new host, nothing attested yet
    _keys(ALICE, OWN)
    _attested(bus, 1, ALICE, "alice")
    assert _creds(_state_now()) == {OWN.cred}
    bus._server_now = NOW + 7200.0
    assert _nothing_counts(_state_now()) and "owner is not known" in _state_now().problem


async def test_a_false_trusted_list_beside_the_right_anchor_adds_nobody(host: Path) -> None:
    from test_planb_piece4 import _attest, _world

    port, _inner, fake = _world()
    _keys(ALICE, OWN)
    _attest(fake, fake.name, (ALICE, "alice"), (("mallory", "mallory"),))
    assert await port.own_anchors() == frozenset({ALICE})
    assert port.permission_refuses("mallory") is False and port.permission_approves("mallory") is False


def test_a_memory_kept_for_this_run_only_closes_as_a_written_one(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The store cannot be written: the first use is remembered for the run, and letting the attestation
    run out is no way back to names."""
    def full(*_a: Any, **_kw: Any) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(ownerkeys, "save_memory", full)
    _keys(ALICE, OWN)
    assert _creds(_state_now()) == {OWN.cred} and not (host / MEM).exists()
    _who("", ALICE)
    assert _nothing_counts(_state_now())
    _who(BOB, ALICE)
    assert _nothing_counts(_state_now())
    _who(ALICE, ALICE)
    ownerkeys._records.clear()                                               # no record, no running login
    ownerkeys.bind_installation(lambda: None)
    assert _nothing_counts(_state_now())


# --- the installation changes hands ------------------------------------------------------------

def test_another_person_who_logs_in_is_like_a_new_host_and_the_earlier_entry_stays(host: Path) -> None:
    """Login and attestation agree on bob: names while bob has no key, then a first use, told with the
    number of owners remembered; alice's entry is untouched and counts when she is back."""
    _keys(ALICE, OWN)
    assert _state_now().pinned
    alices = _owners(host)[ALICE]
    _who(BOB, BOB)
    assert _state_now() == trust.UNPINNED and ownerkeys.info(NOW + 120)["elsewhere"] == 1
    _keys(BOB, BOB_PC)
    assert _creds(_state_now()) == {BOB_PC.cred}
    assert _owners(host)[ALICE] == alices and set(_owners(host)) == {ALICE, BOB}
    (first,) = [c for c in ownerkeys.info(NOW + 120)["changes"] if "other owner(s)" in c]
    assert "first use" in first and "1 other owner(s) remembered here stay" in first
    _who(ALICE, ALICE)
    assert _creds(_state_now()) == {OWN.cred} and _owners(host)[ALICE] == alices


# --- a side that is not known now, and no stale result ------------------------------------------

def test_an_own_login_not_known_now_counts_nothing_with_a_memory_and_says_why(host: Path) -> None:
    _keys(ALICE, OWN)
    assert _state_now().pinned
    _who(ALICE, "")
    assert _nothing_counts(_state_now()) and "own login is not known" in ownerkeys.info(NOW + 120)["problem"]
    _who(BOB, "")                                                            # no entry and no record of bob: still no names
    assert _nothing_counts(_state_now()) and "own login is not known" in ownerkeys.info(NOW + 120)["problem"]
    _who(ALICE, ALICE)
    assert _creds(_state_now()) == {OWN.cred}


def test_an_own_login_not_known_now_without_a_memory_is_as_before_and_takes_no_first_use(host: Path) -> None:
    """No memory and no key listed: names, as before. A listed key is not remembered under an owner
    nothing confirms: closed until the login is known, then the first use."""
    _who(ALICE, "")
    assert _state_now() == trust.UNPINNED
    _keys(ALICE, OWN)
    assert _nothing_counts(_state_now()) and not (host / MEM).exists()
    _who(ALICE, ALICE)
    assert _creds(_state_now()) == {OWN.cred} and set(_owners(host)) == {ALICE}


def test_the_order_of_a_normal_start_ends_open(host: Path) -> None:
    """A restart with a memory: first neither side, then the login, the attestation, the record: closed
    until the last, and none of the closed looks lasts."""
    _keys(ALICE, OWN)
    assert _state_now().pinned
    ownerkeys.reset()
    _who("", "")
    assert _nothing_counts(_state_now())
    bus = _bus()
    assert _nothing_counts(_state_now())
    _attested(bus, 1, ALICE, "alice")
    assert _nothing_counts(_state_now()) and "own_login" not in ownerkeys.info(NOW + 120)
    _keys(ALICE, OWN)
    assert _creds(_state_now()) == {OWN.cred}


def test_no_result_is_kept_over_a_change_of_either_side(host: Path) -> None:
    sides = [ALICE, ALICE]
    ownerkeys.bind(lambda: sides[0], lambda: sides[1])
    _keys(ALICE, OWN)
    assert _creds(_state_now()) == {OWN.cred}
    for attested, login, open_ in ((ALICE, BOB, False), (ALICE, ALICE, True), (BOB, ALICE, False),
                                   (ALICE, ALICE, True), (ALICE, "", False), (ALICE, ALICE, True)):
        sides[:] = [attested, login]
        assert _creds(_state_now()) == ({OWN.cred} if open_ else set()), (attested, login)
        assert _state_now().pinned


# --- the fixed pin -----------------------------------------------------------------------------

def test_the_fixed_pin_names_its_anchor_itself_and_is_unchanged(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CB_OWNER_PIN", _pin_line(OWN, anchor=ALICE))
    monkeypatch.setattr(ownerpin, "_cache", None)
    _keys(ALICE, OWN, ANN_PC)
    for login in (ALICE, "", BOB):
        _who(ALICE, login)
        assert _creds(_state_now()) == {OWN.cred}
    _keys(BOB, BOB_PC)
    _who(BOB, ALICE)
    assert _nothing_counts(_state_now()) and "anchor is not this session's owner" in ownerkeys.info()["problem"]
    assert not (host / MEM).exists() and keystore.store_directory() == host
