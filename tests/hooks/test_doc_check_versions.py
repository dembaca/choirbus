"""The versions scripts/doc-check.py holds against each other (#532): the Vibe plugin's own
`vibe/plugin.json` carries the release's number, beside the plugin, the MCP package and the chart,
so a bump that forgets one of them fails the check instead of shipping two numbers."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _doc_check():
    spec = importlib.util.spec_from_file_location("doc_check", ROOT / "scripts" / "doc-check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


doc_check = _doc_check()


def test_the_vibe_plugin_is_one_of_the_versions_checked() -> None:
    assert doc_check.VIBE_PLUGIN == ROOT / "vibe" / "plugin.json"
    assert doc_check.VIBE_PLUGIN.is_file()


def test_the_tree_carries_one_version() -> None:
    """The check itself, on the tree as it stands: no error names the Vibe plugin's file."""
    doc_check.errors.clear()
    doc_check.check_versions()
    named = [e for e in doc_check.errors if "vibe/plugin.json" in e[0]]
    assert named == [], named


def test_a_vibe_plugin_that_says_another_version_is_an_error(monkeypatch, tmp_path) -> None:
    """A copy with another number fails, naming that file: the comparison is real, not a
    constant that agrees with itself."""
    doc = json.loads(doc_check.VIBE_PLUGIN.read_text())
    doc["version"] = "9.9.9"
    plugin = tmp_path / "vibe-plugin.json"
    plugin.write_text(json.dumps(doc), encoding="utf-8")
    seen: list[tuple[object, object, str]] = []
    monkeypatch.setattr(doc_check, "VIBE_PLUGIN", plugin)
    monkeypatch.setattr(doc_check, "error", lambda path, line, msg: seen.append((path, line, msg)))
    doc_check.check_versions()
    assert any(str(path).endswith("vibe-plugin.json") and "9.9.9" in msg for path, _line, msg in seen), seen
