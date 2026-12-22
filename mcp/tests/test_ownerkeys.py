"""RT-6.55: the owner's keys at a host from the login service's key list record, with no command at
the host: the record (newest by `iat`, no future, at most seven days), the memory (first use, the
intersection with the record, removed keys, approvals from first keys or a verified `key-added`), the
fixed pin (`CB_OWNER_PIN`, `CB_OWNER_PIN_FILE`, always the intersection), the gate the record alone
closes (no `trust.json` is read from 0.130.0, ADR-038), and what each right can and cannot do."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_pinning import ANN, ANN_PC, BOB_PC, NOW, ORIGIN, OWN, OWN_PHONE, OWNER, RP, Dev, _key_added

from choirbus import config, keystore, natsbus, ownerkeys, ownerpin, pinning, signedobj, trust
from choirbus.signedobj import SignedObjectError as Refused
from choirbus.signedobj import b64u

DAY = 86400
THIRD = Dev.make("owner-tablet")
# This installation's memory (#1330): conftest binds every test to TEST_INSTALLATION.
MEM = keystore.owner_keys_entry("https://kc.example.test/realms/bus", "agent-bus")


def _entry(dev: Dev, added: Any = None, *, at: int = NOW) -> dict[str, Any]:
    out = {"credential_id": dev.cred, "alg": "ES256", "public_key": dev.key["pub"], "label": dev.name, "added": at}
    if added is not None:
        out["key_added"] = added
    return out


def _chain(new: Dev, signer: Dev, *, at: int = NOW) -> str:
    """The `key-added` envelope the record carries for `new`, as the login service stores it."""
    c = _key_added(new, signer)
    return b64u(pinning.make_envelope(dict(c.obj), dict(c.proofs)))


def _rec(*keys: dict[str, Any], iat: int = NOW, removed: dict[str, int] | None = None, rp: str = RP,
         origin: str = ORIGIN, anchor: str = OWNER, exp: int | None = None) -> bytes:
    return signedobj.canonical({
        "v": 1, "anchor": anchor, "rp_id": rp, "origin": origin, "iat": iat, "exp": exp or iat + 7 * DAY,
        "keys": list(keys), "removed": [{"credential_id": c, "at": at} for c, at in (removed or {}).items()]})


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host with no settings directory, a private login store and this session's owner `OWNER`."""
    ownerkeys.reset()
    monkeypatch.setattr(keystore, "store_directory", lambda environ=None, folder=None: tmp_path / "login")
    monkeypatch.delenv("CB_OWNER_PIN", raising=False)
    monkeypatch.delenv("CB_OWNER_PIN_FILE", raising=False)
    monkeypatch.delenv("CORRAL_SANDBOX", raising=False)
    ownerkeys.bind(lambda: OWNER)
    monkeypatch.setattr(ownerpin, "_cache", None)
    return tmp_path / "login"


def _see(raw: bytes, seq: int = 1, anchor: str = OWNER) -> None:
    ownerkeys.offer(raw, anchor, seq, NOW + 60)


def _state_now(at: int = NOW + 120) -> trust.State:
    return ownerkeys.overlay(trust.UNPINNED, at)


def _creds(st: trust.State) -> set[str]:
    return {k["cred"] for p in st.pins for k in p.keys}


def _memory(host: Path) -> dict[str, Any]:
    return json.loads((host / MEM).read_text())["owners"][OWNER]


# --- the record --------------------------------------------------------------------------------

def test_a_record_is_canonical_bounded_and_not_from_the_future() -> None:
    raw = _rec(_entry(OWN))
    assert ownerkeys.parse_record(raw, NOW + 60).keys[0].cred == OWN.cred
    assert ownerkeys.parse_record(_rec(), NOW + 60).keys == ()               # an empty list is a record
    loose = json.dumps(json.loads(raw), indent=1).encode()
    for bad, rule in ((loose, "record"), (_rec(_entry(OWN), iat=NOW + 301), "iat-future"),
                      (_rec(_entry(OWN), exp=NOW + 7 * DAY + 1), "life"), (_rec(_entry(OWN), exp=NOW), "life")):
        with pytest.raises(Refused) as e:
            ownerkeys.parse_record(bad, NOW)
        assert e.value.rule == rule or rule == "record"
    nine = [_entry(Dev.make(f"d{i}")) for i in range(9)]
    with pytest.raises(Refused):
        ownerkeys.parse_record(_rec(*nine), NOW + 60)
    ownerkeys.parse_record(_rec(_entry(OWN), iat=NOW + 300), NOW)           # the skew passes


