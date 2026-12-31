"""The Vibe plugin's `last-end` file (vibe/hooks/turn_end.py): one per session, though two
sessions in one folder share $PLUGIN_DATA (#532). No Vibe and no bus is needed here.

    uv run --directory mcp pytest ../tests/hooks/test_vibe_last_end.py -q
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _hook(name: str):
    """vibe/hooks/<name>.py as a module: the hook scripts run as they are, so nothing is packaged."""
    spec = importlib.util.spec_from_file_location(f"vibe_{name}", ROOT / "vibe/hooks" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_two_sessions_in_one_folder_keep_two_last_end_files(tmp_path, monkeypatch):
    """#532: the wake loop asks what came since this session's last end, and two sessions in one
    folder write into one $PLUGIN_DATA. Keyed on the folder and the Vibe process, as the
    server's own files are, each pass counts for its own session: the file of one session
    survives the other's turn end."""
    turn_end = _hook("turn_end")
    project = tmp_path / "project"
    project.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("PLUGIN_DATA", str(data))
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.delenv("CB_VIBE_PID", raising=False)
    key = hashlib.sha1(os.path.realpath(project).encode()).hexdigest()[:16]
    assert turn_end.last_end({"cwd": str(project)}).name == f"last-end-vibe-{key}-"
    monkeypatch.setenv("CB_VIBE_PID", "4242")
    first = turn_end.note_end({"cwd": str(project)})
    monkeypatch.setenv("CB_VIBE_PID", "5151")
    second = turn_end.note_end({"cwd": str(project)})
    one = data / f"last-end-vibe-{key}-4242"
    other = data / f"last-end-vibe-{key}-5151"
    assert one.read_text() == str(first) and other.read_text() == str(second)
    assert turn_end.last_end({"cwd": str(project)}).name == f"last-end-vibe-{key}-5151"
    assert not (data / "last-end").exists()
