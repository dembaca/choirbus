"""#1676: bridge.yml runs on every file the bridge's Go tests read.

bridge.yml is path filtered. A file outside services/bridge/ that a Go test reads (a shared
vector, an MCP fixture, the login service's rights for the bridge, docs/env-names.md, natsbus.py)
can break a bridge test, so a change to it has to start the workflow on that pull request, not
only in the nightly run on `dev`.

The Go sources are scanned as text for the two forms they use to reach out of the module: a string
literal that begins with `../`, and `filepath.Join("..", …)` over string literals. Each is resolved
from its file's directory; one that lands outside services/bridge/ must exist and be matched by a
glob of both `paths:` lists. A Join with a non-literal argument names the directory before it, and
every tracked file below that directory must be matched. KNOWN pins today's reads, so a scanner that
silently finds nothing fails too.

Run where the other script tests run: uv run --directory mcp pytest ../tests/hooks
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BRIDGE = "services/bridge"
WORKFLOW = ROOT / ".github" / "workflows" / "bridge.yml"

#: today's reads outside services/bridge/ and one Go file that makes each (#1676)
KNOWN = {
    "tests/vectors/links.json": "internal/linkguard/linkguard_test.go",
    "tests/vectors/permission-prompt.json": "internal/permission/contract_test.go",
    "tests/vectors/console-answer.json": "internal/mirror/answer_test.go",
    "tests/vectors/crown-handover.json": "internal/presence/crown_vectors_test.go",
    "tests/vectors": "internal/presence/crown_vectors_test.go",
    "tests/vectors/mentions.json": "internal/mirror/mirror_test.go",
    "tests/vectors/bus-words.json": "internal/mirror/answercard_test.go",
    "tests/vectors/foreign-ask.json": "internal/postlinks/request_test.go",
    "tests/vectors/status-records": "cmd/bridged/statusrecord_test.go",
    "mcp/tests/testdata/bridge_records": "internal/inbound/bridgerecords_test.go",
    "mcp/tests/testdata": "internal/records/records_test.go",  # the bridge-*.jws files
    "mcp/tests/testdata/release_record.txt": "internal/release/release_test.go",
    "mcp/tests/testdata/release_record_withdrawn.txt": "internal/release/release_test.go",
    "mcp/src/choirbus/natsbus.py": "internal/presence/crown_handover_test.go",
    "services/auth/internal/callout/testdata/bridge_rights.json": "internal/reader/permissions_test.go",
    "services/auth/nats-server.example.conf": "internal/reader/permissions_test.go",
    "docs/env-names.md": "internal/config/env_test.go",
}

_STRING = r'"((?:[^"\\\n]|\\.)*)"'
_UP_LITERAL = re.compile(r'"(\.\./[^"\\\n]*)"')
_JOIN = re.compile(r"filepath\.Join\(([^()]*)\)")


def _tracked(*patterns: str) -> list[str]:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", *patterns],
                         capture_output=True, text=True, check=True).stdout
    return [name for name in out.split("\0") if name]


def _paths_lists() -> dict[str, list[str]]:
    """The `paths:` list of each event under `on:`, read as text (no YAML library in the env)."""
    lists: dict[str, list[str]] = {}
    event = None
    current: list[str] | None = None
    in_on = False
    for line in WORKFLOW.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            in_on = line.startswith("on:")
            current = None
            continue
        if not in_on:
            continue
        if indent == 2:
            event, current = line.strip().rstrip(":"), None
        elif indent == 4 and line.strip() == "paths:":
            current = lists.setdefault(event or "?", [])
        elif current is not None and line.lstrip().startswith("- "):
            current.append(line.strip()[2:].strip().strip("'\""))
        elif indent <= 4:
            current = None
    return lists


def _glob_re(glob: str) -> re.Pattern[str]:
    """A GitHub Actions path filter: `**` crosses `/`, `*` does not."""
    out = ""
    for part in re.split(r"(\*\*|\*|\?)", glob):
        out += {"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part))
    return re.compile(out + r"\Z")


def _rel_out_of_bridge(go_file: str, rel: str) -> str | None:
    """The repo path `rel` names from `go_file`'s directory, or None when it stays in the module."""
    target = os.path.normpath(os.path.join(os.path.dirname(go_file), rel))
    return None if target == BRIDGE or target.startswith(BRIDGE + "/") else target


def _external_reads() -> dict[str, str]:
    """Every repo path outside services/bridge/ the bridge's Go sources name, with one file naming it."""
    found: dict[str, str] = {}
    for go_file in _tracked(f"{BRIDGE}/*.go"):
        text = (ROOT / go_file).read_text()
        rels = [m.group(1) for m in _UP_LITERAL.finditer(text)]
        for call in _JOIN.finditer(text):
            parts = []
            for arg in (a.strip() for a in call.group(1).split(",")):
                literal = re.fullmatch(_STRING, arg)
                if not literal:
                    break  # a variable part: what comes before it is a directory
                parts.append(literal.group(1))
            if parts and parts[0] == "..":
                rels.append("/".join(parts))
        for rel in rels:
            target = _rel_out_of_bridge(go_file, rel)
            if target is not None:
                found.setdefault(target.rstrip("/"), go_file.removeprefix(BRIDGE + "/"))
    return found


def test_the_push_and_the_pull_request_lists_are_the_same() -> None:
    lists = _paths_lists()
    assert set(lists) == {"push", "pull_request"}, lists
    assert lists["push"] == lists["pull_request"]
    assert "services/bridge/**" in lists["push"] and ".github/workflows/bridge.yml" in lists["push"]


def test_the_scan_finds_todays_reads() -> None:
    found = _external_reads()
    missing = sorted(set(KNOWN) - set(found))
    assert not missing, f"the scan no longer finds {missing}: update KNOWN or the scan"


def test_every_file_the_bridge_tests_read_starts_the_workflow() -> None:
    globs = [_glob_re(g) for g in _paths_lists()["pull_request"]]
    tracked = _tracked()
    uncovered = []
    for target, go_file in sorted(_external_reads().items()):
        below = [f for f in tracked if f.startswith(target + "/")]
        files = below if below else [target]
        assert below or target in tracked, f"{go_file} reads {target}, which is not a tracked file or directory"
        uncovered += [f"{f} (read by services/bridge/{go_file})"
                      for f in files if not any(g.match(f) for g in globs)]
    assert not uncovered, "bridge.yml's paths: lists miss " + ", ".join(uncovered)
