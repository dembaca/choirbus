"""The plugin's hooks are all wired: what hooks.toml names runs, and hooks/ holds nothing dead (#532).

Vibe runs a hook from a command string alone, in the session's pinned copy of the plugin, and it
says nothing when the script a command names is missing or not executable: the plugin quietly does
half its work. The other direction matters as much: a script or a helper nothing names is dead
weight in every install, and no test can see it.

    uv run --directory mcp pytest ../tests/hooks/test_vibe_hooks_wired.py -q
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "vibe"
HOOKS = PLUGIN / "hooks"
MANIFEST = PLUGIN / "ai.mistral.vibe/hooks.toml"
#: The files a command names: `exec sh "$PLUGIN_ROOT/hooks/pre-tool.sh"`, read as the installer's
#: own check reads them (scripts/vibe-plugin-install.sh).
NAMED_FILE = re.compile(r"[$]PLUGIN_ROOT/([^\"]+)")


def commands() -> list[str]:
    """The command of every [[hooks]] entry of the plugin's manifest."""
    return [hook["command"] for hook in tomllib.loads(MANIFEST.read_text())["hooks"]]


def scripts() -> list[Path]:
    """The scripts and helpers of the hooks folder: the shell scripts and their Python."""
    return sorted(p for p in HOOKS.iterdir() if p.is_file() and p.suffix in (".sh", ".py"))


def test_every_hook_runs_a_script_that_is_there_and_executable() -> None:
    """A command names one file of hooks/, and Vibe can run it: the file exists and is +x."""
    for command in commands():
        named = NAMED_FILE.findall(command)
        assert named, command
        for name in named:
            path = PLUGIN / name
            assert path.is_file(), f"{name} is missing, named by {command}"
            assert path.stat().st_mode & 0o111, f"{name} is not executable, named by {command}"


def test_every_file_in_the_hooks_folder_is_wired() -> None:
    """Every script and helper is named by an entry, or run by one that is: nothing here is dead.

    `hook-lib.sh` is sourced and `hook_json.py` run by every hook; the Python behind a hook
    (`pre-agent.sh` runs `join.py`, `turn-end.sh` runs `turn_end.py`, and so on) is named in the
    script that runs it, so the file is reached from the entries step by step."""
    hooked = {Path(name).name for command in commands() for name in NAMED_FILE.findall(command)}
    reached, grew = set(hooked), True
    while grew:
        grew = False
        texts = [(HOOKS / name).read_text(errors="ignore") for name in reached]
        for path in scripts():
            if path.name not in reached and any(path.name in text for text in texts):
                reached.add(path.name)
                grew = True
    assert [p.name for p in scripts() if p.name not in reached] == []
