"""RT-6.55 step 7b, RT-6.64 step 2 (#1494): whether a key of the owner was ever pinned at this host.
The rule every row holds: in doubt it is not "never". Nothing here makes a record count."""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import random
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from older_hosts import load, tag_source
from test_natsbus import FakeMsg, _presence_reply
from test_ownerkeys import MEM, _entry, _pin_line, _rec, _state_now, make_host
from test_ownerkeys_login import ALICE, BOB, _bus
from test_pinning import ANN_PC, NOW, OWN

from choirbus import everpinned, follow, joinfile, keystore, ownerkeys, ownerpin, trust
from choirbus.everpinned import NEVER, ONCE, UNSURE, Standing
from choirbus.natsbus import Attestation, NatsBus, decode_attestation

AT = NOW + 120
HERE = ("https://kc.example.test/realms/bus", "agent-bus")   # conftest's TEST_INSTALLATION
ELSEWHERE = ("https://sso.other.test/realms/team", "choirbus")
MEM_ELSEWHERE = keystore.owner_keys_entry(*ELSEWHERE)
NOTE = everpinned.ever_pinned_entry(*HERE, ALICE)
EMPTY = _rec(anchor=ALICE)
FULL = _rec(_entry(OWN), anchor=ALICE)


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A host with nothing on it, a session of alice's, and every input certain: "never"."""
    folder = make_host(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerkeys.time, "time", lambda: float(AT))
    monkeypatch.setattr(everpinned, "LOCK_SEC", 0.0)
    _certain()
    yield folder
    follow.reset()


def _certain() -> None:
    ownerkeys.bind_installation(lambda: HERE)
    _who(ALICE, ALICE)
    _says("never")
    _carrier_read()


def _who(owner: str, login: str) -> None:
    ownerkeys.bind(lambda: owner, lambda: login)


def _says(word: str | None, anchor: str = ALICE) -> None:
    everpinned.bind(lambda now: None if word is None else (anchor, word))


def _carrier_read() -> None:
    follow.reset()
    follow.delivered(0, first=True)


def _now() -> Standing:
    return ownerkeys.standing(AT)


def _restart(word: str | None = "never") -> None:
    ownerkeys.reset()
    _carrier_read()
    _says(word)


def _memory(raw: bytes, name: str = MEM, anchor: str = ALICE) -> None:
    ownerkeys.save_memory({anchor: ownerkeys.first_use(ownerkeys.parse_record(raw, NOW + 60), NOW)}, name=name)


def _file(folder: Path, name: str, text: str | bytes, mode: int = 0o600) -> Path:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    path.chmod(mode)
    return path


def _settings(name: str = "") -> Path:
    folder = joinfile.directory()
    folder.mkdir(parents=True, exist_ok=True)
    if name:
        (folder / name).write_text("{}")
    return folder


def _deliver(bus: NatsBus, raw: bytes, anchor: str = ALICE, reply: str | None = "") -> None:
    """A message on `anchor`'s key list subject through the server's own handler."""
    reply = f"$JS.ACK.KEYS.{bus.name}_keys.1.1.1.{NOW * 10**9}.0" if reply == "" else reply
    asyncio.run(bus._on_keys_msg(SimpleNamespace(reply=reply, data=raw, subject=f"{bus._s.presence}_keys.{anchor}.v1")))


# --- never -------------------------------------------------------------------------------------

def test_never_only_with_every_input_certain_and_the_question_leaves_no_trace(host: Path) -> None:
    assert _now().kind == NEVER and _now().owner == ALICE
    assert not host.exists()                                                 # asking writes nothing
    assert _state_now() == trust.UNPINNED
    _memory(_rec(_entry(ANN_PC), anchor=BOB), anchor=BOB)                    # another owner's keys say nothing of alice
    everpinned.seen(BOB)
    assert _now().kind == NEVER


