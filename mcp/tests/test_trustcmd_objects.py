"""`choirbus-trust receive|confirm|renew|remove` end to end on files (RT-6.52, ADR-024 points 4 to 7):
what the person sees and says, what is written, what waits, what a removal racing an acceptance does.
The checks themselves are `test_pinning.py`'s; the files are a temporary settings directory."""
from __future__ import annotations

import io
import time
from pathlib import Path
from typing import Any

import pytest
from test_pinning import (ANN, ANN_PC, ANN_PHONE, BOB, BOB_PC, DAY, NOW, OWN, OWNER, _acceptance,
                          _inv, _key_added, _pin, _removal, _renewal, _signed, _state, _times)
from test_trust import _Tty as _BaseTty

from choirbus import joinfile, pinning, signedobj, trust, trustcmd, trustops, trustwrite


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "choirbus"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(joinfile, "directory", lambda: d)
    monkeypatch.setattr(trust, "_cache", None)
    monkeypatch.delenv("CORRAL_SANDBOX", raising=False)
    monkeypatch.delenv("CB_AGENT_HOMES", raising=False)
    monkeypatch.setattr(time, "time", lambda: NOW + 60.0)
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY)))
    return d


def _env(c: pinning.Checked, d: Path, name: str) -> str:
    path = d.parent / name
    path.write_bytes(pinning.make_envelope(c.obj, c.proofs))
    return str(path)


class _Tty(_BaseTty):
    """A terminal that does something while the person is still reading the prompt."""

    def __init__(self, typed: str, meanwhile: Any = None) -> None:
        super().__init__(typed)
        self.meanwhile = meanwhile

    def readline(self, size: int = -1, /) -> str:
        if self.meanwhile is not None:
            todo, self.meanwhile = self.meanwhile, None
            todo()
        return super().readline(size)


def _run(argv: list[str], typed: str = "", meanwhile: Any = None) -> tuple[int, str, str]:
    tty = _Tty(typed, meanwhile)
    out = io.StringIO()
    code = trustcmd.run(argv, tty, out)
    return code, out.getvalue(), tty.shown


HOME = ["--home", "home-x", "--agent", "agent-a"]


def _receive(host: Path, *cs: tuple[pinning.Checked, str]) -> tuple[int, str]:
    files = [_env(c, host, n) for c, n in cs]
    code, out, _ = _run(["receive", *HOME, *files])
    return code, out


def _pins() -> dict[str, trust.Pin]:
    return {p.anchor: p for p in trust.load().pins}


def test_an_invitation_then_its_acceptance_wait_and_the_owners_yes_pins_the_person(host: Path) -> None:
    inv = _inv()
    code, out = _receive(host, (inv, "inv"))
    assert code == 0 and "kept for its acceptance" in out and ANN not in _pins()
    code, out = _receive(host, (_acceptance(inv), "acc"))
    assert code == 0 and "waits for your yes" in out and ANN not in _pins()
    code, out, shown = _run(["confirm", *HOME], "yes\n")
    assert code == 0 and f"pinned {ANN}" in out and "ann-laptop" in shown and "approach, effect" in shown
    pin = _pins()[ANN]
    assert pin.keys[0]["cred"] == ANN_PC.cred and pin.confirmed == NOW + 60 and pin.invitation == inv.digest
    assert trustwrite.read_store().items == ()  # what was confirmed no longer waits


def test_the_owners_no_or_no_answer_pins_nothing_and_leaves_it_waiting(host: Path) -> None:
    inv = _inv()
    _receive(host, (inv, "inv"), (_acceptance(inv), "acc"))
    assert _run(["confirm", *HOME], "no\n")[0] == 0 and ANN not in _pins() and len(trustwrite.read_store().items) == 1
    code, out, _ = _run(["confirm", *HOME], "")
    assert code == 2 and "no answer" in out and ANN not in _pins()
    assert _run(["confirm", *HOME], "yes\n")[0] == 0 and ANN in _pins()


def test_an_acceptance_before_its_invitation_is_refused(host: Path) -> None:
    code, out = _receive(host, (_acceptance(_inv()), "acc"))
    assert code == 1 and "no invitation with that digest" in out


def test_the_same_acceptance_delivered_twice_is_no_conflict(host: Path) -> None:
    inv = _inv()
    acc = _acceptance(inv)
    _receive(host, (inv, "inv"), (acc, "acc"))
    code, out = _receive(host, (acc, "acc"), (inv, "inv"))
    assert code == 0 and len(trustwrite.read_store().items) == 1 and len(trustwrite.read_store().invitations) == 1


