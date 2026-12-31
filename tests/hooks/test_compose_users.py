"""The lab's three services run as the person who seeds it (#1917).

On Linux a mounted file keeps its owner and mode, and `seed.sh` writes `secrets/` as 0600 of
the person's own user, which the images' own user (uid 65532) cannot read; Docker Desktop
hides that. `seed.sh` puts the ids into `.env`, `compose.yml` reads them as `DEV_RUN_AS` and
keeps the image's user when the line is absent, so a Mac and a stack seeded before the line
behave as before. The browser test's overlay, which did the same job for CI, is gone.
"""

from __future__ import annotations

import re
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


def test_seed_writes_the_ids_of_whoever_seeds() -> None:
    assert 'env_set DEV_RUN_AS "$(id -u):$(id -g)"' in SEED.read_text()


def test_no_key_or_seed_is_opened_to_others() -> None:
    text = SEED.read_text()
    assert "umask 077" in text
    opened = set(re.findall(r'chmod 0644 "\$SECRETS/([^"]+)"', text))
    # the realm (Keycloak reads it as its own user) and the CA certificate, which is public;
    # its key is ca-key.pem and stays 0600
    assert opened <= {"realm.json", "ca.pem"}, opened


def test_the_browser_overlay_is_gone() -> None:
    assert not (BROWSER / "compose.runner.yml").exists()
    for path in (BROWSER / "run.sh", BROWSER / "README.md", ROOT / "dev" / "compose" / "ci.sh",
                 ROOT / "dev" / "compose" / "README.md", COMPOSE):
        text = path.read_text()
        assert "BROWSER_RUN_AS" not in text, path
        assert "compose.runner.yml" not in text, path
