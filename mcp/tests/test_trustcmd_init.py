"""`choirbus-trust init` (ADR-024 point 3, RT-6.52): the owner's first key, end to end on files.

It prints a host name, an anchor and a one-time code; the console's page signs an owner-key with
them; the host judges it against the code it made and pins it only after the person's yes at the
terminal. The checks themselves are `test_pinning.py`'s; here: what is printed, what is written,
what is refused, and that the code is in no file."""
from __future__ import annotations

import io
import time
from pathlib import Path
from typing import Any

import pytest
from test_pinning import (ANN_PC, CODE, NOW, ORIGIN, OWN, OWNER, RP, _owner_key, _times)
from test_trust import _Tty

from choirbus import joinfile, pinning, signedobj, trust, trustcmd, trustinbox

pytestmark = pytest.mark.usefixtures("file_pins_only")  # the file's own reading, no key list record (RT-6.55)

CONSOLE = ORIGIN  # https://console.example.org: the join file's console
HOST = "host-1"


class _Clock:
    """The host's clock, which `time.sleep` moves, and a hook that runs at each sleep."""

    def __init__(self) -> None:
        self.now = NOW + 30.0
        self.sleeps = 0
        self.hook: Any = None

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now - NOW  # the deadline runs on this clock, which sleep moves too

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now += seconds
        if self.hook is not None:
            todo, self.hook = self.hook, None
            todo()


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, _Clock]:
    d = tmp_path / "choirbus"
    d.mkdir(mode=0o700)
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700)
    monkeypatch.setattr(joinfile, "directory", lambda: d)
    monkeypatch.setattr(trust, "_cache", None)
    monkeypatch.delenv("CORRAL_SANDBOX", raising=False)
    monkeypatch.delenv("CB_AGENT_HOMES", raising=False)
    clock = _Clock()
    monkeypatch.setattr(time, "time", clock.time)
    monkeypatch.setattr(time, "monotonic", clock.monotonic)
    monkeypatch.setattr(time, "sleep", clock.sleep)
    monkeypatch.setattr(trustcmd, "_code", lambda: CODE)
    joinfile.write(joinfile.record(joinfile.parse_url(CONSOLE + "/join"), "owner", ""), mark=True)
    return d, inbox, clock


def _put(inbox: Path, c: pinning.Checked) -> None:
    trustinbox.put(pinning.make_envelope(c.obj, c.proofs), inbox)


def _init(inbox: Path, typed: str = "yes\n", *extra: str) -> tuple[int, str, str]:
    tty = _Tty(typed)
    out = io.StringIO()
    code = trustcmd.run(["init", "--anchor", OWNER, "--host-name", HOST, "--inbox", str(inbox), *extra], tty, out)
    return code, out.getvalue(), tty.shown


def _key(**kw: Any) -> pinning.Checked:
    return _owner_key(host=HOST, **kw)


def _files(*folders: Path) -> list[Path]:
    return [p for f in folders for p in f.rglob("*") if p.is_file()]


def test_it_prints_the_three_things_the_page_asks_for_and_pins_after_the_yes(host) -> None:
    d, inbox, _ = host
    _put(inbox, _key())
    code, out, shown = _init(inbox)
    assert code == 0, out
    for want in (f"Host name:  {HOST}", f"Your anchor: {OWNER}", "Code:       ABCD-EFGH-IJKL-MNOP", CONSOLE):
        assert want in out
    assert out.count("ABCD-EFGH-IJKL-MNOP") == 1  # shown once
    assert "Type yes" in shown
    st = trust.load()
    (pin,) = st.pins
    assert pin.anchor == OWNER and pin.keys[0]["label"] == "owner-yubikey"
    assert st.rp == RP and st.origin == ORIGIN
    assert not _files(inbox)  # the envelope is gone once judged


def test_a_no_or_no_answer_pins_nothing_and_spends_the_code(host) -> None:
    d, inbox, _ = host
    _put(inbox, _key())
    code, out, _ = _init(inbox, "no\n")
    assert code == 1 and "nothing pinned" in out and not trust.load().pinned
    assert not _files(inbox)
    _put(inbox, _key())
    code, out, _ = _init(inbox, "")
    assert code == 2 and not trust.load().pinned


def test_the_key_may_arrive_while_it_waits(host) -> None:
    d, inbox, clock = host
    clock.hook = lambda: _put(inbox, _key())
    code, out, _ = _init(inbox)
    assert code == 0 and clock.sleeps == 1 and trust.load().pinned


@pytest.mark.parametrize(("what", "kw", "text"), [
    ("another anchor", {"anchor": "hu:mallory"}, "anchor"),
    ("another console", {"origin": "https://evil.example.org"}, "console"),
    ("another relying party", {"rp": "evil.example.org"}, "console"),
    ("another host name", {"host": "host-2"}, "host name"),
])
def test_an_owner_key_for_another_anchor_console_or_host_is_refused(host, what, kw, text) -> None:
    d, inbox, clock = host
    _put(inbox, _owner_key(**{"host": HOST, **kw}))
    code, out, _ = _init(inbox)
    assert code == 1 and text in out and "run out" in out, what
    assert not trust.load().pinned and not _files(inbox)


def test_a_wrong_code_is_refused_and_it_keeps_waiting_for_the_right_one(host, monkeypatch) -> None:
    d, inbox, clock = host
    monkeypatch.setattr(trustcmd, "_code", lambda: "QQQQQQQQQQQQQQQQ")  # the object carries CODE's MAC
    _put(inbox, _key())
    clock.hook = lambda: None
    code, out, _ = _init(inbox)
    assert code == 1 and "mac" in out and "run out" in out and not trust.load().pinned
    assert clock.now >= NOW + 30 + trustcmd.INIT_WAIT_SEC  # it waited the whole time, not just once