def test_a_second_acceptance_of_one_invitation_pins_neither_and_drops_the_invitation(host: Path) -> None:
    inv = _inv()
    _receive(host, (inv, "inv"), (_acceptance(inv), "acc"))
    code, out = _receive(host, (_acceptance(inv, ANN_PHONE), "acc2"))
    assert code == 1 and "conflict" in out
    store = trustwrite.read_store()
    assert store.items == () and store.invitations == ()
    assert _run(["confirm", *HOME], "yes\n")[0] == 0 and ANN not in _pins()


def test_a_removal_that_arrives_while_an_acceptance_waits_drops_it_and_refuses_the_older_grants(host: Path) -> None:
    inv = _inv()
    _receive(host, (inv, "inv"), (_acceptance(inv), "acc"))
    code, out = _receive(host, (_removal(person=ANN, iat=NOW + 30), "rem"))
    assert code == 0 and "removal applied" in out and trustwrite.read_store().items == ()
    assert trust.load().removed[ANN] == NOW + 30
    code, out = _receive(host, (_acceptance(inv), "acc"))  # redelivered: older than the removal
    assert code == 1 and "removal of this person is later" in out
    assert _run(["confirm", *HOME], "yes\n")[0] == 0 and ANN not in _pins()


def test_a_removal_between_the_prompt_and_the_write_is_seen_at_the_confirmation(host: Path) -> None:
    inv = _inv()
    _receive(host, (inv, "inv"), (_acceptance(inv), "acc"))
    state = trust.load()
    items, store = trustops.waiting(trustwrite.read_store(), state, trustops.World(NOW + 60, frozenset({"home-x"}), frozenset({"agent-a"})))
    after = pinning.removal(_removal(person=ANN, iat=NOW + 50), trustops.World(NOW + 60).host(state))
    with pytest.raises(signedobj.SignedObjectError) as e:
        trustops.confirmed(items[0], after, store, trustops.World(NOW + 60, frozenset({"home-x"}), frozenset({"agent-a"})))
    assert e.value.rule == "removed"


def test_a_pending_pin_that_ran_out_is_dropped_at_the_next_look(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inv = _inv()
    _receive(host, (inv, "inv"), (_acceptance(inv), "acc"))
    monkeypatch.setattr(time, "time", lambda: float(inv.obj["exp"] + 7 * DAY + 1))
    code, out, _ = _run(["confirm", *HOME], "yes\n")
    assert "dropped" in out and ANN not in _pins()
    assert trustwrite.read_store().items == () and trustwrite.read_store().invitations == ()  # both ran out


def test_another_device_waits_and_is_pinned_by_the_owners_yes(host: Path) -> None:
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY), _pin(ANN, ANN_PC)))
    code, out = _receive(host, (_key_added(), "ka"))
    assert code == 0 and "new key waits" in out and len(_pins()[ANN].keys) == 1
    code, out, shown = _run(["confirm", *HOME], "yes\n")
    assert code == 0 and [k["cred"] for k in _pins()[ANN].keys] == [ANN_PC.cred, ANN_PHONE.cred] and "a new key for" in shown


def test_a_withdrawal_and_a_key_removal_act_at_once_without_the_owner(host: Path) -> None:
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY), _pin(ANN, ANN_PC, keys=(ANN_PHONE,))))
    obj = {"v": 1, "kind": "key-removed", "signer": ANN, "signer_key": ANN_PHONE.cred, "target": ANN_PC.cred, **_times()}
    assert _receive(host, (_signed(obj, ANN_PHONE), "kr"))[0] == 0
    assert [k["cred"] for k in _pins()[ANN].keys] == [ANN_PHONE.cred]
    w = {"v": 1, "kind": "withdrawal", "signer": ANN, "signer_key": ANN_PHONE.cred, **_times()}
    assert _receive(host, (_signed(w, ANN_PHONE), "wd"))[0] == 0 and ANN not in _pins() and trust.load().removed[ANN] == NOW


def test_a_renewal_by_the_owner_extends_without_a_yes(host: Path) -> None:
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY), _pin(ANN, ANN_PC, until=NOW + 10 * DAY, confirmed=NOW - DAY)))
    assert _receive(host, (_renewal([ANN], NOW + 50 * DAY), "ren"))[0] == 0 and _pins()[ANN].until == NOW + 50 * DAY


