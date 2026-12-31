"""The Vibe plugin's `last-end` file (vibe/hooks/turn_end.py): one per session, though two
sessions in one folder share $PLUGIN_DATA (#532). No Vibe and no bus is needed here.

    uv run --directory mcp pytest ../tests/hooks/test_vibe_last_end.py -q
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import time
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


def _plant(data: Path, rel: str, age: float | None) -> Path:
    p = data / rel
    p.write_text("1")
    if age is not None:
        os.utime(p, (age, age))
    return p


def test_sweep_removes_a_last_end_file_only_when_dead_and_untouched(tmp_path, monkeypatch):
    """Dead AND untouched for 30 days, not only dead: another container's process is not visible
    at all, so its pid reads dead and the age rule is what protects its file; a PermissionError
    from os.kill (visible, but another user's) means alive as well."""
    turn_end = _hook("turn_end")
    project = tmp_path / "project"
    project.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("PLUGIN_DATA", str(data))
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.setenv("CB_VIBE_PID", "4242")
    key = hashlib.sha1(os.path.realpath(project).encode()).hexdigest()[:16]
    old = time.time() - 31 * 86400
    dead_old = _plant(data, f"last-end-vibe-{key}-9999", old)
    dead_8days = _plant(data, f"last-end-vibe-{key}-9997", time.time() - 8 * 86400)
    dead_fresh = _plant(data, f"last-end-vibe-{key}-9998", None)
    live_old = _plant(data, f"last-end-vibe-{key}-4242", old)
    perm_old = _plant(data, f"last-end-vibe-{key}-7777", old)
    weird = _plant(data, "last-end-vibe-not-a-key-1", old)

    def fake_kill(pid: int, sig: int) -> None:
        if pid in (9999, 9998, 9997):
            raise ProcessLookupError(pid)
        if pid == 7777:
            raise PermissionError(pid)
        return None  # alive

    monkeypatch.setattr(os, "kill", fake_kill)
    turn_end.sweep_ended()
    assert not dead_old.exists()  # dead and 31 days untouched: gone
    assert dead_8days.exists()  # dead but only 8 days untouched: the 30-day rule keeps it
    assert dead_fresh.exists()  # dead but fresh: kept
    assert live_old.exists()  # alive: kept
    assert perm_old.exists()  # PermissionError means alive: kept
    assert weird.exists()  # a name that does not parse: left alone


def test_sweep_takes_turn_end_state_and_crash_tmp_by_age_alone(tmp_path, monkeypatch):
    """turn-end/<session>.json and a crash-left .tmp go by age alone (7 days for turn-end/, 30 for
    a last-end .tmp): a normal turn end removes its own already (Turn.over), so only broken-off
    turns leave one."""
    turn_end = _hook("turn_end")
    data = tmp_path / "data"
    (data / "turn-end").mkdir(parents=True)
    monkeypatch.setenv("PLUGIN_DATA", str(data))
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.setenv("CB_VIBE_PID", "4242")
    old = time.time() - 8 * 86400
    sess = "a" * 16
    old_json = _plant(data, f"turn-end/{sess}.json", old)
    fresh_json = _plant(data, f"turn-end/{'b' * 16}.json", None)
    old_turn_tmp = _plant(data, f"turn-end/{sess}.tmp", old)
    fresh_turn_tmp = _plant(data, f"turn-end/{'c' * 16}.tmp", None)
    old_last_tmp = _plant(data, f"last-end-vibe-{'d' * 16}-4242.tmp", time.time() - 31 * 86400)
    young_last_tmp = _plant(data, f"last-end-vibe-{'f' * 16}-4242.tmp", old)
    fresh_last_tmp = _plant(data, f"last-end-vibe-{'e' * 16}-4242.tmp", None)
    turn_end.sweep_ended()
    assert not old_json.exists() and not old_turn_tmp.exists() and not old_last_tmp.exists()
    assert young_last_tmp.exists()  # a last-end .tmp waits 30 days too
    assert fresh_json.exists() and fresh_turn_tmp.exists() and fresh_last_tmp.exists()


def test_sweep_never_disturbs_the_turn_end(tmp_path, monkeypatch):
    """Any OSError is swallowed, a file that vanishes meanwhile is fine, and links and folders are
    left alone — note_end still writes its own mark."""
    turn_end = _hook("turn_end")
    project = tmp_path / "project"
    project.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("PLUGIN_DATA", str(data))
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.setenv("CB_VIBE_PID", "4242")
    key = hashlib.sha1(os.path.realpath(project).encode()).hexdigest()[:16]
    old = time.time() - 31 * 86400
    folder = data / f"last-end-vibe-{key}-9999"
    folder.mkdir()
    os.utime(folder, (old, old))
    link = data / f"last-end-vibe-{key}-9998"
    link.symlink_to(folder)
    os.utime(link, (old, old), follow_symlinks=False)
    victim = _plant(data, f"last-end-vibe-{key}-9997", old)
    gone = _plant(data, f"last-end-vibe-{key}-9996", old)

    def fake_kill(pid: int, sig: int) -> None:
        raise ProcessLookupError(pid)

    monkeypatch.setattr(os, "kill", fake_kill)
    real_unlink = Path.unlink

    def fake_unlink(self: Path, *args, **kwargs):
        if self.name.endswith("-9997"):
            raise OSError("simulated failure")
        if self.name.endswith("-9996"):
            raise FileNotFoundError("vanished meanwhile")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fake_unlink)
    now = turn_end.note_end({"cwd": str(project)})
    assert (data / f"last-end-vibe-{key}-4242").read_text() == str(now)  # own mark written
    assert folder.is_dir() and link.is_symlink()  # links and folders left alone
    assert victim.exists() and gone.exists()  # OSError swallowed, a vanish is fine
