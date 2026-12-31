"""The plugin keeps no file name of the probe skeleton it grew out of (#532).

The hooks were a probe first: probe-lib.sh, probe_json.py, probe-session-start.sh, probe-pre-agent.sh,
probe-statusline.sh and probe-pre-tool.sh, installed by scripts/vibe-probe-install.sh, and their
Python was named in probe-env.sh. They are hook-lib.sh, hook_json.py, session-start.sh, pre-agent.sh,
statusline.sh and pre-tool.sh now, and scripts/vibe-plugin-install.sh copies them and writes
hooks/plugin-env.sh; a mention of an old one names a file no install has, so a reader following it
finds nothing. The rig in `dev/vibe/` keeps its own probe hooks: it runs in a container against a
scratch project and names none of the plugin's files.

The walk is `git ls-files`: what a clone holds, and all it holds. A scratch file of the working
tree, another worktree's leftovers, a cache or a work note is not shipped, and neither is
CHANGELOG.md — the entries of other changes say what a release changed, and a stale name quoted in
one of them is no path of the plugin's.

    uv run --directory mcp pytest ../tests/hooks/test_vibe_names.py -q
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: Put together from their parts, so this file's own text holds none of the names it looks for.
STEM = "probe"
OLD = tuple(f"{STEM}{tail}" for tail in ("-session-start", "-pre-agent", "-statusline", "-pre-tool",
                                        "-lib", "_json", "-env", "-parent")) + (f"vibe-{STEM}-install",)
#: A cache or a work note is no shipped file; the release notes of other changes are no reader's path.
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache", ".ruff_cache",
             ".mypy_cache", "scratchpad"}
SKIP_FILES = {Path(__file__).resolve(), (ROOT / "CHANGELOG.md").resolve()}
SKIP_TREES = {("dev", "vibe")}
SUFFIXES = {".sh", ".py", ".md", ".toml", ".json", ".ts", ".go", ".yaml", ".yml"}


def tracked() -> list[str]:
    """The files a clone holds, as `git ls-files` lists them: nothing untracked, nothing ignored."""
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True,
                            capture_output=True).stdout.decode()
    return [name for name in listed.split("\0") if name]


def shipped() -> list[Path]:
    """Every tracked file a reader may follow a name from, dev/vibe/ and the CHANGELOG left out."""
    found = []
    for name in tracked():
        path = ROOT / name
        if path.suffix not in SUFFIXES or not path.is_file() or path.resolve() in SKIP_FILES:
            continue
        relative = path.relative_to(ROOT)
        if SKIP_DIRS & set(relative.parts) or tuple(relative.parts[:2]) in SKIP_TREES:
            continue
        found.append(path)
    return found


def stale_names() -> list[str]:
    """The old names the walk finds, `file: name` each: what the guard over the shipped files reports."""
    return [f"{path.relative_to(ROOT)}: {name}"
            for path in shipped() for name in OLD if name in path.read_text(errors="ignore")]


def test_no_file_of_the_probe_skeleton_is_named_any_more() -> None:
    """A rename that misses a mention leaves a broken path in a doc, a script or a test."""
    assert stale_names() == []


def test_the_scan_reads_the_files_it_must() -> None:
    """The guard's own floor: the hooks, the installer, the cli and the docs are in its reach."""
    seen = {str(path.relative_to(ROOT)) for path in shipped()}
    assert {"vibe/hooks/hook-lib.sh", "vibe/hooks/hook_json.py", "vibe/hooks/pre-tool.sh",
            "vibe/ai.mistral.vibe/hooks.toml", "scripts/vibe-plugin-install.sh",
            "cli/choirbus-lib.sh", "docs/env-names.md"} <= seen
    assert not [p for p in seen if p.startswith("dev/vibe/")]
    assert "CHANGELOG.md" not in seen


def test_a_file_the_tree_does_not_track_is_not_read() -> None:
    """#532 review: a leftover of the working tree, an old name in it, turns nothing red.

    The tree may hold another worktree's file, a scratch note or a cache; `git ls-files` names none
    of them, so an old name in one of them says nothing about the plugin that ships. The file is the
    test's own and goes again, whatever the assertions do.
    """
    stray = ROOT / f"zz-untracked-{os.getpid()}.md"
    stray.write_text(f"A note of my own: {OLD[0]}.sh, {len(OLD)} names.\n")
    try:
        assert str(stray.relative_to(ROOT)) not in {str(p.relative_to(ROOT)) for p in shipped()}
        assert stale_names() == []
    finally:
        stray.unlink()