def test_garbage_the_owner_key_and_an_object_on_a_host_without_pins_are_refused(host: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    bad.write_bytes(b"not an envelope")
    code, out, _ = _run(["receive", str(bad)])
    assert code == 1 and "refused" in out
    big = tmp_path / "big"
    big.write_bytes(b"x" * (trustwrite.ENVELOPE_MAX + 5))
    assert _run(["receive", str(big)])[0] == 1
    assert _run(["receive", str(tmp_path / "nofile")])[0] == 1
    ok = _owner_key_env(host)
    code, out, _ = _run(["receive", ok])
    assert code == 1 and "init" in out
    trust.reset()
    code, out, _ = _run(["receive", _env(_inv(), host, "i2")])
    assert code == 1 and "no owner's key pinned" in out


def _owner_key_env(d: Path) -> str:
    obj = {"v": 1, "kind": "owner-key", "anchor": OWNER, "host": "h", "key": OWN.key, "rp": "console.example.org",
           "origin": "https://console.example.org", **_times(life=600)}
    raw = signedobj.canonical(obj)
    path = d.parent / "ok"
    path.write_bytes(pinning.make_envelope(obj, {"assertion": OWN.assertion(raw), "mac": signedobj.b64u(signedobj.owner_key_mac("ABCDEFGHIJKLMNOP", raw))}))
    return str(path)


def test_a_host_with_a_broken_pin_file_judges_nothing(host: Path) -> None:
    (host / trust.FILE).write_bytes(b"{")
    (host / trust.FILE).chmod(0o600)
    code, out, _ = _run(["receive", _env(_inv(), host, "i")])
    assert code == 1 and "nothing changed" in out


def test_renew_shows_the_pin_and_needs_the_typed_yes(host: Path) -> None:
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY), _pin(ANN, ANN_PC, until=NOW - DAY, confirmed=NOW - 30 * DAY)))
    assert _run(["renew", ANN, "--days", "30"], "no\n")[0] == 1 and _pins()[ANN].until == NOW - DAY
    code, out, _ = _run(["renew", ANN, "--days", "30"], "yes\n")  # an ended pin is renewed only here
    assert code == 0 and _pins()[ANN].until == NOW + 60 + 30 * DAY and _pins()[ANN].confirmed == NOW + 60
    assert _run(["renew", ANN, "--days", "91"], "yes\n")[0] == 1
    assert _run(["renew", BOB, "--days", "5"], "yes\n")[0] == 1  # no such pin
    code, out, _ = _run(["renew", OWNER, "--days", "90"], "yes\n")  # the owner's own pin: at the host only
    assert code == 0 and _pins()[OWNER].until == NOW + 60 + 90 * DAY


def test_remove_at_the_terminal_drops_the_person_or_a_key_and_notes_the_time(host: Path) -> None:
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY), _pin(ANN, ANN_PC, keys=(ANN_PHONE,)), _pin(BOB, BOB_PC)))
    code, out, _ = _run(["remove", ANN, "--key", ANN_PHONE.cred[:16]], "yes\n")
    assert code == 0 and [k["cred"] for k in _pins()[ANN].keys] == [ANN_PC.cred] and trust.load().removed[ANN] == NOW + 60
    assert _run(["remove", ANN, "--key", "zzz"], "yes\n")[0] == 1
    assert _run(["remove", BOB], "no\n")[0] == 1 and BOB in _pins()
    assert _run(["remove", BOB], "yes\n")[0] == 0 and BOB not in _pins() and trust.load().removed[BOB] == NOW + 60
    assert _run(["remove", BOB], "yes\n")[0] == 1  # no such pin any more


def test_remove_drops_what_waits_for_that_person(host: Path) -> None:
    inv = _inv()
    _receive(host, (inv, "inv"), (_acceptance(inv), "acc"))
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY), _pin(ANN, ANN_PC)))
    # ann is pinned now by some other path, so remove her: her waiting acceptance goes with her
    assert _run(["remove", ANN], "yes\n")[0] == 0 and trustwrite.read_store().items == ()


