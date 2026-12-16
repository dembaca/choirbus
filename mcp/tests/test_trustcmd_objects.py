"""`choirbus-trust receive|confirm|renew|remove` end to end on files (RT-6.52, ADR-024 points 5 to 7):
what the person sees and says, what is written, what waits, what a removal at the terminal racing a
new key does, and the files of 0.122.0 that held invited persons. The checks themselves are
`test_pinning.py`'s; the files are a temporary settings directory."""
from __future__ import annotations

import io
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_pinning import (DAY, NOW, OWN, OWN_PHONE, OWNER, VECTORS, Dev, _key_added, _pin, _removed_obj, _signed,
                          _state, _times)
from test_trust import _file as _trust_file
from test_trust import _invited
from test_trust import _pin as _file_pin
from test_trust import _Tty as _BaseTty

from choirbus import joinfile, pinning, signedobj, trust, trustcmd, trustops, trustwrite


pytestmark = pytest.mark.usefixtures("file_pins_only")  # the file's own reading, no key list record (RT-6.55)

@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "choirbus"
    d.mkdir(mode=0o700)
    monkeypatch.setattr(joinfile, "directory", lambda: d)
    monkeypatch.setattr(trust, "_cache", None)
    monkeypatch.delenv("CORRAL_SANDBOX", raising=False)
    monkeypatch.delenv("CB_AGENT_HOMES", raising=False)
    monkeypatch.setattr(time, "time", lambda: NOW + 60.0)
    trustwrite.write_state(_state(_pin(OWNER, OWN, until=NOW + 80 * DAY)))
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


def _receive(host: Path, *cs: tuple[pinning.Checked, str]) -> tuple[int, str]:
    files = [_env(c, host, n) for c, n in cs]
    code, out, _ = _run(["receive", *files])
    return code, out


def _pins() -> dict[str, trust.Pin]:
    return {p.anchor: p for p in trust.load().pins}


def _two_keys() -> None:
    """The owner with a second device, so that one key can go without the pin."""
    trustwrite.write_state(_state(_pin(OWNER, OWN, until=NOW + 80 * DAY, keys=(OWN_PHONE,))))


def _put_trust(d: Path, body: bytes) -> None:
    """A `trust.json` as 0.122.0 may have written it."""
    (d / trust.FILE).write_bytes(body)
    (d / trust.FILE).chmod(0o600)
    trust._cache = None


def _creds() -> list[str]:
    return [k["cred"] for k in _pins()[OWNER].keys]


def test_another_device_waits_and_is_pinned_by_the_owners_yes(host: Path) -> None:
    code, out = _receive(host, (_key_added(), "ka"))
    assert code == 0 and "new key waits" in out and _creds() == [OWN.cred]
    code, out, shown = _run(["confirm"], "yes\n")
    assert code == 0 and f"pinned the key owner-phone for {OWNER}" in out and _creds() == [OWN.cred, OWN_PHONE.cred]
    assert "a new key for" in shown and _pins()[OWNER].confirmed == NOW - DAY  # a new key does not renew the 90 days
    assert trustwrite.read_store().items == ()  # what was confirmed no longer waits


def test_the_owners_no_or_no_answer_pins_nothing_and_leaves_it_waiting(host: Path) -> None:
    _receive(host, (_key_added(), "ka"))
    assert _run(["confirm"], "no\n")[0] == 0 and _creds() == [OWN.cred] and len(trustwrite.read_store().items) == 1
    code, out, _ = _run(["confirm"], "")
    assert code == 2 and "no answer" in out and _creds() == [OWN.cred]
    assert _run(["confirm"], "yes\n")[0] == 0 and OWN_PHONE.cred in _creds()


def test_the_same_key_delivered_twice_waits_once(host: Path) -> None:
    ka = _key_added()
    _receive(host, (ka, "ka"))
    assert _receive(host, (ka, "ka"))[0] == 0 and len(trustwrite.read_store().items) == 1