def test_a_record_names_the_subjects_anchor_and_only_the_owners_counts(host: Path) -> None:
    with pytest.raises(Refused):
        _see(_rec(_entry(ANN_PC), anchor=ANN), anchor=OWNER)                # the body names another anchor
    _see(_rec(_entry(ANN_PC), anchor=ANN), anchor=ANN)                      # another person's record is held, not used
    assert _state_now() == trust.UNPINNED
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == {OWN.cred}
    assert ownerkeys.record_of(ANN) is not None


def test_only_the_newest_record_by_iat_then_sequence_is_held(host: Path) -> None:
    _see(_rec(_entry(OWN), iat=NOW + 10), seq=5)
    _see(_rec(_entry(OWN), iat=NOW), seq=9)                                  # older, later in the stream
    assert ownerkeys.record_of(OWNER).iat == NOW + 10                        # type: ignore[union-attr]
    _see(_rec(_entry(OWN, at=1), iat=NOW + 10), seq=4)                       # the same second, an earlier sequence
    assert ownerkeys.record_of(OWNER).seq == 5                               # type: ignore[union-attr]
    _see(_rec(_entry(OWN, at=2), iat=NOW + 10), seq=6)
    assert ownerkeys.record_of(OWNER).seq == 6                               # type: ignore[union-attr]


# --- first use and the memory ------------------------------------------------------------------

def test_the_first_use_remembers_the_records_keys_and_a_record_with_none_is_no_first_use(host: Path) -> None:
    assert _state_now() == trust.UNPINNED                                   # nothing registered, nothing read: as before
    _see(_rec())
    st = _state_now()                                                        # every key removed: nothing counts, no memory made
    assert st.pinned and st.problem and _creds(st) == set() and not (host / MEM).exists()
    _see(_rec(_entry(OWN), _entry(OWN_PHONE, _chain(OWN_PHONE, OWN)), iat=NOW + 5), seq=2)
    st = _state_now()
    assert st.pinned and _creds(st) == {OWN.cred, OWN_PHONE.cred} and st.trusted(NOW + 120) == {OWNER: ""}
    mem = _memory(host)
    assert mem["first_keys"] == [OWN.cred, OWN_PHONE.cred] and mem["rp_id"] == RP and mem["newest_iat"] == NOW + 5
    assert oct((host / MEM).stat().st_mode & 0o777) == "0o600"
    assert any("first use" in line for line in ownerkeys.info()["changes"])