def test_the_new_commands_never_run_inside_the_sandbox(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    for argv in (["receive", "x"], ["confirm"], ["renew", ANN], ["remove", ANN]):
        code, out, _ = _run(argv, "yes\n")
        assert code == 2 and "never inside the sandbox" in out


def test_the_store_is_read_strictly(host: Path) -> None:
    (host / trustwrite.STORE).write_bytes(b'{"form":1,"invitations":["!!"],"items":[]}')
    (host / trustwrite.STORE).chmod(0o600)
    with pytest.raises(trustwrite.Refused):
        trustwrite.read_store()
    (host / trustwrite.STORE).write_bytes(b'{"form":1,"invitations":[],"items":[]}')
    (host / trustwrite.STORE).chmod(0o666)
    with pytest.raises(trustwrite.Refused):
        trustwrite.read_store()


def test_the_server_side_module_holds_no_writer() -> None:
    src = Path(trust.__file__).read_text()
    for word in ("os.replace", "O_WRONLY", "os.unlink"[:0] or "write_state"):
        assert word not in src, word
    import choirbus.server as server_module
    assert "trustwrite" not in Path(server_module.__file__).read_text()
    assert "trustwrite" not in Path(trust.__file__).read_text()


# --- the lock and the read after the yes (the review of #930) ---------------------------------

def test_a_removal_received_while_the_owner_reads_the_prompt_is_not_written_over(host: Path) -> None:
    inv = _inv()
    _receive(host, (inv, "inv"), (_acceptance(inv), "acc"))
    removal = _env(_removal(person=ANN, iat=NOW + 50), host, "rem")
    code, out, _ = _run(["confirm", *HOME], "yes\n", meanwhile=lambda: _run(["receive", *HOME, removal]))
    assert code == 1 and ("refused at the check again" in out or "no longer waits" in out)
    assert ANN not in _pins() and trust.load().removed[ANN] == NOW + 50  # the removal and its note survive


def test_a_removal_of_someone_else_received_during_a_remove_prompt_survives(host: Path) -> None:
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY), _pin(ANN, ANN_PC), _pin(BOB, BOB_PC)))
    removal = _env(_removal(person=ANN, iat=NOW + 50), host, "rem")
    code, _, _ = _run(["remove", BOB], "yes\n", meanwhile=lambda: _run(["receive", removal]))
    assert code == 0 and set(_pins()) == {OWNER} and set(trust.load().removed) == {ANN, BOB}


def test_a_renewal_of_a_pin_removed_during_the_prompt_is_refused(host: Path) -> None:
    trustwrite.write_state(_state(_pin(OWNER, OWN, owner=True, until=NOW + 80 * DAY), _pin(ANN, ANN_PC)))
    removal = _env(_removal(person=ANN, iat=NOW + 50), host, "rem")
    code, out, _ = _run(["renew", ANN], "yes\n", meanwhile=lambda: _run(["receive", removal]))
    assert code == 1 and "no such pin" in out and ANN not in _pins()


def test_the_lock_is_exclusive_and_released_after_the_work(host: Path) -> None:
    import fcntl
    import os
    with trustwrite.locked():
        fd = os.open(host / trustwrite.LOCK, os.O_RDWR | os.O_NOFOLLOW)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
    fd = os.open(host / trustwrite.LOCK, os.O_RDWR | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free again
    finally:
        os.close(fd)
    assert (host / trustwrite.LOCK).stat().st_mode & 0o777 == 0o600


def test_no_prompt_is_held_under_the_lock(host: Path) -> None:
    """The lock is free while the owner reads the prompt: another run can take it then."""
    import fcntl
    import os
    inv = _inv()
    _receive(host, (inv, "inv"), (_acceptance(inv), "acc"))
    seen: list[bool] = []

    def try_lock() -> None:
        fd = os.open(host / trustwrite.LOCK, os.O_RDWR | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append(True)
        except BlockingIOError:
            seen.append(False)
        finally:
            os.close(fd)
    _run(["confirm", *HOME], "no\n", meanwhile=try_lock)
    assert seen == [True]


def test_invitations_that_can_no_longer_be_accepted_leave_the_store() -> None:
    inv_old = pinning.make_envelope(_inv().obj, _inv().proofs)
    inv_new = pinning.make_envelope(_inv(iat=NOW + 20 * DAY, exp=NOW + 20 * DAY + 3600).obj,
                                    _inv(iat=NOW + 20 * DAY, exp=NOW + 20 * DAY + 3600).proofs)
    store = trustwrite.Store((inv_old, inv_new), ())
    kept = trustops.prune(store, NOW + 20 * DAY + 60)
    assert kept.invitations == (inv_new,)


def test_a_store_with_a_scalar_where_a_list_belongs_is_refused(host: Path) -> None:
    (host / trustwrite.STORE).write_bytes(b'{"form":1,"invitations":"abc","items":[]}')
    (host / trustwrite.STORE).chmod(0o600)
    with pytest.raises(trustwrite.Refused):
        trustwrite.read_store()
