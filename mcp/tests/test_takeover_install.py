"""RT-6.2 step 9, #1333: the takeover of a predecessor's kept state stays within one Choirbus
installation. The marker names its installation (CB_INSTALL, a hash of the login's issuer and
client); a later start takes over only a marker of its own installation, also an unfinished
takeover (CB_TAKING). A marker without CB_INSTALL (before 0.131.0) or with two is never taken
over; without a known installation nothing is. A session that keeps its name across the update
keeps its state without a takeover, and its marker gets CB_INSTALL."""

from __future__ import annotations

import asyncio
import types
from pathlib import Path
from typing import Any

import pytest

from choirbus import asks, remind, session_file
from test_planb_piece14c import NAME, NAME_B, _harness, _restart

HOME = "work"
NAME_C = "c4e6g2j3" * 3 + "m"  # a third process's name
A = ("https://login.a.example/realms/choirbus", "choirbus-host")
B = ("https://login.b.example/realms/choirbus", "choirbus-host")


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CB_MM_BOT_USER_ID", raising=False)
    _harness(monkeypatch, tmp_path, "claude")
    d = session_file.state_dir()
    d.mkdir(parents=True)
    return d


def _at(monkeypatch: pytest.MonkeyPatch, install: tuple[str, str] | None) -> str:
    for var, value in zip(("CB_LOGIN_ISSUER", "CB_LOGIN_CLIENT_ID"), install or ("", ""), strict=True):
        monkeypatch.setenv(var, value)
    return session_file.install()


def _marker(state: Path, name: str) -> list[str]:
    return (state / f"copied-{name}.env").read_text().splitlines()