def test_a_removal_at_the_terminal_while_a_key_waits_drops_it_and_refuses_the_older_one(host: Path) -> None:
    _two_keys()
    _receive(host, (_key_added(Dev.make("tablet")), "ka"))
    assert _run(["remove", OWNER, "--key", OWN_PHONE.cred[:16]], "yes\n")[0] == 0
    assert trust.load().removed[OWNER] == NOW + 60 and _creds() == [OWN.cred]
    code, out, _ = _run(["confirm"], "yes\n")
    assert code == 0 and "dropped:" in out and _creds() == [OWN.cred] and trustwrite.read_store().items == ()
    code, out = _receive(host, (_key_added(Dev.make("tablet")), "ka2"))  # redelivered: older than the removal
    assert code == 1 and "removal at the terminal is later" in out


def test_a_removal_between_the_prompt_and_the_write_is_seen_at_the_confirmation(host: Path) -> None:
    _receive(host, (_key_added(), "ka"))
    state = trust.load()
    items, store = trustops.waiting(trustwrite.read_store(), state, NOW + 60)
    after = replace(state, removed=pinning.noted(state.removed, OWNER, NOW + 50, NOW + 60))
    with pytest.raises(signedobj.SignedObjectError) as e:
        trustops.confirmed(items[0], after, store, NOW + 60)
    assert e.value.rule == "removed"


