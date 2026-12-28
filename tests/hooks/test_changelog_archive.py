"""CHANGELOG.md keeps the entries from 0.100.0; CHANGELOG-archive.md holds the older ones (#1549).

doc-check reads the `Needs:` and `Withdrawn:` lines of both files; no entry is lost in the cut.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HEADING = re.compile(r"^## \[?(\d+\.\d+\.\d+)\]?\s*$", re.MULTILINE)


def _doc_check():
    spec = importlib.util.spec_from_file_location("doc_check_archive", ROOT / "scripts" / "doc-check.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


doc_check = _doc_check()


@pytest.fixture(autouse=True)
def _fresh_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doc_check, "errors", [])


def _versions(path: Path) -> list[tuple[int, ...]]:
    return [tuple(int(x) for x in v.split(".")) for v in HEADING.findall(path.read_text())]


def test_the_cut_loses_no_entry() -> None:
    newer = _versions(ROOT / "CHANGELOG.md")
    older = _versions(ROOT / "CHANGELOG-archive.md")
    assert min(newer) == (0, 100, 0)
    assert max(older) == (0, 99, 0)
    assert len(set(newer + older)) == len(newer) + len(older)


def test_the_shipped_files_pass_the_line_checks() -> None:
    doc_check.check_release_lines()
    assert doc_check.errors == []


def test_a_bad_line_in_the_archive_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## 0.100.0\n\nNeeds: 0.100.0 on the bridge.\n")
    (tmp_path / "CHANGELOG-archive.md").write_text(
        "# Changelog archive\n\n## 0.99.0\n\nNeeds: Not Lowercase Words.\nWithdrawn: v0.99.0\n"
    )
    monkeypatch.setattr(doc_check, "ROOT", tmp_path)
    monkeypatch.setattr(doc_check, "CHANGELOG", tmp_path / "CHANGELOG.md")
    monkeypatch.setattr(doc_check, "CHANGELOG_ARCHIVE", tmp_path / "CHANGELOG-archive.md")
    doc_check.check_release_lines()
    assert [(p, n) for p, n, _ in doc_check.errors] == [
        ("CHANGELOG-archive.md", 5),
        ("CHANGELOG-archive.md", 6),
    ]
