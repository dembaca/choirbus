"""The state files of plan B piece 14c: the harness of a restart that takes the state over."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from choirbus import session_file


NAME = "a2c4e6g7" * 3 + "h"  # 25 base32 characters, as natsbus.agent_name makes them
NAME_B = "b3d5f7h2" * 3 + "k"  # the next process's name
TIES = {"claude": "CLAUDE_CODE_SESSION_ID", "opencode": "OPENCODE_SESSION_ID", "pi": "PI_SESSION_ID"}


def _harness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, sid: str = "s-1") -> None:
    for var in TIES.values():
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CB_WORKSPACE", str(tmp_path))
    if harness in TIES:
        monkeypatch.setenv(TIES[harness], sid)


def _restart(monkeypatch: pytest.MonkeyPatch, *, release: bool = True) -> None:
    """The process ends (its lock with it, unless `release` is False: it still runs) and a new
    one starts, with a new NATS name."""
    for fd in [*session_file._key_fds.values(), *([session_file._tie_fd] if session_file._tie_fd is not None else [])]:
        if release:
            os.close(fd)
    monkeypatch.setattr(session_file, "_key_fds", {})
    monkeypatch.setattr(session_file, "_tie_fd", None)
    monkeypatch.setattr(session_file, "_tie_refused", "")
    monkeypatch.setattr(session_file, "_claims", set())
    monkeypatch.setattr(session_file, "_stranded", [])
    monkeypatch.setattr(session_file, "_nats_name", None)
    monkeypatch.setattr(session_file, "_mirrors", {})