def test_the_mandate_s_ground_needs_no_carrier(host: Path) -> None:
    """#1383 (n1:67567's blocker): the carrier check waits for a trust stream that an empty one
    never delivers — a host without any passkey would stay unsure forever and lose its mandate.
    The mandate's ground leaves that check out; the attestation alone says whether the owner
    ever had a key list."""
    follow.reset()  # nothing delivered: the carrier is unread, and an empty stream never will
    assert _now().kind == UNSURE                                             # the whole standing waits for it
    assert ownerkeys.standing(AT, everpinned.MANDATE_CHECKS).kind == NEVER   # the mandate's ground does not


# --- once --------------------------------------------------------------------------------------

def _pin(monkeypatch: pytest.MonkeyPatch, line: str, name: str = "CB_OWNER_PIN") -> None:
    monkeypatch.setenv(name, line)
    monkeypatch.setattr(ownerpin, "_cache", None)


ONCE_ROWS: dict[str, Callable[[Path, pytest.MonkeyPatch], Any]] = {
    "a fixed pin": lambda h, m: _pin(m, _pin_line(OWN, anchor=ALICE)),
    "a broken fixed pin": lambda h, m: _pin(m, "cbpin1-broken"),
    "a pin file that is not there": lambda h, m: _pin(m, str(h / "none"), "CB_OWNER_PIN_FILE"),
    "this installation's memory": lambda h, m: _memory(FULL),
    "another installation's memory": lambda h, m: _memory(FULL, MEM_ELSEWHERE),
    "the shared memory of before 0.131.0": lambda h, m: _memory(FULL, ownerkeys.ENTRY),
    "a memory kept for this run": lambda h, m: ownerkeys._mem_only.update({(MEM, ALICE): {}}),
    "trust.json": lambda h, m: _settings("trust.json"),
    "trust.pinned": lambda h, m: _settings("trust.pinned"),
    "a record held": lambda h, m: ownerkeys.offer(FULL, ALICE, 1, NOW + 60),
    "a record seen": lambda h, m: everpinned.seen(ALICE),
    "listed": lambda h, m: _says("listed"),
    "the note": lambda h, m: _file(h, NOTE, "x"),
    "an empty note": lambda h, m: _file(h, NOTE, ""),
    "another installation's note": lambda h, m: _file(h, everpinned.ever_pinned_entry(*ELSEWHERE, ALICE), "x"),
}


@pytest.mark.parametrize("row", ONCE_ROWS)
def test_once_whatever_the_attestation_says(host: Path, monkeypatch: pytest.MonkeyPatch, row: str) -> None:
    ONCE_ROWS[row](host, monkeypatch)
    assert _now().kind == ONCE


RECORDS = {
    "keys": FULL, "no key": EMPTY, "no body": b"", "no json": b"\xff{", "an empty object": b"{}",
    "another anchor in the body": _rec(_entry(OWN), anchor=BOB), "run out long ago": _rec(anchor=ALICE, iat=NOW - 30 * 86400),
    "from the future": _rec(anchor=ALICE, iat=NOW + 9999), "too long a life": _rec(anchor=ALICE, exp=NOW + 99 * 86400),
}


@pytest.mark.parametrize("raw", RECORDS)
def test_any_record_on_the_owners_subject_is_once_and_stays_so_over_a_restart(host: Path, raw: str) -> None:
    """The record is then withheld and the attestation still says "never": the note speaks."""
    bus = _bus()
    _certain()
    _deliver(bus, RECORDS[raw])
    assert _now().kind == ONCE
    _restart()
    assert _now().kind == ONCE and (host / NOTE).stat().st_mode & 0o777 == 0o600


def test_a_message_without_the_consumers_metadata_is_once_too_and_still_no_record(host: Path) -> None:
    bus = _bus()
    _certain()
    _deliver(bus, FULL, reply=None)
    assert _now().kind == ONCE and ownerkeys.record_of(ALICE) is None


def test_a_record_that_comes_ends_a_never(host: Path) -> None:
    bus = _bus()
    _certain()
    assert _now().kind == NEVER
    _deliver(bus, _rec(_entry(ANN_PC), anchor=BOB), BOB)
    assert _now().kind == NEVER
    _deliver(bus, EMPTY)
    assert _now().kind == ONCE


