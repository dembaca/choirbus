"""The reader-scoped digest of older_hosts.py (#566): an edit of anything a reader
reaches voids the older readers' proof, an edit elsewhere in the module does not.

What the walk does not follow, and so what does not move the digest: a name
looked up by string (`getattr(mod, "X")`, `globals()["X"]`), what a decorator or
a metaclass does beyond its own definition, a sibling's `from .x import *`, and
code outside the package (the standard library, nats).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import ModuleType

import pytest
from older_hosts import FETCH, OLDER_HOSTS, SRC, check_proven, older, reached, reader_digest, tag_source

READER = '''\
import re
from . import sib
from .sib import LIMIT

PAT = re.compile(r"[a-z]+")  # compiled at import time
MAX = 5
WIDTH = 8
UNUSED = 1


def reader(x):
    """Reads x."""
    return len(x) <= MAX and helper(x) and PAT.fullmatch(x) and len(x) <= LIMIT and sib.check(x)


def helper(x):
    return inner(x)


def inner(x):
    return len(x) < WIDTH


def late(x):
    from . import other
    return other.ok(x)


def elsewhere():
    return UNUSED
'''

SIB = '''\
LIMIT = 10
OTHER = 3


def check(x):
    return bool(x) and _deep(x)


def _deep(x):
    return x != "no"


def unrelated():
    return OTHER
'''

OTHER = '''\
def ok(x):
    return x == "ok"
'''


def _package(root: Path, **edits: tuple[str, str]) -> Path:
    """A package of three modules, with each edit (module: (old, new)) applied."""
    src = {"rd": READER, "sib": SIB, "other": OTHER}
    for module, (old, new) in edits.items():
        assert src[module].count(old) == 1, old
        src[module] = src[module].replace(old, new)
    for module, text in src.items():
        (root / f"{module}.py").write_text(text)
    return root


@pytest.mark.parametrize("module, old, new, moves", [
    # what a reader reaches: each edit moves the digest
    ("rd", "MAX = 5", "MAX = 6", True),  # a module-level constant it names
    ("rd", "len(x) < WIDTH", "len(x) <= WIDTH", True),  # a helper two calls away
    ("rd", "WIDTH = 8", "WIDTH = 9", True),  # a constant that helper names
    ("rd", 'r"[a-z]+"', 'r"[a-z0-9]+"', True),  # a regex compiled at import time
    ("sib", "LIMIT = 10", "LIMIT = 11", True),  # `from .sib import LIMIT`
    ("sib", 'x != "no"', 'x != "nope"', True),  # `sib.check`, and its helper in sib
    ("other", 'x == "ok"', 'x == "fine"', True),  # an import inside the function
    # what no reader reaches: the digest stays
    ("rd", "UNUSED = 1", "UNUSED = 2", False),
    ("rd", "    return UNUSED", "    return UNUSED + 1", False),
    ("sib", "OTHER = 3", "OTHER = 4", False),
    ("sib", "    return OTHER", "    return -OTHER", False),
    # words and layout: the digest stays
    ("rd", '"""Reads x."""', '"""Reads x, and says so."""', False),
    ("rd", "  # compiled at import time", "  # a comment that changed", False),
    ("rd", "\n\ndef helper(x):", "\n\n\n# moved down a line\ndef helper(x):", False),
])
def test_the_digest_moves_with_what_the_reader_reaches(tmp_path: Path, module: str, old: str, new: str,
                                                       moves: bool) -> None:
    readers = ("reader", "late")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    base = reader_digest(_package(tmp_path / "a"), "rd", readers)
    edited = reader_digest(_package(tmp_path / "b", **{module: (old, new)}), "rd", readers)
    assert (edited != base) is moves


def test_an_edit_of_a_reader_voids_the_proof(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard end to end: PROVEN made before a reader changed. A checkout
    without the tags then skips rather than standing in today's code, and the run
    with the tags names the new digest to prove; unchanged, the proof stands in
    (outside CI; in CI the missing tag fails, below)."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    key = "rd.py reader+late"
    proven = {key: reader_digest(_package(tmp_path / "a"), "rd", ("reader", "late"))}
    edited = _package(tmp_path / "b", rd=("len(x) < WIDTH", "len(x) <= WIDTH"))
    now = {key: reader_digest(edited, "rd", ("reader", "late"))}
    assert now != proven
    today = {"rd": ModuleType("rd")}
    monkeypatch.setenv("CI", "")
    with pytest.raises(pytest.skip.Exception, match="not in this checkout; the older readers' proof is out of date"):
        older("v0.0.0-no-such-tag", today, proven, lambda: now, monkeypatch, "tests/test_older_hosts.py")
    with pytest.raises(pytest.fail.Exception, match=f"set PROVEN to .*{now[key]}"):
        check_proven(True, lambda: now, proven)
    assert older("v0.0.0-no-such-tag", today, proven, lambda: dict(proven), monkeypatch,
                 "tests/test_older_hosts.py") == (today, False)
    check_proven(True, lambda: dict(proven), proven)


def test_a_missing_release_tag_fails_in_ci_and_names_the_fetch_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1897: in CI today's code never stands in for a missing tag, proof or not."""
    tag = "v0.0.0-no-such-tag"
    proven = {"rd": "x"}
    hint = f"release tag {tag} is not in this checkout.*`git fetch origin tag {tag} --no-tags`.*checks.yml"
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match=hint):
        older(tag, {"rd": ModuleType("rd")}, proven, lambda: dict(proven), monkeypatch, "tests/test_older_hosts.py")
    with pytest.raises(pytest.fail.Exception, match=hint):
        tag_source(tag, "natsbus")  # the rows that load a module themselves
    monkeypatch.setenv("CI", "false")
    assert tag_source(tag, "natsbus") is None


