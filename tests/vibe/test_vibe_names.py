"""The plugin keeps no file name of the probe skeleton it grew out of (#532).

The hooks were a probe first: probe-lib.sh, probe_json.py, probe-session-start.sh, probe-pre-agent.sh,
probe-statusline.sh and probe-pre-tool.sh, installed by scripts/vibe-probe-install.sh. They are
hook-lib.sh, hook_json.py, session-start.sh, pre-agent.sh, statusline.sh and pre-tool.sh now, and
scripts/vibe-plugin-install.sh copies them; a mention of an old one names a file no install has,
so a reader following it finds nothing. The rig in `dev/vibe/` keeps its own probe hooks: it runs
in a container against a scratch project and names none of the plugin's files.

    uv run --directory mcp pytest ../tests/vibe/test_vibe_names.py -q
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: Put together from their parts, so this file's own text holds none of the names it looks for.
STEM = "probe"
OLD = tuple(f"{STEM}{tail}" for tail in ("-session-start", "-pre-agent", "-statusline", "-pre-tool",
                                         "-lib", "_json")) + (f"vibe-{STEM}-install",)
#: The rig of dev/vibe/ has its own probe hooks, and a cache or a work note is no shipped file.
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache", ".ruff_cache",
             ".mypy_cache", "scratchpad"}
SKIP_FILES = {Path(__file__).resolve()}
SUFFIXES = {".sh", ".py", ".md", ".toml", ".json", ".ts", ".go", ".yaml", ".yml"}


def _shipped() -> list[Path]:
    """Every file of the repository a reader may follow a name from, dev/vibe/ left out."""
    found = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in SUFFIXES or path.resolve() in SKIP_FILES:
            continue
        relative = path.relative_to(ROOT)
        if SKIP_DIRS & set(relative.parts) or relative.parts[:2] == ("dev", "vibe"):
            continue
        found.append(path)
    return found


def test_no_file_of_the_probe_skeleton_is_named_any_more() -> None:
    """A rename that misses a mention leaves a broken path in a doc, a script or a test."""
    stale = []
    for path in _shipped():
        text = path.read_text(errors="ignore")
        stale += [f"{path.relative_to(ROOT)}: {name}" for name in OLD if name in text]
    assert stale == []


def test_the_scan_reads_the_files_it_must() -> None:
    """The guard's own floor: the hooks, the installer, the cli and the docs are in its reach."""
    seen = {str(path.relative_to(ROOT)) for path in _shipped()}
    assert {"vibe/hooks/hook-lib.sh", "vibe/hooks/hook_json.py", "vibe/hooks/pre-tool.sh",
            "vibe/ai.mistral.vibe/hooks.toml", "scripts/vibe-plugin-install.sh",
            "cli/choirbus-lib.sh", "docs/env-names.md"} <= seen
    assert not [p for p in seen if p.startswith("dev/vibe/")]