def test_a_waiting_key_that_ran_out_is_dropped_at_the_next_look(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ka = _key_added()
    _receive(host, (ka, "ka"))
    monkeypatch.setattr(time, "time", lambda: float(ka.obj["exp"] + 7 * DAY + 1))
    code, out, _ = _run(["confirm"], "yes\n")
    assert "dropped" in out and _creds() == [OWN.cred] and trustwrite.read_store().items == ()


def test_a_key_removal_acts_at_once_without_the_owner(host: Path) -> None:
    _two_keys()
    assert _receive(host, (_signed(_removed_obj(OWN, OWN_PHONE), OWN_PHONE), "kr"))[0] == 0
    assert _creds() == [OWN_PHONE.cred]
    code, out = _receive(host, (_signed(_removed_obj(OWN_PHONE, OWN_PHONE), OWN_PHONE), "kr2"))  # never itself
    assert code == 1 and "another key removes it" in out and _creds() == [OWN_PHONE.cred]


def test_the_owners_first_key_and_an_object_of_a_removed_kind_are_refused_at_receive(host: Path, tmp_path: Path) -> None:
    ok = _owner_key_env(host)
    code, out, _ = _run(["receive", ok])
    assert code == 1 and "init" in out
    for c in (c for c in VECTORS["bad_objects"] if c["why"].endswith("no kind since 0.123.0")):
        path = tmp_path / "old"
        path.write_bytes(_old_envelope(c["raw"]))
        code, out, _ = _run(["receive", str(path)])
        assert code == 1 and "refused" in out and "kind" in out, c["why"]
    assert _pins().keys() == {OWNER} and _creds() == [OWN.cred]


def _old_envelope(raw: str) -> bytes:
    return signedobj.canonical({"v": 1, "kind": "envelope", "object": signedobj.b64u(raw.encode()),
                                "proofs": {"assertion": OWN.assertion(raw.encode())}})


def test_garbage_and_an_object_on_a_host_without_pins_are_refused(host: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    bad.write_bytes(b"not an envelope")
    code, out, _ = _run(["receive", str(bad)])
    assert code == 1 and "refused" in out
    big = tmp_path / "big"
    big.write_bytes(b"x" * (trustwrite.ENVELOPE_MAX + 5))
    assert _run(["receive", str(big)])[0] == 1
    assert _run(["receive", str(tmp_path / "nofile")])[0] == 1
    trust.reset()
    code, out, _ = _run(["receive", _env(_key_added(), host, "i2")])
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
    code, out, _ = _run(["receive", _env(_key_added(), host, "i")])
    assert code == 1 and "nothing changed" in out


def test_receive_and_confirm_take_no_home_or_agent_any_more(host: Path) -> None:
    for argv in (["receive", "--home", "x"], ["receive", "--agent", "a", "f"], ["confirm", "--home", "x"],
                 ["confirm", "--agent", "a"]):
        with pytest.raises(SystemExit):
            _run(argv)


def test_renew_shows_the_pin_and_needs_the_typed_yes(host: Path) -> None:
    trustwrite.write_state(_state(_pin(OWNER, OWN, until=NOW - DAY, confirmed=NOW - 30 * DAY)))
    assert _run(["renew", OWNER, "--days", "30"], "no\n")[0] == 1 and _pins()[OWNER].until == NOW - DAY
    code, out, _ = _run(["renew", OWNER, "--days", "30"], "yes\n")  # an ended pin is renewed only here
    assert code == 0 and _pins()[OWNER].until == NOW + 60 + 30 * DAY and _pins()[OWNER].confirmed == NOW + 60
    assert _run(["renew", OWNER, "--days", "91"], "yes\n")[0] == 1
    assert _run(["renew", "hu:nobody", "--days", "5"], "yes\n")[0] == 1  # no such pin
    code, out, _ = _run(["renew", OWNER, "--days", "90"], "yes\n")
    assert code == 0 and _pins()[OWNER].until == NOW + 60 + 90 * DAY


def test_remove_at_the_terminal_drops_a_key_or_the_pin_and_notes_the_time(host: Path) -> None:
    _two_keys()
    code, out, _ = _run(["remove", OWNER, "--key", OWN_PHONE.cred[:16]], "yes\n")
    assert code == 0 and _creds() == [OWN.cred] and trust.load().removed[OWNER] == NOW + 60
    assert _run(["remove", OWNER, "--key", "zzz"], "yes\n")[0] == 1
    assert _run(["remove", OWNER], "no\n")[0] == 1 and OWNER in _pins()
    assert _run(["remove", OWNER], "yes\n")[0] == 0 and _pins() == {} and trust.load().removed[OWNER] == NOW + 60
    assert _run(["remove", OWNER], "yes\n")[0] == 1  # no such pin any more


def test_a_key_waiting_when_the_pin_is_removed_is_dropped_at_the_next_look(host: Path) -> None:
    _receive(host, (_key_added(), "ka"))
    assert _run(["remove", OWNER], "yes\n")[0] == 0
    code, out, _ = _run(["confirm"], "yes\n")
    assert code == 0 and "dropped:" in out and _pins() == {} and trustwrite.read_store().items == ()


def test_the_new_commands_never_run_inside_the_sandbox(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    for argv in (["receive", "x"], ["confirm"], ["renew", OWNER], ["remove", OWNER]):
        code, out, _ = _run(argv, "yes\n")
        assert code == 2 and "never inside the sandbox" in out


# --- the files of 0.122.0 that hold invited persons --------------------------------------------

def test_list_says_how_many_pins_of_invited_persons_the_file_still_holds(host: Path) -> None:
    _put_trust(host, _trust_file([_file_pin(OWNER, "owner", until=NOW + 80 * DAY), _invited("hu:ann", "ann")]))
    code, out, _ = _run(["list"])
    assert code == 0 and "owner <hu:owner> (owner)" in out and "all classes" in out
    assert "1 pin(s) of other persons from before 0.123.0" in out and "hu:ann" not in out


def test_renew_writes_the_owners_pin_alone(host: Path) -> None:
    _put_trust(host, _trust_file([_file_pin(OWNER, "owner", until=NOW + 80 * DAY), _invited("hu:ann", "ann")]))
    assert trust.load().ignored == 1
    assert _run(["renew", OWNER, "--days", "10"], "yes\n")[0] == 0
    written = json.loads((host / trust.FILE).read_bytes())["pins"]
    assert [p["anchor"] for p in written] == [OWNER] and trust.load().ignored == 0
    assert "pin(s) of other persons" not in _run(["list"])[1]


def _store_file(d: Path, body: dict[str, Any]) -> None:
    (d / trustwrite.STORE).write_bytes(signedobj.canonical(body))
    (d / trustwrite.STORE).chmod(0o600)


def test_a_store_of_form_1_is_read_dropped_of_what_is_gone_and_written_without_invitations(host: Path) -> None:
    ka = _key_added()
    old = next(c["raw"] for c in VECTORS["bad_objects"] if c["why"].startswith("an acceptance as it was valid"))
    _store_file(host, {"form": 1, "invitations": [signedobj.b64u(b"an invitation of 0.122.0")],
                       "items": [signedobj.b64u(pinning.make_envelope(ka.obj, ka.proofs)),
                                 signedobj.b64u(_old_envelope(old))]})
    assert len(trustwrite.read_store().items) == 2
    code, out, shown = _run(["confirm"], "yes\n")
    assert code == 0 and "dropped:" in out and "a new key for" in shown and OWN_PHONE.cred in _creds()
    on_disk = json.loads((host / trustwrite.STORE).read_bytes())
    # form 1 with no invitation: `choirbus-trust` of 0.122.0 reads it after a downgrade
    assert on_disk == {"form": 1, "invitations": [], "items": []}


def test_the_store_is_read_strictly(host: Path) -> None:
    (host / trustwrite.STORE).write_bytes(b'{"form":2,"items":["!!"]}')
    (host / trustwrite.STORE).chmod(0o600)
    with pytest.raises(trustwrite.Refused):
        trustwrite.read_store()
    (host / trustwrite.STORE).write_bytes(b'{"form":2,"items":[]}')
    (host / trustwrite.STORE).chmod(0o666)
    with pytest.raises(trustwrite.Refused):
        trustwrite.read_store()


@pytest.mark.parametrize("why, body", [
    ("a form that does not exist", {"form": 3, "items": []}),
    ("form 2 with the invitations of form 1", {"form": 2, "invitations": [], "items": []}),
    ("form 1 without its invitations", {"form": 1, "items": []}),
    ("form 1 with an extra key", {"form": 1, "invitations": [], "items": [], "x": 1}),
    ("form 2 without its items", {"form": 2}),
    ("a scalar where a list belongs", {"form": 2, "items": "abc"}),
])
def test_a_store_that_is_not_of_its_form_is_refused(host: Path, why: str, body: dict[str, Any]) -> None:
    _store_file(host, body)
    with pytest.raises(trustwrite.Refused):
        trustwrite.read_store()


def test_a_store_of_form_1_and_one_of_form_2_are_both_read(host: Path) -> None:
    item = signedobj.b64u(b"x")
    _store_file(host, {"form": 1, "invitations": ["!!"], "items": [item]})  # form 1's invitations are never read
    assert trustwrite.read_store().items == (b"x",)
    _store_file(host, {"form": 2, "items": [item]})
    assert trustwrite.read_store().items == (b"x",)


def test_the_server_side_module_holds_no_writer() -> None:
    src = Path(trust.__file__).read_text()
    for word in ("os.replace", "O_WRONLY", "write_state"):
        assert word not in src, word
    import choirbus.server as server_module
    assert "trustwrite" not in Path(server_module.__file__).read_text()
    assert "trustwrite" not in Path(trust.__file__).read_text()


# --- the lock and the read after the yes (the review of #930) ---------------------------------

def test_a_removal_at_the_terminal_during_the_prompt_is_not_written_over(host: Path) -> None:
    _two_keys()
    _receive(host, (_key_added(Dev.make("tablet")), "ka"))
    code, out, _ = _run(["confirm"], "yes\n", meanwhile=lambda: _run(["remove", OWNER, "--key", OWN_PHONE.cred[:16]], "yes\n"))
    assert code == 1 and ("refused at the check again" in out or "no longer waits" in out)
    assert _creds() == [OWN.cred] and trust.load().removed[OWNER] == NOW + 60  # the removal and its note survive


def test_a_key_removal_received_during_a_renew_prompt_survives(host: Path) -> None:
    _two_keys()
    removal = _env(_signed(_removed_obj(OWN, OWN_PHONE), OWN_PHONE), host, "rem")
    code, _, _ = _run(["renew", OWNER], "yes\n", meanwhile=lambda: _run(["receive", removal]))
    assert code == 0 and _creds() == [OWN_PHONE.cred] and _pins()[OWNER].until == NOW + 60 + 30 * DAY


def test_a_renewal_of_a_pin_removed_during_the_prompt_is_refused(host: Path) -> None:
    code, out, _ = _run(["renew", OWNER], "yes\n", meanwhile=lambda: _run(["remove", OWNER], "yes\n"))
    assert code == 1 and "no such pin" in out and _pins() == {}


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
    _receive(host, (_key_added(), "ka"))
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
    _run(["confirm"], "no\n", meanwhile=try_lock)
    assert seen == [True]