def test_a_memory_without_a_record_and_a_record_without_keys_leave_nothing_counting(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    assert _state_now().pinned
    ownerkeys.reset()                                                        # a restart: the memory stays, the record is not read yet
    st = _state_now()
    assert st.pinned and st.problem and _creds(st) == set() and st.trusted(NOW + 120) == {}
    _see(_rec(iat=NOW + 5), seq=2)                                           # the person removed every key
    st = _state_now()
    assert st.pinned and _creds(st) == set() and st.trusted(NOW + 120) == {}
    assert _memory(host)["keys"] == [] or all(k["credential_id"] != OWN.cred for k in _memory(host)["keys"])
    _see(_rec(_entry(OWN), iat=NOW + 9), seq=3)                              # a key listed again after the removal
    assert _creds(_state_now()) == {OWN.cred}                                # for following; never for approvals (below)


def test_a_key_counts_only_while_the_record_and_the_memory_hold_it(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == {OWN.cred}
    path = host / MEM
    doc = json.loads(path.read_text())
    mem = doc["owners"][OWNER]
    mem["keys"].append({"credential_id": BOB_PC.cred, "alg": "ES256", "public_key": BOB_PC.key["pub"],
                        "label": "evil", "seen": NOW, "approvals_since": NOW})   # the agent adds its own key
    mem["first_keys"].append(BOB_PC.cred)
    path.write_text(json.dumps(doc))
    assert _creds(_state_now()) == {OWN.cred}                                # the record does not list it
    mem["keys"] = []                                                         # the agent removes the key
    path.write_text(json.dumps(doc))
    ownerkeys.reset()
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == set()                                     # it counts nothing, never back on its own
    path.unlink()                                                            # deleting the memory is a new first use
    ownerkeys.reset()
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == {OWN.cred}


def test_a_key_new_on_the_server_follows_at_once_and_approves_only_with_a_verified_key_added(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    _state_now()                                                             # the first use: the owner's first key
    _see(_rec(_entry(OWN), _entry(OWN_PHONE), _entry(THIRD, _chain(THIRD, ANN_PC)), iat=NOW + 5), seq=2)
    st = _state_now()
    assert _creds(st) == {OWN.cred, OWN_PHONE.cred, THIRD.cred}              # all three follow, reported
    pin = st.pins[0]
    assert pin.approves == frozenset({OWN.cred})                             # no key-added / one a stranger's key signed
    lines = " ".join(ownerkeys.info()["changes"])
    assert "new on the server: owner-phone" in lines and "waiting for a signed key-added" in lines
    _see(_rec(_entry(OWN), _entry(OWN_PHONE), _entry(THIRD, _chain(THIRD, ANN_PC)),
              _entry(Dev.make("owner-watch"), _chain(OWN_PHONE, OWN)), iat=NOW + 9), seq=3)
    assert _state_now().pins[0].approves == frozenset({OWN.cred})            # a chain for another key proves nothing for it


def test_a_key_signed_in_by_a_counting_key_approves_and_keeps_it_when_the_signer_is_removed(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    _see(_rec(_entry(OWN), _entry(OWN_PHONE, _chain(OWN_PHONE, OWN)), iat=NOW + 5), seq=2)
    assert _state_now().pins[0].approves == frozenset({OWN.cred, OWN_PHONE.cred})
    _see(_rec(_entry(OWN_PHONE, _chain(OWN_PHONE, OWN)), iat=NOW + 9, removed={OWN.cred: NOW + 8}), seq=3)
    st = _state_now()
    assert _creds(st) == {OWN_PHONE.cred} and st.pins[0].approves == frozenset({OWN_PHONE.cred})
    mem = _memory(host)
    assert OWN.cred not in mem["first_keys"] and {"credential_id": OWN.cred, "at": NOW + 8} in mem["removed"]


def test_a_removed_key_stays_removed_for_approvals_whatever_arrives_later(host: Path) -> None:
    _see(_rec(_entry(OWN), _entry(OWN_PHONE)))
    _see(_rec(_entry(OWN), iat=NOW + 5, removed={OWN_PHONE.cred: NOW + 4}), seq=2)
    assert _creds(_state_now()) == {OWN.cred}
    _see(_rec(_entry(OWN), _entry(OWN_PHONE, _chain(OWN_PHONE, OWN)), iat=NOW + 3), seq=9)   # older: changes nothing
    assert _creds(_state_now()) == {OWN.cred}
    _see(_rec(_entry(OWN), _entry(OWN_PHONE, _chain(OWN_PHONE, OWN)), iat=NOW + 9), seq=10)  # listed again, with a key-added
    st = _state_now()
    assert _creds(st) == {OWN.cred, OWN_PHONE.cred} and st.pins[0].approves == frozenset({OWN.cred})
    assert any("listed again after its removal" in line for line in ownerkeys.info()["changes"])


def test_an_older_record_changes_nothing_also_across_a_restart(host: Path) -> None:
    _see(_rec(_entry(OWN), _entry(OWN_PHONE), iat=NOW + 100))
    assert _creds(_state_now(NOW + 200)) == {OWN.cred, OWN_PHONE.cred}
    ownerkeys.reset()
    _see(_rec(_entry(OWN), iat=NOW + 50), seq=1)                             # an older one replayed after the restart
    st = _state_now(NOW + 200)
    assert _creds(st) == {OWN.cred} and _memory(host)["newest_iat"] == NOW + 100   # the memory remembers the newest iat


def test_no_newest_iat_later_than_the_hosts_own_time_is_stored(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    _see(_rec(_entry(OWN), iat=NOW + 299), seq=2)                            # within the skew of the host's clock
    _state_now(NOW + 100)
    assert _memory(host)["newest_iat"] <= NOW + 100


def test_a_record_of_another_relying_party_or_origin_counts_nothing(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == {OWN.cred}
    _see(_rec(_entry(OWN), iat=NOW + 5, origin="https://evil.example.org"), seq=2)
    st = _state_now()
    assert st.pinned and st.problem and _creds(st) == set()
    _see(_rec(_entry(OWN), iat=NOW + 9, rp="evil.example.org"), seq=3)
    assert _creds(_state_now()) == set()
    _see(_rec(_entry(OWN), iat=NOW + 12), seq=4)
    assert _creds(_state_now()) == {OWN.cred}


def test_a_memory_that_is_refused_or_does_not_decode_is_no_first_use(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    assert _state_now().pinned
    (host / MEM).write_text("{not json")
    ownerkeys.reset()
    _see(_rec(_entry(OWN)))
    st = _state_now()
    assert st.pinned and st.problem and _creds(st) == set()
    (host / MEM).unlink()
    (host / MEM).symlink_to(host / "elsewhere")
    ownerkeys.reset()
    _see(_rec(_entry(OWN)))
    st = _state_now()
    assert st.pinned and _creds(st) == set()


def test_a_second_owner_gets_an_entry_beside_the_first_and_a_ninth_finds_no_room(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    assert _state_now().pinned
    ownerkeys.bind(lambda: ANN)
    _see(_rec(_entry(ANN_PC), anchor=ANN), anchor=ANN)
    assert _creds(_state_now()) == {ANN_PC.cred}
    owners = json.loads((host / MEM).read_text())["owners"]
    assert set(owners) == {OWNER, ANN} and owners[OWNER]["first_keys"] == [OWN.cred]
    full = {f"hu:o{i}": owners[OWNER] for i in range(8)}
    (host / MEM).write_text(json.dumps({"form": 1, "owners": full}))
    ownerkeys.reset()
    _see(_rec(_entry(ANN_PC), anchor=ANN), anchor=ANN)
    st = _state_now()
    assert st.pinned and "eight owners" in st.problem and _creds(st) == set()


def test_no_record_or_one_past_its_exp_counts_nothing(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    st = _state_now(NOW + 120)
    assert st.trusted(NOW + 120) == {OWNER: ""}
    assert st.trusted(NOW + 7 * DAY + 1) == {}                               # the record's exp ends the pin
    assert ownerkeys.info(NOW + 8 * DAY)["warning"].startswith("the newest key list record has run out")
    assert ownerkeys.info(NOW + 3 * DAY)["warning"].startswith("the newest key list record is over two days old")


# --- the fixed pin -----------------------------------------------------------------------------

def _pin_line(*devs: Dev, anchor: str = OWNER, rp: str = RP, origin: str = ORIGIN) -> str:
    keys = tuple(("ES256", ownerpin.shortest(signedobj.unb64u(d.key["pub"]), "ES256") or b"") for d in devs)
    return ownerpin.encode(ownerpin.OwnerPin(anchor, rp, origin, keys))


def test_a_pin_line_round_trips_and_is_refused_when_malformed() -> None:
    line = _pin_line(OWN, OWN_PHONE)
    pin = ownerpin.parse(line)
    assert pin.anchor == OWNER and len(pin.keys) == 2 and ownerpin.encode(pin) == line and len(line) < 400
    for bad in ("", "cbpin2-AA", line[:-3], line + "x", ownerpin.PREFIX + b64u(b'{"v":1}'),
                ownerpin.PREFIX + b64u(json.dumps({"v": 1}).encode())):
        with pytest.raises(ownerpin.PinError):
            ownerpin.parse(bad)
    short = ownerpin.OwnerPin(OWNER, RP, ORIGIN, (("ES256", b"x" * 32),))
    with pytest.raises(ownerpin.PinError):
        ownerpin.parse(ownerpin.encode(short))


def test_a_fixed_pin_counts_only_its_keys_that_the_record_lists(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CB_OWNER_PIN", _pin_line(OWN, OWN_PHONE))
    st = _state_now()
    assert st.pinned and st.problem and _creds(st) == set()                  # no record read yet: nothing counts
    _see(_rec(_entry(OWN), _entry(THIRD)))                                   # the server adds a key the pin lacks
    st = _state_now()
    assert _creds(st) == {OWN.cred} and st.pins[0].approves == frozenset({OWN.cred})   # no key-added needed
    assert not (host / MEM).exists()                                # never back to the memory
    _see(_rec(_entry(OWN), iat=NOW + 5, removed={OWN_PHONE.cred: NOW + 4}), seq=2)
    assert _creds(_state_now()) == {OWN.cred}
    _see(_rec(_entry(OWN_PHONE), iat=NOW + 9, removed={OWN.cred: NOW + 8}), seq=3)
    assert _creds(_state_now()) == {OWN_PHONE.cred}                          # a removal on the server takes the key out
    _see(_rec(_entry(THIRD), iat=NOW + 12), seq=4)
    st = _state_now()
    assert st.pinned and _creds(st) == set()                                 # the server cannot widen the pin


def test_a_fixed_pin_of_another_owner_or_console_counts_nothing(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _see(_rec(_entry(OWN)))
    for line, why in ((_pin_line(OWN, anchor=ANN), "owner"), (_pin_line(OWN, origin="https://evil.example.org"), "relying party")):
        monkeypatch.setenv("CB_OWNER_PIN", line)
        st = _state_now()
        assert st.pinned and why in st.problem and _creds(st) == set()


def test_a_pin_file_is_read_strictly_and_a_bad_one_leaves_nothing_counting(host: Path, tmp_path: Path,
                                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "pins"
    folder.mkdir(mode=0o700)
    path = folder / "owner.pin"
    path.write_text(_pin_line(OWN) + "\n")
    path.chmod(0o600)
    monkeypatch.setenv("CB_OWNER_PIN_FILE", str(path))
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == {OWN.cred}
    path.chmod(0o666)
    st = _state_now()
    assert st.pinned and "writable" in st.problem and _creds(st) == set() and not (host / MEM).exists()
    path.chmod(0o600)
    link = folder / "link"
    link.symlink_to(path)
    monkeypatch.setenv("CB_OWNER_PIN_FILE", str(link))
    assert "link" in _state_now().problem
    monkeypatch.setenv("CB_OWNER_PIN_FILE", str(path))
    path.write_text("x" * 20000)
    assert "16 KiB" in _state_now().problem
    monkeypatch.setenv("CORRAL_SANDBOX", "1")                                # a sandbox refuses what it could write itself
    path.write_text(_pin_line(OWN) + "\n")
    path.chmod(0o600)
    assert "can write" in _state_now().problem


def test_the_start_refuses_both_names_and_a_line_that_does_not_parse(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("CB_OWNER_PIN", "CB_OWNER_PIN_FILE"):
        monkeypatch.delenv(name, raising=False)
    config.check()
    monkeypatch.setenv("CB_OWNER_PIN", "cbpin1-broken")
    with pytest.raises(config.EnvConflict) as e:
        config.check()
    assert "cbpin1-broken" not in str(e.value)                               # never the value
    monkeypatch.setenv("CB_OWNER_PIN", _pin_line(OWN))
    config.check()
    monkeypatch.setenv("CB_OWNER_PIN_FILE", str(tmp_path / "pin"))
    with pytest.raises(config.EnvConflict, match="both set"):
        config.check()
    monkeypatch.delenv("CB_OWNER_PIN")
    config.check()                                                            # a file that is not there is no refusal


# --- the key list record alone pins the host (RT-6.55, ADR-038) ---------------------------------

def _approval_ask() -> None:
    from choirbus import asks

    asks.add("bot1", "ask1", "dembaca")


async def test_the_key_list_record_alone_pins_the_host_and_an_unsigned_yes_approves_nothing(host: Path) -> None:
    """RT-6.55, ADR-038 points 3 and 4: no trust.json, no CB_OWNER_PIN, only the login service's key
    list record (and the memory it makes): the host is pinned, so an unsigned 👍 or reply of a trusted
    human to an approval ask approves nothing (server._unsigned_approval) and an unsigned permission
    verdict neither (NatsPort.permission_approves)."""
    from test_planb_piece4 import _world

    from choirbus import server

    _approval_ask()
    port, _inner, _fake = _world()
    assert not trust.pinned()                                                # nothing registered: names, as before
    assert server._unsigned_approval("bot1", "ask1", "reaction", {"answer": "yes"}) is False
    assert port.permission_approves("u1") is True
    _see(_rec(_entry(OWN)))
    assert trust.pinned() and trust.trusted(NOW + 120) == {OWNER: ""}
    assert (host / MEM).exists()                                    # the memory, made at first use
    assert server._unsigned_approval("bot1", "ask1", "reaction", {"answer": "yes"}) is True
    assert server._unsigned_approval("bot1", "ask1", "post", {}) is True
    assert server._unsigned_approval("bot1", "ask1", "reaction", {"answer": "yes", "signed": True}) is False
    assert port.permission_approves("u1") is False


async def test_a_key_list_record_with_no_key_pins_the_host_closed(host: Path) -> None:
    """RT-6.55: a record whose key list is empty is a record: the host is pinned, nobody is trusted,
    and an unsigned answer approves nothing."""
    from test_planb_piece4 import _world

    from choirbus import server

    _approval_ask()
    port, _inner, _fake = _world()
    _see(_rec())
    st = trust.load()
    assert st.pinned and st.problem and st.trusted() == {}
    assert server._unsigned_approval("bot1", "ask1", "reaction", {"answer": "yes"}) is True
    assert port.permission_approves("u1") is False
    assert await port.trusted_humans() == {}


def test_a_trust_json_is_no_longer_read_keeps_the_host_closed_and_earns_a_start_note(host: Path, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-038 point 4: a trust.json an older host's command wrote pins nothing; the start says so."""
    from choirbus import joinfile

    folder = tmp_path / "settings"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(joinfile, "directory", lambda: folder)
    assert trust.note() == ""
    (folder / "trust.json").write_text("{}")
    (folder / "trust.pinned").write_text("pinned\n")
    # closed, never open, until the key list record or CB_OWNER_PIN pins the host (ADR-038 point 4, RT-6.55)
    st = trust.load()
    assert st.pinned and st.trusted() == {} and st.problem == trust.OLD_FILE_CLOSED
    assert "nobody is trusted" in trust.note() and "CB_OWNER_PIN" in trust.note()
    _see(_rec(_entry(OWN)))                                                  # the record arrives
    assert trust.load().pinned and not trust.load().problem
    assert trust.note() == trust.OLD_FILE_NOTE and "CB_OWNER_PIN" in trust.note()
    monkeypatch.setattr(joinfile, "directory", lambda: (_ for _ in ()).throw(joinfile.NoHome("no home")))
    assert trust.note() == ""                                                # no home: nothing to say


def test_the_environments_pin_wins_over_the_memory(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _see(_rec(_entry(OWN), _entry(OWN_PHONE)))
    assert _creds(_state_now()) == {OWN.cred, OWN_PHONE.cred}
    monkeypatch.setenv("CB_OWNER_PIN", _pin_line(OWN_PHONE))
    assert _creds(_state_now()) == {OWN_PHONE.cred}


# --- the carrier and the surfaces ---------------------------------------------------------------

def test_the_key_list_record_is_taken_off_its_own_consumer_and_never_served_or_joined(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    from types import SimpleNamespace

    bus = SimpleNamespace(name="agent-a", _s=SimpleNamespace(presence="presence"))
    reply = "$JS.ACK.KEYS.agent-a_keys.1.7.7." + str(NOW * 10**9) + ".0"
    monkeypatch.setattr(ownerkeys.time, "time", lambda: float(NOW + 60))
    anchor = "ann.lee"
    raw = _rec(_entry(OWN), anchor=anchor)

    def deliver(subject: str, data: bytes = raw, rep: str | None = reply) -> None:
        asyncio.run(natsbus.NatsBus._on_keys_msg(  # type: ignore[arg-type]
            bus, SimpleNamespace(reply=rep, data=data, subject=subject)))

    ok = "presence_keys.ann~lee.v1"
    deliver(ok, rep=None)                                                   # not this consumer's delivery
    deliver("presence.keys.ann~lee.v1")                               # the old subject: not a key list's
    deliver("presence_keys.-.v1")
    deliver(ok, data=b"{}")                                                 # does not decode
    assert ownerkeys.record_of(anchor) is None
    deliver(ok)
    got = ownerkeys.record_of(anchor)
    assert got is not None and got.seq == 7 and got.keys[0].cred == OWN.cred
    from choirbus import joinfile, served

    pin = _pin_line(OWN)
    for name in ("CB_OWNER_PIN", "CB_OWNER_PIN_FILE"):
        assert name not in served.SERVED and name not in served.FINGERPRINTED
        body = json.dumps({"form": 1, "pin_status": sorted(served.PIN_REASONS)[0],
                           "settings": {name: pin, "CB_NATS_URL": "nats://n.example.org"}}).encode()
        assert name not in served.parse_answer(body).settings          # a served answer naming it: dropped (RT-6.48)
        with pytest.raises(joinfile.Refused):                          # a join file is a URL; a setting line is none
            joinfile.parse_url(f"{name}={pin}")


def test_bus_info_names_the_source_and_the_keys_that_count_without_a_byte_of_them(host: Path) -> None:
    _see(_rec(_entry(OWN), _entry(OWN_PHONE)))
    _state_now()
    keys = trust.info(NOW + 120)["keys"]
    assert keys["source"] == "memory" and sorted(keys["keys"]) == ["owner-phone", "owner-yubikey"]
    shown = json.dumps(trust.info(NOW + 120))
    assert OWN.key["pub"] not in shown and OWN.cred not in shown


def test_an_agent_with_no_right_over_the_record_cannot_make_a_key_count_for_approvals(host: Path,
                                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """The rights of RT-6.55: an agent holds none on the record's subject (the auth callout grants it
    to nobody, services/auth), so what it can reach is this host: the memory file, the pin's variable
    and the settings directory. None of them adds a key the record lacks."""
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == {OWN.cred}
    doc = json.loads((host / MEM).read_text())
    doc["owners"][OWNER]["keys"].append({"credential_id": BOB_PC.cred, "alg": "ES256",
                                         "public_key": BOB_PC.key["pub"], "label": "x", "seen": NOW, "approvals_since": NOW})
    doc["owners"][OWNER]["first_keys"].append(BOB_PC.cred)
    (host / MEM).write_text(json.dumps(doc))
    monkeypatch.setenv("CB_OWNER_PIN", _pin_line(OWN, BOB_PC))               # the agent pins its own key too
    st = _state_now()
    assert _creds(st) == {OWN.cred}                                           # the record lists only the owner's
    assert os.environ["CB_OWNER_PIN"]


# --- the corrections of the review of #1103 ------------------------------------------------------

def test_a_removal_note_is_never_pushed_out_while_a_key_added_can_still_live(host: Path) -> None:
    """1024 invented removals do not push the note of a real one out: a note younger than seven days and a
    skew stays, and a list of young notes with no room refuses approvals for new keys instead."""
    old = _chain(OWN_PHONE, OWN)
    _see(_rec(_entry(OWN), _entry(OWN_PHONE, old)))
    assert _creds(_state_now()) == {OWN.cred, OWN_PHONE.cred}
    _see(_rec(_entry(OWN), iat=NOW + 5, removed={OWN_PHONE.cred: NOW + 4}), seq=2)
    assert _creds(_state_now()) == {OWN.cred}
    fake = {signedobj.b64u(f"fake-{i}".encode()): NOW + 6 + i for i in range(1024)}   # newer notes, ids nobody held
    _see(_rec(_entry(OWN), iat=NOW + 20, removed=fake), seq=3)
    _state_now()
    mem = _memory(host)
    assert OWN_PHONE.cred in {r["credential_id"] for r in mem["removed"]} and OWN_PHONE.cred in mem["retired"]
    assert all(r["at"] <= NOW + 20 for r in mem["removed"]) and len(mem["removed"]) >= 1024
    _see(_rec(_entry(OWN), _entry(OWN_PHONE, old), iat=NOW + 30), seq=4)
    st = _state_now()
    assert _creds(st) == {OWN.cred, OWN_PHONE.cred} and st.pins[0].approves == frozenset({OWN.cred})
    _see(_rec(_entry(OWN), _entry(THIRD, _chain(THIRD, OWN)), iat=NOW + 40), seq=5)   # a new key, a good chain: no room
    st = _state_now()
    assert THIRD.cred in _creds(st) and THIRD.cred not in (st.pins[0].approves or ())
    assert any("full" in line for line in ownerkeys.info()["changes"])


def test_a_memory_that_would_break_its_own_schema_is_never_written(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    _state_now()
    before = (host / MEM).read_text()
    doc = json.loads(before)
    doc["owners"][OWNER]["retired"] = [signedobj.b64u(str(i).encode()) for i in range(ownerkeys.RETIRED_MAX + 1)]
    with pytest.raises(Refused):
        ownerkeys.save_memory(doc["owners"])
    assert (host / MEM).read_text() == before


def test_the_lock_of_the_memory_is_tried_for_a_short_time_and_a_failure_counts_nothing(
        host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl

    monkeypatch.setattr(ownerkeys, "LOCK_SEC", 0.2)
    host.mkdir(mode=0o700, parents=True)
    held = os.open(host / (MEM + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    try:
        _see(_rec(_entry(OWN)))
        st = _state_now()
        assert st.pinned and "held by another process" in st.problem and _creds(st) == set()
    finally:
        os.close(held)
    ownerkeys.reset()
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == {OWN.cred}                                # the lock is free again
    (host / (MEM + ".lock")).unlink()
    (host / (MEM + ".lock")).symlink_to(host / "elsewhere")                # a link, never the code without a lock
    ownerkeys.reset()
    _see(_rec(_entry(OWN), iat=NOW + 9), seq=2)
    st = _state_now()
    assert st.pinned and "cannot be opened" in st.problem and _creds(st) == set()


def test_an_origin_of_256_characters_is_read(host: Path) -> None:
    origin = "https://" + "a" * 236 + ".example.org"
    assert len(origin) <= 256
    _see(_rec(_entry(OWN), origin=origin))
    assert ownerkeys.record_of(OWNER).origin == origin                       # type: ignore[union-attr]
    assert _creds(_state_now()) == {OWN.cred}


def test_a_key_added_older_than_the_removal_does_not_bring_the_key_back_for_approvals(host: Path) -> None:
    old = _chain(OWN_PHONE, OWN)
    _see(_rec(_entry(OWN)))
    _state_now()
    _see(_rec(_entry(OWN), iat=NOW + 5, removed={OWN_PHONE.cred: NOW + 4}), seq=2)
    _state_now()
    _see(_rec(_entry(OWN), _entry(OWN_PHONE, old), iat=NOW + 9), seq=3)
    assert _state_now().pins[0].approves == frozenset({OWN.cred})


def test_a_memory_with_an_owner_not_known_now_counts_nothing_and_is_not_names(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    assert _state_now().trusted(NOW + 120) == {OWNER: ""}
    ownerkeys.bind(lambda: "")                                               # the attestation is missing or ran out
    st = _state_now()
    assert st.pinned and "owner is not known" in st.problem and st.trusted(NOW + 120) == {}


def test_a_second_record_of_the_same_second_with_a_higher_sequence_is_taken(host: Path) -> None:
    _see(_rec(_entry(OWN), iat=NOW + 5), seq=2)
    assert _creds(_state_now()) == {OWN.cred}
    _see(_rec(_entry(OWN), _entry(OWN_PHONE), iat=NOW + 5), seq=3)
    assert _creds(_state_now()) == {OWN.cred, OWN_PHONE.cred}
    _see(_rec(_entry(OWN), iat=NOW + 5), seq=2)                              # the lower one again changes nothing
    assert _creds(_state_now()) == {OWN.cred, OWN_PHONE.cred}
    ownerkeys.reset()                                                        # a restart replays the stream in order
    _see(_rec(_entry(OWN), iat=NOW + 5), seq=2)
    _state_now()
    _see(_rec(_entry(OWN), _entry(OWN_PHONE), iat=NOW + 5), seq=3)
    assert _creds(_state_now()) == {OWN.cred, OWN_PHONE.cred} and _memory(host)["newest_seq"] == 3


def test_a_changed_origin_says_how_to_start_the_memory_anew(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    _state_now()
    _see(_rec(_entry(OWN), iat=NOW + 5, origin="https://other.example.org"), seq=2)
    assert "delete the file owner_keys" in _state_now().problem


def test_what_the_servers_side_can_do_reaches_a_host_only_through_the_record(host: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """The login service, the console and a NATS operator can each put a record on the subject (or an agent
    its own key into a host's files); none of them makes a key count for approvals: a key they add counts for
    following only, a chain of a stranger's key proves nothing, and a fixed pin names its keys itself."""
    _see(_rec(_entry(OWN)))
    _state_now()
    _see(_rec(_entry(OWN), _entry(BOB_PC, _chain(BOB_PC, ANN_PC)), iat=NOW + 5), seq=2)
    st = _state_now()
    assert BOB_PC.cred in _creds(st) and st.pins[0].approves == frozenset({OWN.cred})
    monkeypatch.setenv("CB_OWNER_PIN", _pin_line(OWN))
    st = _state_now()
    assert _creds(st) == {OWN.cred}


def test_a_memory_is_written_under_a_file_lock(host: Path) -> None:
    _see(_rec(_entry(OWN)))
    _state_now()
    assert (host / (MEM + ".lock")).exists()


def test_a_held_lock_is_not_cached_and_a_full_memory_warns_for_as_long_as_it_lasts(
        host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl

    monkeypatch.setattr(ownerkeys, "LOCK_SEC", 0.1)
    host.mkdir(mode=0o700, parents=True)
    held = os.open(host / (MEM + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    _see(_rec(_entry(OWN)))
    assert _creds(_state_now()) == set()
    os.close(held)                                                           # released: no new record, no reset
    assert _creds(_state_now()) == {OWN.cred}
    doc = json.loads((host / MEM).read_text())
    doc["owners"][OWNER]["retired"] = [signedobj.b64u(str(i).encode()) for i in range(ownerkeys.RETIRED_MAX)]
    (host / MEM).write_text(json.dumps(doc))
    ownerkeys.reset()
    _see(_rec(_entry(OWN)))
    _state_now()
    assert f"{MEM} is deleted" in ownerkeys.info()["warning"]


# --- two installations on one store (#1330) ----------------------------------------------------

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
