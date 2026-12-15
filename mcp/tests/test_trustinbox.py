"""The host's inbox of the carrier's trust objects (RT-6.52 step 10b, ADR-024): the server keeps
strict envelopes as files and judges none; `choirbus-trust receive --inbox` judges and removes them."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_pinning import NOW, OWN, OWN_PHONE, Dev, _key_added, _removed_obj, _signed
from test_trustcmd_objects import _creds, _run, host  # noqa: F401  (host is a fixture)

from choirbus import natsbus, pinning, trustinbox



pytestmark = pytest.mark.usefixtures("file_pins_only")  # the file's own reading, no key list record (RT-6.55)

def _removal(**kw: object) -> pinning.Checked:
    """A key removal: the owner's phone takes the laptop's key away."""
    return _signed(_removed_obj(OWN, OWN_PHONE, **kw), OWN_PHONE)


def _added(name: str = "owner-phone") -> pinning.Checked:
    """A new key of the owner; each name makes other bytes."""
    return _key_added(OWN_PHONE if name == "owner-phone" else Dev.make(name))


def _raw(c: pinning.Checked) -> bytes:
    return pinning.make_envelope(c.obj, c.proofs)


@pytest.fixture()
def inbox(tmp_path: Path) -> Path:
    return tmp_path / "trust-inbox"


def _names(path: Path) -> list[str]:
    return sorted(p.name for p in path.iterdir())


def test_a_strict_envelope_is_kept_once_under_its_hash_and_the_folder_is_closed(inbox: Path) -> None:
    raw = _raw(_added())
    assert trustinbox.put(raw, inbox) == "kept"
    assert trustinbox.put(raw, inbox) == "known"
    (it,) = trustinbox.items(inbox)
    assert it.raw == raw and it.name == hashlib.sha256(raw).hexdigest() + trustinbox.SUFFIX
    assert _names(inbox) == [it.name]  # no temporary file left behind
    assert ((inbox / it.name).stat().st_mode & 0o077) == 0 and (inbox.stat().st_mode & 0o077) == 0


def test_junk_a_big_one_a_link_and_a_full_folder_are_dropped(inbox: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert trustinbox.put(b"not json", inbox) == "dropped"
    assert trustinbox.put(b"x" * (trustinbox.MAX_BYTES + 1), inbox) == "dropped"
    assert trustinbox.put(b'{"v":1,"kind":"invitation"}', inbox) == "dropped"  # an object of a kind that left is no envelope
    assert not inbox.exists() or trustinbox.items(inbox) == []
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    assert trustinbox.put(_raw(_added()), link) == "dropped" and list(real.iterdir()) == []
    open_dir = tmp_path / "open"
    open_dir.mkdir(mode=0o755)
    assert trustinbox.put(_raw(_added()), open_dir) == "dropped"
    monkeypatch.setattr(trustinbox, "MAX_FILES", 1)
    assert trustinbox.put(_raw(_added()), inbox) == "kept"
    assert trustinbox.put(_raw(_added("tablet")), inbox) == "dropped"


def test_a_key_removal_evicts_the_oldest_other_envelope_when_the_folder_is_full(
        inbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A flood of well-formed junk cannot keep a removal out of the inbox."""
    monkeypatch.setattr(trustinbox, "MAX_FILES", 2)
    first, second = _raw(_added()), _raw(_added("tablet"))
    assert trustinbox.put(first, inbox) == "kept" and trustinbox.put(second, inbox) == "kept"
    removal = _raw(_removal())
    assert trustinbox.put(removal, inbox) == "kept"
    raws = [i.raw for i in trustinbox.items(inbox)]
    assert removal in raws and len(raws) == 2 and not (first in raws and second in raws)
    # a second removal finds only a removal and one other left: it evicts the other, never a removal
    assert trustinbox.put(_raw(_removal(iat=NOW + 1, exp=NOW + 3601)), inbox) == "kept"
    assert removal in [i.raw for i in trustinbox.items(inbox)]


