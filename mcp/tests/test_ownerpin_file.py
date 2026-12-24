"""A pin file under corral counts nothing where the process can write it or make itself able to
(RT-6.55 step 8, #1533). Made-up pins only."""
from __future__ import annotations

import errno
import os
import stat
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NoReturn

import pytest

from choirbus import ownerpin

LINE = ownerpin.encode(ownerpin.OwnerPin(
    "hu:made-up", "console.test", "https://console.test", (("ES256", b"\x02" * 33),)))


@pytest.fixture
def pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    folder = tmp_path / "kept"
    folder.mkdir(mode=0o700)
    path = folder / "owner.pin"
    path.write_text(LINE + "\n")
    path.chmod(0o600)
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    monkeypatch.setattr(ownerpin, "_cache", None)
    yield path
    folder.chmod(0o700)


def _given(path: Path) -> ownerpin.Given:
    return ownerpin.given({"CB_OWNER_PIN_FILE": str(path)})


@pytest.mark.parametrize(("file_mode", "folder_mode"),
                         [(0o600, 0o700), (0o400, 0o700), (0o600, 0o500), (0o400, 0o500)])
def test_a_file_the_process_owns_counts_nothing_in_any_mode(pin: Path, file_mode: int, folder_mode: int) -> None:
    pin.chmod(file_mode)
    pin.parent.chmod(folder_mode)
    got = _given(pin)
    assert got.pin is None and "can write" in got.problem


def _fails(code: int) -> Callable[..., NoReturn]:
    def change(*args: object, **kwargs: object) -> NoReturn:
        raise OSError(code, os.strerror(code))
    return change


def _sandbox_says(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    """What a read-only grant answers, for a test run outside one."""
    monkeypatch.setattr(os, "access", lambda *a, **k: False)
    monkeypatch.setattr(os, "chmod", _fails(code))
    monkeypatch.setattr(os, "chflags", _fails(code), raising=False)


@pytest.mark.parametrize("code", [errno.EPERM, errno.EROFS])
def test_a_file_granted_read_only_counts(pin: Path, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    with monkeypatch.context() as m:
        _sandbox_says(m, code)
        got = _given(pin)
    assert got.pin is not None and not got.problem


def test_a_probe_that_fails_otherwise_counts_nothing_and_says_why(pin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        _sandbox_says(m, errno.EIO)
        got = _given(pin)
    assert got.pin is None and "cannot be told" in got.problem and "EIO" in got.problem


@pytest.mark.skipif(sys.platform != "darwin", reason="the user-immutable flag is macOS's")
def test_a_uchg_file_and_folder_count_nothing(pin: Path) -> None:
    if sys.platform != "darwin":
        return
    try:
        os.chflags(pin, stat.UF_IMMUTABLE)
        os.chflags(pin.parent, stat.UF_IMMUTABLE)
        assert not os.access(pin, os.W_OK) and not os.access(pin.parent, os.W_OK)
        got = _given(pin)
    finally:
        os.chflags(pin.parent, 0)
        os.chflags(pin, 0)
    assert got.pin is None and "can write" in got.problem