def test_a_record_that_comes_while_the_question_is_asked_ends_it(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keystore.HostFile, "save", _raising(OSError(28, "No space left on device")))  # no note to find
    monkeypatch.setattr(follow, "carrier_unread", lambda: everpinned.seen(ALICE) or "")
    assert _now().kind == ONCE


# --- unsure ------------------------------------------------------------------------------------

def _locked(folder: Path, name: str) -> Any:
    path = _file(folder, name + ".lock", "")
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _raising(exc: BaseException) -> Callable[..., Any]:
    def fail(*_a: Any, **_k: Any) -> Any:
        raise exc
    return fail


def _no_listing(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host.mkdir()
    monkeypatch.setattr(everpinned.os, "listdir", _raising(PermissionError(1, "not permitted")))


def _dropped(*_a: Any) -> None:
    for i in range(ownerkeys.HELD_ANCHORS + 1):
        _who("", "")
        anchor = ALICE if i == 0 else f"p{i}"
        ownerkeys.offer(_rec(_entry(OWN), anchor=anchor), anchor, 1, NOW + 60)
    _who(ALICE, ALICE)


UNSURE_ROWS: dict[str, Callable[[Path, pytest.MonkeyPatch], Any]] = {
    "the owner not known": lambda h, m: _who("", ALICE),
    "the own login not known": lambda h, m: _who(ALICE, ""),
    "another owner than the login": lambda h, m: _who(BOB, ALICE),
    "another owner than the login, attested never": lambda h, m: (_who(BOB, ALICE), _says("never", BOB)),
    "the installation not known": lambda h, m: ownerkeys.bind_installation(lambda: None),
    "no valid attestation": lambda h, m: _says(None),
    "an attestation of another owner": lambda h, m: _says("never", BOB),
    "listed for another owner": lambda h, m: _says("listed", BOB),
    "an attestation that does not say": lambda h, m: _says(""),
    "an unknown word": lambda h, m: _says("Never"),
    "the memory's lock": lambda h, m: _locked(h, MEM),
    "another memory's lock": lambda h, m: _locked(h, MEM_ELSEWHERE),
    "the shared memory's lock": lambda h, m: _locked(h, ownerkeys.ENTRY),
    "a lock that is a link": lambda h, m: (_file(h, "x", ""), (h / (MEM + ".lock")).symlink_to(h / "x")),
    "a lock that cannot be opened": lambda h, m: _file(h, MEM + ".lock", "", 0),
    "a memory others may read": lambda h, m: _file(h, MEM, '{"form":1,"owners":{}}', 0o644),
    "a memory that is a link": lambda h, m: (_file(h, "x", "y"), (h / MEM).symlink_to(h / "x")),
    "a dangling memory": lambda h, m: (_file(h, "x", "y"), (h / MEM).symlink_to(h / "gone")),
    "an empty memory": lambda h, m: _file(h, MEM, ""),
    "a memory of nobody": lambda h, m: _file(h, MEM, '{"form":1,"owners":{}}'),
    "a memory that does not decode": lambda h, m: _file(h, MEM, "{"),
    "a memory that is no text": lambda h, m: _file(h, MEM, b"\xff\xfe"),
    "a memory of another form": lambda h, m: _file(h, MEM, '{"form":2,"owners":{}}'),
    "another's memory, empty": lambda h, m: _file(h, MEM_ELSEWHERE, ""),
    "the shared memory, empty": lambda h, m: _file(h, ownerkeys.ENTRY, ""),
    "a copy of a memory": lambda h, m: _file(h, MEM + ".bak", "{}"),
    "a store that cannot be listed": _no_listing,
    "a store that cannot be written": lambda h, m: (h.mkdir(0o700), h.chmod(0o500)),
    "a store that could not be made": lambda h, m: m.setattr(everpinned.os, "access", lambda *a, **k: False),
    "a store open to others": lambda h, m: (h.mkdir(), h.chmod(0o755)),
    "a store that is a link": lambda h, m: ((h.parent / "x").mkdir(0o700), h.symlink_to(h.parent / "x")),
    "a store that is a file": lambda h, m: (h.write_text(""),),
    "a settings directory that is a file": lambda h, m: (_settings().rmdir(), joinfile.directory().write_text("")),
    "no home in the user database": lambda h, m: m.setattr(joinfile, "directory", _raising(joinfile.NoHome("none"))),
    "the owner's record dropped": _dropped,
    "a carrier that delivered nothing": lambda h, m: follow.reset(),
    "a carrier not at its end": lambda h, m: (follow.reset(), follow.delivered(3, first=True)),
    "a carrier not read from its start": lambda h, m: (follow.reset(), follow.delivered(0)),
    "a lost connection": lambda h, m: follow.lost(),
    "a carrier denied": lambda h, m: follow.carrier(False),
}


@pytest.mark.parametrize("row", UNSURE_ROWS)
def test_a_doubt_is_unsure(host: Path, monkeypatch: pytest.MonkeyPatch, row: str) -> None:
    fd = UNSURE_ROWS[row](host, monkeypatch)
    got = _now()
    assert got.kind == UNSURE and got.why and str(host) not in got.why
    if isinstance(fd, int):
        os.close(fd)
        assert _now().kind == NEVER                                          # the lock is free again


@pytest.mark.parametrize("who, why", [(("", ALICE), "session's owner"), ((ALICE, ""), "own login"), ((BOB, ALICE), "attested owner")])
def test_it_names_who_is_not_known(host: Path, who: tuple[str, str], why: str) -> None:
    _who(*who)
    assert why in _now().why


@pytest.mark.skipif(os.geteuid() == 0, reason="root looks at everything")
def test_a_trust_json_that_cannot_be_looked_at_is_unsure(host: Path) -> None:
    folder = _settings()
    folder.chmod(0)
    try:
        assert _now().kind == UNSURE
    finally:
        folder.chmod(0o700)
    assert _now().kind == NEVER


@pytest.mark.parametrize("doubt", [r for r in UNSURE_ROWS if "store" not in r and "owner" not in r])
def test_once_wins_over_a_doubt(host: Path, monkeypatch: pytest.MonkeyPatch, doubt: str) -> None:
    _file(host, NOTE, "x")
    UNSURE_ROWS[doubt](host, monkeypatch)
    assert _now().kind == ONCE


READS = [(ownerpin, "given"), (ownerkeys, "_owner"), (ownerkeys, "_login"), (ownerkeys, "_installation"),
         (ownerkeys, "_held"), (everpinned, "_word"), (follow, "carrier_unread"), (joinfile, "directory"),
         (keystore, "store_directory"), (everpinned.os, "listdir"), (everpinned.os, "lstat"),
         (everpinned.fcntl, "flock"), (everpinned.os, "access"), (ownerkeys, "load_memory")]


@pytest.mark.parametrize("exc", [OSError(5, "input/output error"), RuntimeError("x"), keystore.KeyStoreError("x")])
@pytest.mark.parametrize("read", READS, ids=lambda r: r[1])
def test_each_read_that_fails_is_unsure_and_never_raises(host: Path, monkeypatch: pytest.MonkeyPatch, read: tuple[Any, str],
                                                         exc: Exception) -> None:
    _memory(_rec(_entry(ANN_PC), anchor=BOB), anchor=BOB)
    _file(host, MEM + ".lock", "")
    _settings()
    assert _now().kind == NEVER
    everpinned._read.clear()
    with monkeypatch.context() as m:
        m.setattr(*read, _raising(exc))
        assert _now().kind == UNSURE
    assert _now().kind == NEVER


def test_a_changed_memory_is_read_again(host: Path) -> None:
    _memory(_rec(_entry(ANN_PC), anchor=BOB), anchor=BOB)
    assert _now().kind == NEVER
    _memory(FULL)
    assert _now().kind == ONCE
    (host / MEM).chmod(0o644)
    assert _now().kind == UNSURE


def test_more_people_than_are_remembered(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Beyond KNOWN_MAX only this host's own people are sure not to be among those passed over."""
    monkeypatch.setattr(everpinned, "KNOWN_MAX", 2)
    for i in range(5):
        everpinned.seen(f"p{i}")
    assert _now().kind == NEVER                                              # alice was this host's all along
    _who("", "")
    everpinned.seen(ALICE)                                                   # no room, and nobody knew whose it is
    _who(ALICE, ALICE)
    everpinned.seen("p9")                                                    # passed over with alice known: changes nothing
    assert _now().kind == UNSURE
    everpinned.seen(ALICE)
    assert _now().kind == ONCE


# --- the note ----------------------------------------------------------------------------------

def test_the_note_changes_no_pin_and_no_memory(host: Path) -> None:
    _file(host, NOTE, "x")
    assert _now().kind == ONCE
    assert _state_now() == trust.UNPINNED and ownerkeys.memory_files() == [] and not ownerkeys._remembers()
    bus = _bus()
    _certain()
    _deliver(bus, FULL)
    assert _state_now().pinned and json.loads((host / MEM).read_text())["owners"][ALICE]["first_seen"] == AT


def test_listed_is_noted_as_the_attestation_comes(host: Path) -> None:
    bus = _bus()
    _own_attestation(bus)
    _own_attestation(bus, 2, word="listed", agent="q7k2m9x4p3r5t6v2w3y4z5a6b")  # another agent's
    assert bus.attestation_of(bus.name) is not None and not (host / NOTE).exists()
    _own_attestation(bus, 3, word="listed")
    assert (host / NOTE).exists()
    _restart()
    _who(ALICE, ALICE)
    assert _now().kind == ONCE


def test_listed_as_the_question_finds_it_is_noted_too(host: Path) -> None:
    _says("listed")
    assert _now().kind == ONCE and (host / NOTE).exists()


def test_a_note_that_cannot_be_written_holds_for_the_run_and_is_tried_again(host: Path, monkeypatch: pytest.MonkeyPatch,
                                                                            caplog: pytest.LogCaptureFixture) -> None:
    with monkeypatch.context() as m:
        m.setattr(keystore.HostFile, "save", _raising(OSError(28, "No space left on device")))
        everpinned.seen(ALICE)
        assert _now().kind == ONCE and _now().kind == ONCE and not host.exists()
    assert caplog.text.count("could not be written") == 1
    assert _now().kind == ONCE and (host / NOTE).exists()
    _restart()
    assert _now().kind == ONCE


PINS: dict[str, Callable[[Path, pytest.MonkeyPatch], Any]] = {
    row: ONCE_ROWS[row] for row in ("a fixed pin", "a broken fixed pin", "a pin file that is not there", "trust.json", "trust.pinned")}


def _own_attestation(bus: NatsBus, seq: int = 1, word: str = "never", agent: str = "") -> None:
    """The login service's attestation through the server's own handler."""
    agent = agent or bus.name
    body = {"v": 1, "agent": agent, "owner": {"anchor": ALICE, "name": "alice"}, "trusted": [], "cut": False,
            "iat": NOW, "exp": NOW + 900, "owner_key_list": word}
    asyncio.run(bus._on_presence_msg(FakeMsg(f"{bus._s.presence}.attest.{agent}.v1",
                                             _presence_reply(bus, seq, seq, NOW + seq), json.dumps(body).encode())))


def _pins_gone() -> None:
    os.environ.pop("CB_OWNER_PIN", None)
    os.environ.pop("CB_OWNER_PIN_FILE", None)
    ownerpin._cache = None
    for name in trust._OLD_FILES:
        (joinfile.directory() / name).unlink(missing_ok=True)


@pytest.mark.parametrize("pin", PINS)
def test_a_pin_is_noted_as_the_attestation_comes_though_nobody_asks(host: Path, monkeypatch: pytest.MonkeyPatch, pin: str) -> None:
    bus = _bus()
    PINS[pin](host, monkeypatch)
    _own_attestation(bus)
    before = (host / NOTE).stat()
    _own_attestation(bus, 2)
    after = (host / NOTE).stat()
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)  # not written again
    _pins_gone()
    _restart()
    _who(ALICE, ALICE)
    assert _now() == Standing(ONCE, "noted earlier that a key of the owner was pinned or listed here", ALICE)
    assert _state_now() == trust.UNPINNED                                    # and it pins nothing
    _who(BOB, BOB)
    _says("never", BOB)
    assert _now().kind == NEVER                                              # another owner on the same store


def test_a_question_notes_a_pin_too(host: Path) -> None:
    _settings("trust.json")
    assert _now().kind == ONCE and (host / NOTE).exists()


def test_a_pin_that_names_somebody_else_leaves_no_note(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bus = _bus()
    _pin(monkeypatch, _pin_line(OWN, anchor=BOB))
    _own_attestation(bus)
    assert _now().kind == ONCE and not host.exists()                         # once while it is set
    _pins_gone()
    _restart()
    _who(ALICE, ALICE)
    assert _now().kind == NEVER


@pytest.mark.parametrize("pin", PINS)
@pytest.mark.parametrize("who", [(BOB, ALICE), ("", ALICE), (ALICE, "")])
def test_a_pin_leaves_no_note_while_the_owner_is_not_the_own_login(host: Path, monkeypatch: pytest.MonkeyPatch, pin: str,
                                                                   who: tuple[str, str]) -> None:
    _who(*who)
    PINS[pin](host, monkeypatch)
    everpinned.heed()
    assert _now().kind == ONCE and not host.exists()


@pytest.mark.parametrize("pin", PINS)
def test_a_pins_note_that_cannot_be_written_holds_for_the_run(host: Path, monkeypatch: pytest.MonkeyPatch, pin: str) -> None:
    with monkeypatch.context() as m:
        m.setattr(keystore.HostFile, "save", _raising(OSError(28, "No space left on device")))
        PINS[pin](host, monkeypatch)
        everpinned.heed()
        _pins_gone()
        assert _now().kind == ONCE and not host.exists()
    everpinned.heed()                                                        # tried again, the pin gone by now
    assert (host / NOTE).exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
@pytest.mark.parametrize("made", [True, False], ids=["the store read-only", "the store never made"])
def test_after_a_restart_a_store_that_takes_no_note_is_unsure(host: Path, monkeypatch: pytest.MonkeyPatch, made: bool) -> None:
    """The record is withheld and the attestation says "never": only the store's state is left to tell."""
    closed = host if made else host.parent / "state"
    closed.mkdir(mode=0o700)
    if not made:
        monkeypatch.setattr(keystore, "store_directory", lambda environ=None, folder=None: closed / "login")
    closed.chmod(0o500)
    try:
        everpinned.seen(ALICE)
        assert _now().kind == ONCE
        _restart()
        assert _now() == Standing(UNSURE, "the login store cannot be written", ALICE)
    finally:
        closed.chmod(0o700)


def test_what_a_host_cannot_tell_after_a_restart(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.64: the write failed once for a passing reason, and nothing else is left that speaks."""
    with monkeypatch.context() as m:
        m.setattr(keystore.HostFile, "save", _raising(OSError(28, "No space left on device")))
        everpinned.seen(ALICE)
        assert _now().kind == ONCE
    _restart()
    assert _now().kind == NEVER


def test_questions_in_a_loop_never_make_a_memorys_writer_fail(host: Path) -> None:
    """A question holds the memory's lock shared for a moment; every writer tries its exclusive one again
    for two seconds (`ownerkeys._file_lock`, the only way to it, since 0.125.0)."""
    with ownerkeys._file_lock(MEM):
        pass                                                                 # the lock file is there
    stop, asked = threading.Event(), [0, 0]

    def ask(n: int) -> None:
        while not stop.is_set():
            everpinned._locks(ALICE, float(AT))
            asked[n] += 1

    askers = [threading.Thread(target=ask, args=(n,)) for n in range(2)]
    for th in askers:
        th.start()
    try:
        for i in range(30):
            with ownerkeys._file_lock(MEM):                                  # a LockError would fail here
                _memory(_rec(_entry(OWN), anchor=ALICE, iat=NOW + i))
    finally:
        stop.set()
        for th in askers:
            th.join()
    assert min(asked) > 0


def test_a_writer_that_meets_a_question_waits_for_it(host: Path) -> None:
    fd = os.open(_file(host, MEM + ".lock", ""), os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_SH)                                           # as a question holds it
    done = threading.Timer(0.12, os.close, (fd,))
    done.start()
    start = time.monotonic()
    with ownerkeys._file_lock(MEM):
        assert time.monotonic() - start > 0.1
    done.join()


def test_a_note_waits_for_the_installation(host: Path) -> None:
    ownerkeys.bind_installation(lambda: None)
    everpinned.seen(ALICE)
    assert _now().kind == ONCE and not host.exists()
    ownerkeys.bind_installation(lambda: HERE)
    assert _now().kind == ONCE and (host / NOTE).exists()
    assert everpinned.ever_pinned_entry(*ELSEWHERE, ALICE) != NOTE           # each installation has its own


def test_each_owner_of_an_installation_has_a_note_of_their_own(host: Path) -> None:
    everpinned.seen(ALICE)
    _restart()
    _who(BOB, BOB)
    _says("never", BOB)
    assert _now().kind == NEVER                                              # bob takes the installation over
    _who(ALICE, ALICE)
    _says("never")
    assert _now().kind == ONCE


def test_a_note_is_written_for_the_hosts_own_login_alone(host: Path) -> None:
    for i in range(3):
        everpinned.seen(f"p{i}")
    _who(BOB, ALICE)
    everpinned.seen(BOB)
    assert not host.exists()


def test_a_host_of_0_131_0_on_the_same_store_never_sees_the_note(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The downgrade: such a host takes every file `owner_keys_*` for a memory, and would close for one."""
    assert not NOTE.startswith(ownerkeys.ENTRY)
    source = tag_source("v0.131.0", "ownerkeys")
    if source is None:
        pytest.skip("v0.131.0 is not in this checkout")
    _file(host, NOTE, "x")
    old = load("v0.131.0", "ownerkeys", source, monkeypatch)
    old.bind(lambda: ALICE)
    old.bind_installation(lambda: HERE)
    assert old.memory_files() == [] and old.overlay(trust.UNPINNED, AT) == trust.UNPINNED
    assert (host / NOTE).exists()


# --- the attestation's word --------------------------------------------------------------------

@pytest.mark.parametrize("raw, word", [("never", "never"), ("listed", "listed"), ("Never", ""), ("never ", ""), ("", ""),
                                       (None, ""), (True, ""), (0, ""), (["never"], ""), ({"never": 1}, "")])
def test_only_the_two_known_words_are_read(raw: Any, word: str) -> None:
    body = {"v": 1, "agent": "a", "owner": {"anchor": ALICE, "name": "alice"}, "trusted": [], "cut": False,
            "iat": NOW, "exp": NOW + 900}
    assert decode_attestation(json.dumps(body).encode(), "a").owner_key_list == ""
    assert decode_attestation(json.dumps(body | {"owner_key_list": raw}).encode(), "a").owner_key_list == word


def test_the_attestation_holds_until_its_end_by_both_clocks(host: Path) -> None:
    bus = _bus()                                                             # binds its own word
    _carrier_read()
    assert ownerkeys.standing(AT).kind == UNSURE                             # none yet
    bus._keep_attestation(bus.name, 1, float(NOW), Attestation(ALICE, "alice", (), False, NOW + 900.0,
                                                               owner_key_list="never"))
    assert ownerkeys.standing(AT).kind == NEVER
    assert ownerkeys.standing(NOW + 960).kind == NEVER                       # 60 s of skew
    assert ownerkeys.standing(NOW + 961).kind == UNSURE                      # run out by this host's clock
    bus._server_now = NOW + 900.0
    assert ownerkeys.standing(AT).kind == UNSURE                             # and by the server's
    bus._server_now = float(NOW)
    bus._lost = True
    assert ownerkeys.standing(AT).kind == UNSURE                             # a key list would not arrive
    bus._lost = False
    bus._keep_attestation(bus.name, 2, NOW + 1.0, Attestation(ALICE, "alice", (), False, NOW + 900.0))
    assert ownerkeys.standing(AT).kind == UNSURE                             # a newer one that does not say


def test_bus_info_says_it(host: Path) -> None:
    assert trust.info(AT)["ever_pinned"] == "never"
    _says("")
    assert trust.info(AT)["ever_pinned"].startswith("unsure: the attestation does not say")
    everpinned.seen(ALICE)
    assert trust.info(AT)["ever_pinned"].startswith("once: ")


# --- every combination -------------------------------------------------------------------------

Input = tuple[str, Callable[[Path, pytest.MonkeyPatch], Any]]
OWNERS_ONLY = "once, for alice"  # what says it only of alice


def _rows(kind: str, table: dict[str, Any], *names: str) -> list[Input]:
    return [(kind, table[n]) for n in names]


INPUTS: list[list[Input]] = [
    _rows(ONCE, ONCE_ROWS, "a fixed pin", "a broken fixed pin"),
    [*_rows(ONCE, ONCE_ROWS, "trust.json", "trust.pinned"), *_rows(UNSURE, UNSURE_ROWS, "no home in the user database")],
    _rows(OWNERS_ONLY, ONCE_ROWS, "a record held", "a record seen", "a memory kept for this run"),
    [*_rows(OWNERS_ONLY, ONCE_ROWS, "this installation's memory"),
     *_rows(UNSURE, UNSURE_ROWS, "an empty memory", "a memory of nobody", "a memory that does not decode", "a memory others may read")],
    [*_rows(OWNERS_ONLY, ONCE_ROWS, "another installation's memory"), *_rows(UNSURE, UNSURE_ROWS, "another's memory, empty")],
    [*_rows(OWNERS_ONLY, ONCE_ROWS, "the shared memory of before 0.131.0"), *_rows(UNSURE, UNSURE_ROWS, "the shared memory, empty")],
    _rows(OWNERS_ONLY, ONCE_ROWS, "the note", "another installation's note"),
    _rows(UNSURE, UNSURE_ROWS, "the memory's lock", "another memory's lock"),
    _rows(UNSURE, UNSURE_ROWS, "the installation not known"),
    _rows(UNSURE, UNSURE_ROWS, "a carrier that delivered nothing", "a carrier not at its end", "a lost connection", "a carrier denied"),
    [*_rows(OWNERS_ONLY, ONCE_ROWS, "listed"),
     *_rows(UNSURE, UNSURE_ROWS, "no valid attestation", "an attestation of another owner", "an unknown word",
            "an attestation that does not say", "listed for another owner")],
    _rows(UNSURE, UNSURE_ROWS, "the owner not known", "the own login not known", "another owner than the login"),
]


RANK = (NEVER, UNSURE, ONCE)


def _expected(kinds: list[str], owner: str) -> str:
    """The strongest of what the inputs say; what speaks only of alice says nothing of another owner."""
    of_alice = ONCE if owner == ALICE else NEVER
    return max((of_alice if kind == OWNERS_ONLY else kind for kind in (NEVER, *kinds)), key=RANK.index)


def _asked_with(host: Path, picked: list[Input]) -> str:
    """What the host says with these inputs, checked against the oracle; where it is "never", it pins nobody."""
    with pytest.MonkeyPatch.context() as m:
        ownerkeys.reset()
        _certain()
        did = [do(host, m) for _kind, do in picked]
        got = _now()
        assert got.kind == _expected([kind for kind, _do in picked], ownerkeys._owner()), (got, picked)
        assert got.kind != NEVER or trust.load() == trust.UNPINNED
    for fd in (d for d in did if type(d) is int):  # a lock's
        os.close(fd)
    return got.kind


def _wipe(folder: Path) -> None:
    for path in folder.glob("*"):
        path.unlink()


@pytest.mark.parametrize("seed", range(6))
def test_never_only_if_every_input_is_certain(host: Path, seed: int) -> None:
    """Random combinations against an oracle that knows only what each input says."""
    rng, kinds = random.Random(seed), []
    for _ in range(120):
        picked = [rng.choice(rows) for rows in INPUTS if rng.random() < 0.1]
        rng.shuffle(picked)
        kinds.append(_asked_with(host, picked))
        _wipe(host)
        _wipe(joinfile.directory())
    assert min(kinds.count(kind) for kind in RANK) > 10