def test_an_expired_object_and_an_expired_code_pin_nothing(host) -> None:
    d, inbox, clock = host
    clock.now = NOW + 3600.0  # the object's own window (10 minutes from NOW) is long over
    _put(inbox, _key())
    code, out, _ = _init(inbox)
    assert code == 1 and not trust.load().pinned and "run out" in out
    assert clock.now >= NOW + 3600 + trustcmd.INIT_WAIT_SEC


def test_two_owner_keys_for_one_code_are_a_conflict_and_neither_pins(host) -> None:
    d, inbox, _ = host
    _put(inbox, _key())
    _put(inbox, _key(dev=ANN_PC, **_times(life=500)))
    code, out, _ = _init(inbox)
    assert code == 1 and "two owner-keys" in out and not trust.load().pinned
    assert not _files(inbox)


def test_two_envelopes_of_one_key_are_one_key_and_it_pins(host) -> None:
    """Two valid signatures over the same object (ECDSA signs anew each time; an agent that reads
    the inbox can also flip s): one key, so no conflict that spends the code."""
    d, inbox, _ = host
    obj = dict(_key().obj)
    raw = signedobj.canonical(obj)
    for _ in range(2):
        trustinbox.put(pinning.make_envelope(obj, {"assertion": OWN.assertion(raw),
                                                  "mac": signedobj.b64u(signedobj.owner_key_mac(CODE, raw))}), inbox)
    assert len(_files(inbox)) == 2
    code, out, _ = _init(inbox)
    assert code == 0, out
    assert "two owner-keys" not in out and trust.load().pinned and not _files(inbox)


def test_a_second_key_that_comes_while_the_prompt_is_open_is_a_conflict(host, monkeypatch) -> None:
    d, inbox, _ = host
    _put(inbox, _key())
    real = trustcmd.joincmd._ask

    def ask(tty, text):  # the person submits a second key in the console while the prompt waits
        _put(inbox, _key(dev=ANN_PC, **_times(life=500)))
        return real(tty, text)

    monkeypatch.setattr(trustcmd.joincmd, "_ask", ask)
    code, out, _ = _init(inbox)
    assert code == 1 and "two owner-keys" in out and not trust.load().pinned
    assert not _files(inbox)


def test_a_replay_after_the_pin_and_a_second_init_pin_nothing(host) -> None:
    d, inbox, _ = host
    c = _key()
    _put(inbox, c)
    assert _init(inbox)[0] == 0
    before = (d / trust.FILE).read_bytes()
    _put(inbox, c)  # the same envelope again
    code, out, _ = _init(inbox)
    assert code == 1 and "owner's key" in out
    assert (d / trust.FILE).read_bytes() == before


def test_receive_touches_nothing_while_init_waits_and_drops_an_owner_key_after_the_pin(host) -> None:
    d, inbox, _ = host
    _put(inbox, _key())
    out = io.StringIO()
    assert trustcmd.run(["receive", "--inbox", str(inbox)], _Tty(""), out) == 1  # no owner pinned: it judges nothing
    assert "no owner's key pinned" in out.getvalue() and len(_files(inbox)) == 1  # the inbox is left alone
    assert _init(inbox)[0] == 0
    _put(inbox, _key(dev=OWN, **_times(life=500)))
    out = io.StringIO()
    assert trustcmd.run(["receive", "--inbox", str(inbox)], _Tty(""), out) == 1
    assert "owner key" in out.getvalue() or "owner-key" in out.getvalue()
    assert not _files(inbox)  # refused and dropped as any envelope that cannot be judged here


def test_a_wrong_inbox_folder_is_said_at_once_not_after_ten_minutes(host, tmp_path) -> None:
    d, inbox, clock = host
    code, out, _ = _init(tmp_path / "nowhere")
    assert code == 1 and "is no folder" in out and "ABCD" not in out and clock.sleeps == 0


def test_a_state_file_that_broke_while_the_prompt_was_open_pins_nothing(host, monkeypatch) -> None:
    d, inbox, _ = host
    _put(inbox, _key())
    real = trustcmd.trustwrite.fresh_state

    def broken() -> trust.State:
        return trust.State(True, (), problem="trust.json: broken")

    monkeypatch.setattr(trustcmd.trustwrite, "fresh_state", broken)
    code, out, _ = _init(inbox)
    monkeypatch.setattr(trustcmd.trustwrite, "fresh_state", real)
    assert code == 1 and "broken" in out and not trust.load().pinned


def test_it_refuses_inside_a_sandbox_and_without_a_join_file(host, monkeypatch) -> None:
    d, inbox, _ = host
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    code, out, _ = _init(inbox)
    assert code == 2 and "ABCD" not in out and "never inside the sandbox" in out
    monkeypatch.delenv("CORRAL_SANDBOX")
    (d / joinfile.file_path().name).unlink()
    code, out, _ = _init(inbox)
    assert code == 1 and "choirbus join" in out and "ABCD" not in out


def test_the_code_is_in_no_file_and_the_code_function_is_80_bits_of_base32(host, monkeypatch) -> None:
    d, inbox, _ = host
    _put(inbox, _key())
    assert _init(inbox)[0] == 0
    for path in _files(d, inbox):
        assert CODE.encode() not in path.read_bytes() and b"ABCD-EFGH" not in path.read_bytes(), path
    monkeypatch.undo()
    codes = {trustcmd._code() for _ in range(20)}
    assert len(codes) == 20
    for code in codes:
        assert len(signedobj.normalise_code(code, signedobj.OWNER_CODE_LEN)) == 16
