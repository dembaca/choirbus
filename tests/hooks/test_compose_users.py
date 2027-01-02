"""The lab's three services run as the person who seeds it (#1917).

On Linux a mounted file keeps its owner and mode, and `seed.sh` writes `secrets/` as 0600 of
the person's own user, which the images' own user (uid 65532) cannot read; Docker Desktop
hides that. `seed.sh` puts the ids into `.env` on Linux only, and not as root, where it says
so in one line instead; `compose.yml` reads them as `DEV_RUN_AS` and keeps the image's user
when the line is absent, so a Mac and a stack seeded before the line behave as before. The
browser test's overlay, which did the same job for CI, is gone.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "dev" / "compose" / "compose.yml"
SEED = ROOT / "dev" / "compose" / "seed.sh"
BROWSER = ROOT / "dev" / "compose" / "browser"
THREE = ("authd", "bridge", "console")


def _service(text: str, name: str) -> str:
    """One service's block of compose.yml, up to the next service at that indent."""
    start = text.index(f"\n  {name}:\n")
    rest = text[start + 1:]
    end = re.search(r"\n  [a-z0-9_-]+:\n", rest[1:])
    return rest if end is None else rest[: end.start() + 1]


def test_the_bus_three_run_as_the_person_who_seeds_and_the_image_user_without_the_line() -> None:
    text = COMPOSE.read_text()
    for service in THREE:
        # the default is the image's own user: an .env from before the line, or a stack
        # between two seeds, runs as today and is not refused for an empty user
        assert 'user: "${DEV_RUN_AS:-65532:65532}"' in _service(text, service), service


def test_no_key_or_seed_is_opened_to_others() -> None:
    text = SEED.read_text()
    assert "umask 077" in text
    opened = set(re.findall(r'chmod 0644 "\$SECRETS/([^"]+)"', text))
    # the realm (Keycloak reads it as its own user) and the CA certificate, which is public;
    # its key is ca-key.pem and stays 0600
    assert opened <= {"realm.json", "ca.pem"}, opened


def _seeded(tmp_path: Path, *, system: str, uid: str, gid: str = "1000") -> tuple[str, str]:
    """`seed.sh`'s own choice of the line, without Docker: its `--down` way, which reaches it first.

    `uname` and `id` are stood in for, so that a Mac and a root are what this machine is not.
    """
    compose = tmp_path / "compose"
    compose.mkdir()
    (compose / "seed.sh").write_bytes(SEED.read_bytes())
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in (
        ("uname", f"#!/bin/sh\necho {system}\n"),
        ("id", f'#!/bin/sh\ncase "$1" in -u) echo {uid} ;; -g) echo {gid} ;; *) echo "uid={uid}";; esac\n'),
        ("docker", "#!/bin/sh\nexit 0\n"),
    ):
        path = stubs / name
        path.write_text(body)
        path.chmod(0o755)
    run = subprocess.run(["bash", str(compose / "seed.sh"), "--down"], capture_output=True, text=True,
                         timeout=120, check=False,
                         env={"PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path)})
    return (compose / ".env").read_text(), run.stderr


def test_on_linux_seed_writes_the_ids_of_whoever_seeds(tmp_path: Path) -> None:
    env, _ = _seeded(tmp_path, system="Linux", uid="1000", gid="1000")
    assert "DEV_RUN_AS=1000:1000" in env


def test_a_mac_gets_no_line_and_keeps_the_image_user(tmp_path: Path) -> None:
    env, said = _seeded(tmp_path, system="Darwin", uid="501", gid="20")
    assert "DEV_RUN_AS" not in env and "DEV_RUN_AS" not in said


def test_as_root_no_line_and_one_short_word_about_it(tmp_path: Path) -> None:
    env, said = _seeded(tmp_path, system="Linux", uid="0", gid="0")
    assert "DEV_RUN_AS" not in env
    lines = [line for line in said.splitlines() if "DEV_RUN_AS" in line]
    assert len(lines) == 1, said
    assert "root" in lines[0] and len(lines[0]) < 130, lines[0]


def test_the_browser_overlay_is_gone() -> None:
    assert not (BROWSER / "compose.runner.yml").exists()
    for path in (BROWSER / "run.sh", BROWSER / "README.md", ROOT / "dev" / "compose" / "ci.sh",
                 ROOT / "dev" / "compose" / "README.md", COMPOSE):
        text = path.read_text()
        assert "BROWSER_RUN_AS" not in text, path
        assert "compose.runner.yml" not in text, path