def _run_with_a_queued_ask(state: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """A session that latched `name` has an open ask and one queued behind it, then ends."""
    session_file.latch(name, HOME, "")
    asks.add(name, "n1:work:57", "alice", "", "Deploy A's thing", blocking=True)
    asks.enqueue(name, "alice", {"need": "A's queued ask", "context": "A only"})
    _restart(monkeypatch)


def test_the_install_is_a_hash_of_issuer_and_client(monkeypatch: pytest.MonkeyPatch) -> None:
    a = _at(monkeypatch, A)
    assert len(a) == 16 and a != _at(monkeypatch, B)
    assert _at(monkeypatch, (A[0] + "/", A[1])) == a  # a trailing slash is the same issuer
    assert _at(monkeypatch, (A[0], "")) == "" and _at(monkeypatch, None) == ""


def test_the_update_keeps_the_state_under_the_same_name_and_adds_the_install(
        state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 0.130.0 wrote the marker with the tie alone and kept its state under the name.
    (state / f"copied-{NAME}.env").write_text(f"CB_TIE={session_file.tie()}\n")
    (state / f"asks-{NAME}.env").write_text("asks of 0.130.0\n")
    mine = _at(monkeypatch, A)
    # The update keeps key and nonce, so the name: no takeover is needed.
    assert session_file.latch(NAME, HOME, "") == []
    assert (state / f"asks-{NAME}.env").read_text() == "asks of 0.130.0\n"
    assert _marker(state, NAME) == [f"CB_TIE={session_file.tie()}", f"CB_INSTALL={mine}"]
    assert session_file.state_key("") == NAME
    # Its next restart under a new name takes it over, within the installation.
    _restart(monkeypatch)
    assert "asks" in session_file.latch(NAME_B, HOME, "")
    assert (state / f"asks-{NAME_B}.env").read_text() == "asks of 0.130.0\n"


def test_a_restart_in_the_same_install_takes_the_state_over(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _at(monkeypatch, A)
    _run_with_a_queued_ask(state, monkeypatch, NAME)
    assert "asks" in session_file.latch(NAME_B, HOME, "")
    assert [e["need"] for e in asks.queued(NAME_B)] == ["A's queued ask"]


def test_a_queued_ask_of_another_install_is_never_posted(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit's case: the same session at A, then at B. Before #1333, B took A's asks over,
    found A's ask gone at B (so answered) and posted A's queued ask there."""
    _at(monkeypatch, A)
    _run_with_a_queued_ask(state, monkeypatch, NAME)
    mine = _at(monkeypatch, B)
    assert session_file.latch(NAME_B, HOME, "") == []
    assert asks.queued(NAME_B) == [] and asks.waiting(NAME_B) == []
    assert _marker(state, NAME_B) == [f"CB_TIE={session_file.tie()}", f"CB_INSTALL={mine}"]
    assert not any(ln.startswith("CB_TAKEN_BY=") for ln in _marker(state, NAME))  # A's stays A's
    posted: list[Any] = []

    async def advance(client: Any, key: str, answered: set[str]) -> None:
        posted.append(key)

    class Chat:  # B's chat, where A's post n1:work:57 does not exist
        async def reactions(self, pid: str) -> list[Any]:
            return []

        async def thread(self, root: str) -> Any:
            return types.SimpleNamespace(posts=[])

    monkeypatch.setattr(remind, "advance", advance)
    asyncio.run(remind._advance(Chat(), NAME_B))  # type: ignore[arg-type]
    assert posted == []
    # A's next start still finds its own state.
    _restart(monkeypatch)
    _at(monkeypatch, A)
    assert "asks" in session_file.latch(NAME_C, HOME, "")
    assert [e["need"] for e in asks.queued(NAME_C)] == ["A's queued ask"]


def test_a_marker_without_install_is_not_taken_over(state: Path, monkeypatch: pytest.MonkeyPatch,
                                                    caplog: pytest.LogCaptureFixture) -> None:
    (state / f"copied-{NAME}.env").write_text(f"CB_TIE={session_file.tie()}\n")  # 0.130.0's
    (state / f"asks-{NAME}.env").write_text("asks of 0.130.0\n")
    _at(monkeypatch, A)
    with caplog.at_level("INFO", logger="choirbus.session_file"):
        assert session_file.latch(NAME_B, HOME, "") == []
    assert not (state / f"asks-{NAME_B}.env").exists()
    assert "marker names another installation or none (#1333)" in caplog.text


def test_a_marker_naming_two_installs_is_not_taken_over(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = _at(monkeypatch, B), _at(monkeypatch, A)
    (state / f"copied-{NAME}.env").write_text(f"CB_TIE={session_file.tie()}\nCB_INSTALL={a}\nCB_INSTALL={b}\n")
    (state / f"asks-{NAME}.env").write_text("mixed asks\n")
    assert session_file.latch(NAME_B, HOME, "") == []
    assert not (state / f"asks-{NAME_B}.env").exists()


def test_without_a_known_install_nothing_is_taken_over(state: Path, monkeypatch: pytest.MonkeyPatch,
                                                       caplog: pytest.LogCaptureFixture) -> None:
    _at(monkeypatch, A)
    _run_with_a_queued_ask(state, monkeypatch, NAME)
    _at(monkeypatch, None)
    with caplog.at_level("INFO", logger="choirbus.session_file"):
        assert session_file.latch(NAME_B, HOME, "") == []
    assert asks.queued(NAME_B) == []
    assert _marker(state, NAME_B) == [f"CB_TIE={session_file.tie()}"]
    assert "neither is the installation (#1333)" in caplog.text


def test_an_unfinished_takeover_of_another_install_is_not_finished(state: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """NAME (A) began to take NAME_C (B) over and was killed: B's start then sees NAME as its
    predecessor's taker; A's start must not finish copying B's state, nor take NAME over."""
    tied = f"CB_TIE={session_file.tie()}"
    a, b = _at(monkeypatch, B), _at(monkeypatch, A)
    (state / f"copied-{NAME_C}.env").write_text(f"{tied}\nCB_INSTALL={a}\n")
    (state / f"asks-{NAME_C}.env").write_text("asks of B\n")
    (state / f"copied-{NAME}.env").write_text(f"{tied}\nCB_INSTALL={b}\nCB_TAKING={NAME_C}\n")
    assert session_file._finish(NAME, []) is False
    assert session_file.latch(NAME_B, HOME, "") == []
    assert not (state / f"asks-{NAME}.env").exists() and not (state / f"asks-{NAME_B}.env").exists()
    assert "CB_TAKEN_BY" not in (state / f"copied-{NAME_C}.env").read_text()