def test_only_files_named_by_their_hash_are_listed_and_removed(inbox: Path, tmp_path: Path) -> None:
    raw = _raw(_added())
    assert trustinbox.put(raw, inbox) == "kept"
    outside = tmp_path / "secret"
    outside.write_text("API_KEY=x\n")
    (inbox / "prod.env").write_bytes(b"x")  # another name
    (inbox / ("a" * 64 + trustinbox.SUFFIX)).write_bytes(raw)  # the right shape, bytes of another hash
    (inbox / ("b" * 64 + trustinbox.SUFFIX)).symlink_to(outside)  # a link
    (it,) = trustinbox.items(inbox)
    assert it.raw == raw
    trustinbox.remove(it, inbox)
    assert sorted(p.name for p in inbox.iterdir()) == sorted(["prod.env", "a" * 64 + trustinbox.SUFFIX, "b" * 64 + trustinbox.SUFFIX])
    assert outside.exists()


def test_receive_inbox_through_a_planted_link_deletes_nothing_outside(host: Path, tmp_path: Path) -> None:  # noqa: F811
    """The review's proof of concept (#960): a linked inbox folder must not make `receive` delete the
    target's files."""
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text("API_KEY=hunter2\n")
    (project / "prod.env").write_text("DB=x\n")
    link = tmp_path / "state" / "trust-inbox"
    link.parent.mkdir(mode=0o700)
    link.symlink_to(project)
    code, out, _ = _run(["receive", "--inbox", str(link)])
    assert (project / ".env").exists() and (project / "prod.env").exists() and "nothing to receive" in out and code == 0


def test_the_server_keeps_what_the_trust_consumer_delivers_and_nothing_else(
        inbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trustinbox, "inbox_dir", lambda: inbox)
    bus = SimpleNamespace(name="agent-a")
    raw = _raw(_added())
    own = f"$JS.ACK.TRUST.agent-a_trust.1.5.1.{1_700_000_000 * 10**9}.0"
    foreign = f"$JS.ACK.TRUST.agent-b_trust.1.5.1.{1_700_000_000 * 10**9}.0"
    for reply in (None, "plain", foreign):
        asyncio.run(natsbus.NatsBus._on_trust_msg(bus, SimpleNamespace(reply=reply, data=raw)))  # type: ignore[arg-type]
    assert trustinbox.items(inbox) == []
    asyncio.run(natsbus.NatsBus._on_trust_msg(bus, SimpleNamespace(reply=own, data=raw, subject="trust.projekt-x.ann")))  # type: ignore[arg-type]
    assert [i.raw for i in trustinbox.items(inbox)] == [raw]


def test_receive_inbox_judges_each_file_and_removes_it(host: Path, inbox: Path) -> None:  # noqa: F811
    assert trustinbox.put(_raw(_added()), inbox) == "kept"
    junk = b'{"v":1,"kind":"envelope"}'
    (inbox / (hashlib.sha256(junk).hexdigest() + trustinbox.SUFFIX)).write_bytes(junk)
    code, out, _ = _run(["receive", "--inbox", str(inbox)])
    assert code == 1  # the junk was refused, the key judged
    assert "waits for your yes" in out and "refused" in out
    assert trustinbox.items(inbox) == [] and _creds() == [OWN.cred]  # judged, removed, no key pinned by a receive
    assert _run(["receive", "--inbox", str(inbox)])[1] == "nothing to receive\n"


def test_nothing_the_inbox_holds_pins_anyone_without_the_owners_yes(host: Path, inbox: Path) -> None:  # noqa: F811
    assert trustinbox.put(_raw(_added("tablet")), inbox) == "kept"
    before = (host / "trust.json").read_bytes()
    _run(["receive", "--inbox", str(inbox)])
    assert (host / "trust.json").read_bytes() == before and _creds() == [OWN.cred]
