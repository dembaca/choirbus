"""The host's inbox of the carrier's trust objects (RT-6.52 step 10b, ADR-024): the server keeps
strict envelopes as files and judges none; `choirbus-trust receive --inbox` judges and removes them."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_pinning import _acceptance, _inv
from test_trustcmd_objects import HOME, _env, _pins, _run, host  # noqa: F401  (host is a fixture)

from choirbus import natsbus, pinning, trustinbox, trustwrite

ANN = "ann.k"


def _raw(c: pinning.Checked) -> bytes:
    return pinning.make_envelope(c.obj, c.proofs)


@pytest.fixture()
def inbox(tmp_path: Path) -> Path:
    return tmp_path / "trust-inbox"


def test_a_strict_envelope_is_kept_once_and_the_folder_is_closed(inbox: Path) -> None:
    raw = _raw(_inv())
    assert trustinbox.put(raw, inbox) == "kept"
    assert trustinbox.put(raw, inbox) == "known"
    (f,) = trustinbox.files(inbox)
    assert f.read_bytes() == raw and (f.stat().st_mode & 0o077) == 0 and (inbox.stat().st_mode & 0o077) == 0


def test_junk_a_big_one_a_link_and_a_full_folder_are_dropped(inbox: Path, tmp_path: Path) -> None:
    assert trustinbox.put(b"not json", inbox) == "dropped"
    assert trustinbox.put(b"x" * (trustwrite.ENVELOPE_MAX + 1), inbox) == "dropped"
    assert trustinbox.put(b'{"v":1,"kind":"invitation"}', inbox) == "dropped"  # an object is no envelope
    assert not inbox.exists() or trustinbox.files(inbox) == []
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    assert trustinbox.put(_raw(_inv()), link) == "dropped" and list(real.iterdir()) == []
    open_dir = tmp_path / "open"
    open_dir.mkdir(mode=0o755)
    assert trustinbox.put(_raw(_inv()), open_dir) == "dropped"
    trustinbox.MAX_FILES, old = 1, trustinbox.MAX_FILES
    try:
        assert trustinbox.put(_raw(_inv()), inbox) == "kept"
        assert trustinbox.put(_raw(_acceptance(_inv())), inbox) == "dropped"
    finally:
        trustinbox.MAX_FILES = old


def test_a_link_in_the_folder_is_never_listed(inbox: Path, tmp_path: Path) -> None:
    inbox.mkdir(mode=0o700)
    target = tmp_path / "elsewhere.env"
    target.write_bytes(_raw(_inv()))
    (inbox / ("a" * 64 + trustinbox.SUFFIX)).symlink_to(target)
    assert trustinbox.files(inbox) == []


def test_the_server_keeps_what_the_trust_consumer_delivers_and_nothing_else(
        inbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trustinbox, "inbox_dir", lambda: inbox)
    bus = SimpleNamespace(name="agent-a")
    raw = _raw(_inv())
    own = f"$JS.ACK.TRUST.agent-a_trust.1.5.1.{1_700_000_000 * 10**9}.0"
    foreign = f"$JS.ACK.TRUST.agent-b_trust.1.5.1.{1_700_000_000 * 10**9}.0"
    for reply in (None, "plain", foreign):
        asyncio.run(natsbus.NatsBus._on_trust_msg(bus, SimpleNamespace(reply=reply, data=raw)))  # type: ignore[arg-type]
    assert trustinbox.files(inbox) == []
    asyncio.run(natsbus.NatsBus._on_trust_msg(bus, SimpleNamespace(reply=own, data=raw)))  # type: ignore[arg-type]
    assert [p.read_bytes() for p in trustinbox.files(inbox)] == [raw]


def test_receive_inbox_judges_each_file_and_removes_it(host: Path, inbox: Path) -> None:  # noqa: F811
    inv = _inv()
    for c in (inv, _acceptance(inv)):
        assert trustinbox.put(_raw(c), inbox) == "kept"
    junk = inbox / ("0" * 64 + trustinbox.SUFFIX)
    junk.write_bytes(b"{}")
    code, out, _ = _run(["receive", *HOME, "--inbox", str(inbox)])
    assert code == 1  # the junk was refused, the others judged
    assert "kept for its acceptance" in out and "waits for your yes" in out and "refused" in out
    assert trustinbox.files(inbox) == [] and ANN not in _pins()  # judged, removed, nobody pinned by a receive
    assert _run(["receive", "--inbox", str(inbox)])[1] == "nothing to receive\n"


def test_nothing_the_inbox_holds_pins_anyone_without_the_owners_yes(host: Path, inbox: Path) -> None:  # noqa: F811
    assert trustinbox.put(_raw(_acceptance(_inv())), inbox) == "kept"
    before = (host / "trust.json").read_bytes()
    _run(["receive", *HOME, "--inbox", str(inbox)])
    assert (host / "trust.json").read_bytes() == before and ANN not in _pins()
    assert not [p for p in host.iterdir() if p.name.endswith(trustinbox.SUFFIX)]
    assert os.path.exists(host / "trust.json")
