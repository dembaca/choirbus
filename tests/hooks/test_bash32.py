"""The scripts of cli/ and hooks/ under bash 3.2, the bash macOS ships (#1705, RT-6.17).

The first tests read the scripts, so they hold on every runner; the others run them with
/bin/bash and only where that is 3.2 (a Mac)."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from hook_rig import ROOT

SCRIPTS = sorted([*ROOT.glob("cli/*.sh"), *ROOT.glob("hooks/*.sh")])
# With set -u, bash before 4.4 fails on an empty "${name[@]}". Written so without the guard
# ${name[@]+"${name[@]}"} are only these, never empty where they stand, each as often as named:
NEVER_EMPTY = {
    "choirbus-lib.sh": ["CB_ENV_NAMES",       # the fixed table of names
                        "args"],              # cb_bus: curl's own options come first
    "choirbus-post.sh": ["FILES"],            # the upload, inside (( ${#FILES[@]} ))
    "choirbus-sweep.sh": ["files", "files"],  # after (( ${#files[@]} )) || continue
}
EXPANDED = re.compile(r'(\$\{(\w+)(?:\[@\])?\+)?"\$\{(\w+)\[@\]\}"')
NEWER_THAN_32 = re.compile(
    r"\b(?:declare|local|typeset) -[a-z]*[Agn]|\b(?:mapfile|readarray|coproc)\b|\bwait -n\b|\[\[ -v |&>>|\|&"
    r"|\$\{\w+(?:\[[^]]*\])?(?:,|\^|@[A-Za-z]\})|\$\{?(?:EPOCHSECONDS|EPOCHREALTIME|BASHPID)\b|\bprintf [^|;]*%\(")


def code(path: Path) -> str:
    """The script without its comments: whole lines, and what follows two blanks and a #."""
    lines = (line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
    return "\n".join(re.sub(r"  +# .*$", "", line) for line in lines)


def unguarded(text: str) -> list[str]:
    return [m[3] for m in EXPANDED.finditer(text) if m[2] != m[3]]


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_a_script_keeps_to_bash_32(path: Path) -> None:
    text = code(path)
    assert not NEWER_THAN_32.findall(text)
    assert unguarded(text) == NEVER_EMPTY.get(path.name, []), "an empty list fails under set -u: ${x[@]+\"${x[@]}\"}"


def test_the_check_finds_what_failed() -> None:
    """What #1705 found, and the guarded form beside it."""
    assert unguarded('for f in "${FILES[@]}"; do') == ["FILES"]
    assert unguarded('for f in ${OTHER[@]+"${FILES[@]}"}; do') == ["FILES"]
    assert unguarded('for f in ${FILES[@]+"${FILES[@]}"} ${G+"${G[@]}"}; do') == []
    for line in ("declare -A SEEN=()", "local -n ref=x", "mapfile -t a", 'x="${y,,}"', "echo ${y^}", "a |& b"):
        assert NEWER_THAN_32.search(line), line
    for line in ("declare -a x=()", 'x="${y:-,}"', 'y="${x%,}"', "a || b", "a && b", "local g=1"):
        assert not NEWER_THAN_32.search(line), line


def _is_32() -> bool:
    try:
        said = subprocess.run(["/bin/bash", "--version"], capture_output=True, text=True, timeout=10).stdout
    except OSError:
        return False
    return "version 3.2" in said


on_a_mac = pytest.mark.skipif(not _is_32(), reason="/bin/bash is not 3.2 here")


@pytest.fixture
def path_32(tmp_path: Path) -> str:
    """A PATH on which `bash` is /bin/bash."""
    folder = tmp_path / "bash32"
    folder.mkdir()
    (folder / "bash").symlink_to("/bin/bash")
    return f"{folder}{os.pathsep}{os.environ['PATH']}"


@on_a_mac
def test_a_post_without_and_with_a_file(mm, run, path_32: str, tmp_path: Path) -> None:
    r = run("cli/choirbus-post.sh", "built it", PATH=path_32)
    assert r.code == 0 and "unbound" not in r.stderr, r.stderr
    assert json.loads(r.stdout)["message"] == "built it"
    r = run("cli/choirbus-post.sh", "--file", str(tmp_path / "none"), "built it", PATH=path_32)
    assert r.code == 2 and "no readable file" in r.stderr


@on_a_mac
def test_the_poll_prints_each_post_once(mm, run, path_32: str) -> None:
    mm.posts = [{"id": f"n1:home:{n}", "user_id": "o" * 26, "create_at": 1000 + n, "message": "x"} for n in (2, 1, 1)]
    r = run("cli/choirbus-poll.sh", "--once", "--since-ms", "1000", PATH=path_32)
    assert r.code == 0 and "invalid option" not in r.stderr, r.stderr
    assert [json.loads(x)["id"] for x in r.stdout.splitlines()] == ["n1:home:1", "n1:home:2"]


@on_a_mac
def test_the_sweep_without_a_state_folder(tmp_path: Path) -> None:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "none")}
    p = subprocess.run(["/bin/bash", str(ROOT / "cli/choirbus-sweep.sh")], env=env, capture_output=True,
                       text=True, timeout=60)
    assert p.returncode == 0 and "unbound" not in p.stderr, p.stderr