def test_a_module_a_fetched_tag_does_not_have_is_no_missing_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "")
    if tag_source(OLDER_HOSTS[0], "__init__") is None:
        pytest.skip(f"{OLDER_HOSTS[0]} is not in this checkout")
    monkeypatch.setenv("CI", "true")
    assert tag_source(OLDER_HOSTS[0], "no_such_module") is None


def _named_tags() -> set[str]:
    """The release tags the rows name: every string that is a tag, in the modules
    that use older_hosts. A record's `withdrawn=` names versions, not rows."""
    named: set[str] = set()
    for path in Path(__file__).parent.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name != "older_hosts.py" and "from older_hosts import" not in text:
            continue
        tree = ast.parse(text)
        withdrawn = {id(n) for kw in ast.walk(tree) if isinstance(kw, ast.keyword) and kw.arg == "withdrawn"
                     for n in ast.walk(kw.value)}
        named.update(n.value for n in ast.walk(tree)
                     if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in withdrawn
                     and re.fullmatch(r"v\d+\.\d+\.\d+", n.value))
    return named


def _fetched(line: str) -> set[str]:
    return set(re.findall(r"\btag (v[\d.]+)", line))


def _checks_jobs() -> dict[str, str]:
    """checks.yml's jobs, by name."""
    workflow = (Path(__file__).parents[2] / ".github" / "workflows" / "checks.yml").read_text(encoding="utf-8")
    parts = re.split(r"(?m)^  ([\w-]+):\n", workflow)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _console_tags() -> set[str]:
    """The release tags of console/server's rows: every string that is a tag in a
    function that loads a tag's code (_fleet_at) or asks for one (require_tag)."""
    named: set[str] = set()
    for path in (Path(__file__).parents[2] / "console" / "server" / "tests").glob("test_*.py"):
        for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                    isinstance(n, ast.Name) and n.id in ("_fleet_at", "require_tag") for n in ast.walk(fn)):
                named.update(n.value for n in ast.walk(fn)
                             if isinstance(n, ast.Constant) and isinstance(n.value, str)
                             and re.fullmatch(r"v\d+\.\d+\.\d+", n.value))
    return named


def test_the_console_job_fetches_every_tag_its_rows_name() -> None:
    """#1897: the console-server job of checks.yml fetches the tags of its rows."""
    named = _console_tags()
    assert named
    jobs = _checks_jobs()
    assert "console-server" in jobs, ("checks.yml has no job console-server: if the job that runs console/server's "
                                      "tests was renamed, rename it here too")
    fetched = set().union(*map(_fetched, re.findall(r"git fetch[^\n]*", jobs["console-server"])))
    line = f"git fetch --depth=1 origin {' '.join(f'tag {t}' for t in sorted(named))} --no-tags"
    assert named <= fetched, f"the console-server job of checks.yml lacks the fetch line `{line}`"


def test_ci_fetches_every_tag_the_rows_name() -> None:
    """#1897: each job that runs the MCP suite fetches what FETCH names, and that is
    every tag a row names."""
    jobs = {name: job for name, job in _checks_jobs().items()
            if re.search(r"--directory mcp [^\n]*pytest -q(?! \.\./)", job)}
    assert jobs
    for name, job in jobs.items():
        lines = re.findall(r"git fetch[^\n]*", job)
        assert [_fetched(line) for line in lines] == [_fetched(FETCH)], f"job {name} and FETCH differ"
    missing = sorted(_named_tags() - _fetched(FETCH), key=lambda t: tuple(map(int, t[1:].split("."))))
    assert not missing, f"rows name tags that FETCH and checks.yml do not fetch: {', '.join(missing)}"


def test_the_walk_reaches_what_it_names(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    got = reached(_package(tmp_path / "p"), "rd", ("reader", "late"))
    assert got == {("rd", "reader"), ("rd", "late"), ("rd", "helper"), ("rd", "inner"), ("rd", "PAT"),
                   ("rd", "MAX"), ("rd", "WIDTH"), ("sib", "LIMIT"), ("sib", "check"), ("sib", "_deep"),
                   ("other", "ok")}


def test_a_reader_that_is_not_defined_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    with pytest.raises(KeyError, match="rd.missing"):
        reader_digest(_package(tmp_path / "p"), "rd", ("missing",))


def test_the_bridge_signal_reader_reaches_its_sibling_s_bound() -> None:
    """In the package itself: decode_bridge_signal_pieces checks pieces against
    MAX_PIECE (natsbus's own since #831; planb.py's before), and the username prefix
    against BOT_PREFIX_RE; decode_bot_record reaches the regexes and helpers it
    checks with."""
    got = reached(SRC, "natsbus", ("decode_bridge_signal_pieces", "decode_bot_record"))
    assert {("natsbus", "MAX_PIECE"), ("natsbus", "BOT_PREFIX_RE"), ("natsbus", "_BRIDGE_KEYS"),
            ("natsbus", "USERNAME_RE"), ("natsbus", "_mm_id"), ("natsbus", "BOT_RE"),
            ("natsbus", "MessageError"), ("natsbus", "BotRecord")} <= got
