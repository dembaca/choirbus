"""What the console's browser test may print into a public job log (#1810): dev/compose/browser/logcheck.py
withholds a text with a secret in it, scrub.py takes the typed text and the addresses' queries out of an error,
and run.sh starts nowhere but on a GitHub runner. No stack, no browser."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from urllib.parse import quote

import pytest

BROWSER = Path(__file__).resolve().parents[2] / "dev" / "compose" / "browser"


def _module(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"browser_{name}", BROWSER / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


logcheck, scrub = _module("logcheck"), _module("scrub")

# Made up here, in the forms seed.sh makes; put together so that no scanner takes them for real ones.
PASSWORD = "Aa1-" + "0123456789abcdef" * 2
REALM_PASSWORD = "Aa1-" + "fedcba9876543210" * 2
TOKEN = "k3j9x7w5" * 3 + "q1"
SEED = "SU" + "AB2C3D4E5F6G7" * 4 + "XYZQ"
SIGNING = base64.b64encode(bytes(range(32))).decode()
PEM_LINE = base64.b64encode(bytes(range(48))).decode()

ORDINARY = """\
#12 [build 3/5] RUN go mod download
#12 sha256:4fa7c968ba93f1635670522dbb01a2c78150443e1385746924566079f36570ea DONE 0.0s
 Container choirbus-dev-mm-db-1  Healthy
2026-12-30 18:00:00,000 INFO  [org.keycloak.services] (main) KC-SERVICES0009: Added user 'admin' to realm 'master'
time=2026-12-30T18:00:00Z level=INFO msg="directory: home made" home=web-app owner=1b2c3d4e-0000-4000-8000-000000000001
[1] 2026/12/30 18:00:00 [INF] Server is ready
web-app: exited, exit code=1
INFO console: http://0.0.0.0:8747 ready; state: live
"""


@pytest.fixture
def compose(tmp_path: Path) -> Path:
    """The generated files of a seeded stack, with made-up values."""
    (tmp_path / ".env").write_text(
        f"DEV_PORT_MM=8065\nCOMPOSE_PROJECT_NAME=choirbus-dev\nCB_AUTH_BRIDGE_NKEY=U{'A' * 55}\n"
        f"DEV_KC_CAROL_PASSWORD={PASSWORD}\n")
    secrets = tmp_path / "secrets"
    (secrets / ".bin").mkdir(parents=True)
    (secrets / ".bin" / "nk").write_bytes(b"\x00\xff\xfe binary")
    (secrets / "profile").write_text("plain\n")
    (secrets / "ca.pem").write_text("-----BEGIN CERTIFICATE-----\nchoirbus-dev certificate\n")
    (secrets / "ca-key.pem").write_text(f"-----BEGIN PRIVATE KEY-----\n{PEM_LINE}\nAb=\n-----END PRIVATE KEY-----\n")
    (secrets / "mm-admin.token").write_text(TOKEN + "\n")
    (secrets / "bridge-mm.token").write_text("")
    (secrets / "ops-user.seed").write_text(SEED + "\n")
    (secrets / "bridge-signing.key").write_text(SIGNING + "\n")
    (secrets / "realm.json").write_text(json.dumps({"realm": "bus", "users": [
        {"username": "alice", "credentials": [{"type": "password", "value": REALM_PASSWORD}]}]}))
    return tmp_path


def _show(compose: Path, text: str, capsys: pytest.CaptureFixture[str], *more: str) -> tuple[int, str]:
    log = compose / "a.log"
    log.write_text(text)
    rc = logcheck.main([str(compose), "a log", str(log), *more])
    return rc, capsys.readouterr().out


def test_an_ordinary_log_is_shown(compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = _show(compose, ORDINARY, capsys)
    assert rc == 0, out
    assert "Server is ready" in out and "exit code=1" in out


def test_the_tail_is_shown_but_all_of_it_is_checked(compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = _show(compose, ORDINARY, capsys, "--tail", "1")
    assert (rc, "state: live" in out, "Server is ready" in out) == (0, True, False)
    rc, out = _show(compose, f"{PASSWORD}\n{ORDINARY}", capsys, "--tail", "1")
    assert (rc, "state: live" in out) == (logcheck.WITHHELD, False)


OWN = {"password": PASSWORD, "realm": REALM_PASSWORD, "token": TOKEN, "seed": SEED, "signing": SIGNING, "pem": PEM_LINE}
WRITTEN = {
    "whole": lambda s: s,
    "in a word": lambda s: f"xx{s}yy",
    "a part": lambda s: s[5:19],
    "coloured": lambda s: s[:9] + "\x1b[31m" + s[9:],
    "in an address": lambda s: quote(s, safe="").replace("-", "%2D"),
    "in json": lambda s: json.dumps(s).replace("/", "\\/").replace("=", "\\u003d"),
    "base64": lambda s: base64.b64encode(s.encode()).decode(),
    "base64 after a name": lambda s: base64.b64encode(b"carol:" + s.encode()).decode(),
    "base64 after a longer name": lambda s: base64.b64encode(b"admin:1" + s.encode()).decode(),
    "base64 after another": lambda s: base64.b64encode(b"admin:12" + s.encode()).decode(),
}


@pytest.mark.parametrize("written", WRITTEN)
@pytest.mark.parametrize("own", OWN)
def test_a_secret_of_the_stack_withholds_the_log(
        compose: Path, capsys: pytest.CaptureFixture[str], own: str, written: str) -> None:
    text = f"{ORDINARY}before {WRITTEN[written](OWN[own])} after\n"
    assert "a secret of this stack" in logcheck.found(text, logcheck.own_secrets(compose))
    rc, out = _show(compose, text, capsys)
    assert rc == logcheck.WITHHELD
    assert out.startswith("[a log: withheld") and len(out.splitlines()) == 1
    assert OWN[own][5:19] not in out and "before" not in out


FORMS = {
    "a JWT": "got eyJhbGciOiJSUzI1NiJ9.e30.c2ln",
    "an authorization header": "Authorization: Bearer abcdefgh.ijk",
    "a cookie header": "Set-Cookie: choirbus_session=abc; Path=/",
    "NATS credentials": "-----BEGIN NATS USER JWT-----",
    "an nkey seed": "seed SA" + "ABCDEFG234567" * 4,
    "a private key": "-----BEGIN EC PRIVATE KEY-----",
    "a login's code or state": "GET /callback?state=abcdefg1&code=1234567 303",
    "a device login's code": "open the page and enter BCDF-GHJK there",
    "a named secret": '{"password": "correct-horse"}',
    "a password in an address": "postgres://mmuser:pw@mm-db:5432/mattermost",
    "a word in the form of a Mattermost token": "id " + "ab3" * 8 + "xy",
    "a long random word": "session Zk3_pQ9-xYv7LmN2rTb8Wc",
    "a long hexadecimal word": "verifier " + "0a1b2c3d" * 4,
}


def test_each_form_has_its_example() -> None:
    assert set(FORMS) == set(logcheck.PATTERNS)


@pytest.mark.parametrize("kind", FORMS)
def test_a_secret_made_while_the_stack_runs_withholds_the_log(
        compose: Path, capsys: pytest.CaptureFixture[str], kind: str) -> None:
    rc, out = _show(compose, f"{ORDINARY}{FORMS[kind]}\n", capsys)
    assert rc == logcheck.WITHHELD and kind in out
    assert FORMS[kind] not in out


@pytest.mark.parametrize("escaped", ["?code%3Dabcdefgh", '"\\u0026code\\u003dabcdefgh"', "?user_code=ABCD-EFGH",
                                     "log in and type the code ABCD-EFGH shown here"])
def test_a_login_s_code_is_seen_through_its_escapes(compose: Path, escaped: str) -> None:
    assert "a login's code or state" in logcheck.found(escaped, logcheck.own_secrets(compose))


@pytest.mark.parametrize("text", [
    "in 2026-2027", "1b2c3d4e-0000-4000-8000-000000000001", "1B2C3D4E-ABCD-4000-8000-000000000001", "ABCDE-FGHIJ", "ABCD-EFG",
    "abcd-efgh", "browser-1798669753107"])
def test_a_word_that_only_resembles_a_device_code_is_shown(compose: Path, text: str) -> None:
    assert logcheck.found(text, logcheck.own_secrets(compose)) == []


def test_a_device_code_behind_a_written_line_end_is_found(compose: Path) -> None:
    assert logcheck.found(r"'your code:\nBCDF-GHJK\n'", logcheck.own_secrets(compose)) == ["a device login's code"]


def _no_env(d: Path) -> None:
    (d / ".env").unlink()


def _no_secrets(d: Path) -> None:
    (d / "secrets").rename(d / "gone")


def _short(d: Path) -> None:
    (d / ".env").write_text("DEV_KC_CAROL_PASSWORD=short\n")


def _broken(d: Path) -> None:
    (d / "secrets" / "realm.json").write_text("{")


def _binary(d: Path) -> None:
    (d / "secrets" / "new.key").write_bytes(b"\xff\xfe\x00")


@pytest.mark.parametrize("spoil", [_no_env, _no_secrets, _short, _broken, _binary])
def test_what_cannot_be_checked_is_withheld(compose: Path, capsys: pytest.CaptureFixture[str], spoil) -> None:
    spoil(compose)
    rc, out = _show(compose, ORDINARY, capsys)
    assert rc == logcheck.WITHHELD
    assert "Server is ready" not in out and "short\n" not in out


def test_a_log_that_is_not_utf_8_throughout_is_withheld(compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    log = compose / "log"
    log.write_bytes(ORDINARY.encode() + b"\xff\n")
    assert logcheck.main([str(compose), "a log", str(log)]) == logcheck.WITHHELD
    out = capsys.readouterr().out
    assert "UnicodeDecodeError" in out and "Server is ready" not in out


def test_a_missing_log_is_no_error(compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert logcheck.main([str(compose), "a log", str(compose / "none")]) == logcheck.WITHHELD
    assert "FileNotFoundError" in capsys.readouterr().out


def test_a_log_gives_the_runner_no_command(compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = _show(compose, "::error::made up\n", capsys)
    assert rc == 0 and "::" not in out


def test_every_secret_file_of_the_stack_is_compared(compose: Path) -> None:
    """A file seed.sh writes tomorrow counts as secret unless logcheck names it as open."""
    (compose / "secrets" / "somewhere").mkdir(parents=True)
    (compose / "secrets" / "somewhere" / "state").write_text("something-new-1\n")
    assert "something-new-1" in logcheck.own_secrets(compose)


def test_a_short_line_anywhere_withholds(
        compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (compose / "secrets" / "new.token").write_text("{\n")
    rc, out = _show(compose, ORDINARY, capsys)
    assert rc == logcheck.WITHHELD and "a secret is too short to look for" in out


def test_the_withheld_line_names_the_file_the_match_came_from(
        compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The place, never the value: two parts and the file name."""
    own = "alice-own-value"
    (compose / "secrets" / "mm-alice.token").write_text(own + "\n")
    rc, out = _show(compose, f"{ORDINARY}said {own} here\n", capsys)
    assert rc == logcheck.WITHHELD
    assert out == "[a log: withheld, it has a secret of this stack (secrets/mm-alice.token)]\n"
    assert own not in out


def test_a_path_of_other_characters_is_no_name(
        compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    private = compose / "secrets" / "a name with a space"
    private.mkdir()
    (private / "state").write_text("something-to-search-for\n")
    rc, out = _show(compose, f"{ORDINARY}said something-to-search-for here\n", capsys)
    assert rc == logcheck.WITHHELD and "(secrets/?/state)" in out
    assert "a name with a space" not in out


def test_the_first_match_in_the_text_is_the_one_named() -> None:
    """A shorter value further down must not stand for an earlier match: the place named is the first in the text.

    The values are handed over with the shorter one first, which is the order a reading by length alone would follow.
    """
    values = {"late-one": "secrets/aa-short.token", "early-value-of-the-stack": "secrets/zz-long.token"}
    text = "said early-value-of-the-stack first, late-one later\n"
    assert logcheck._place(text, values)[0] == "secrets/zz-long.token"


def test_the_withheld_line_names_the_row_it_stands_in(
        compose: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A row says where it stands in a line of its own; only such a line is read, and only its two forms."""
    own = "alice-own-value"
    (compose / "secrets" / "mm-alice.token").write_text(own + "\n")
    text = f"row 13 start\n   PASS something\nrow 13 412 s\nsaid {own} here\nrow 99 a word of its own\n"
    rc, out = _show(compose, text, capsys)
    assert rc == logcheck.WITHHELD and out.endswith("(secrets/mm-alice.token, row 13 412 s)]\n")
    assert "row 99" not in out and own not in out


# --- an error's text ---------------------------------------------------------------

def test_an_error_loses_what_was_typed_and_the_codes_of_addresses() -> None:
    error = ('Locator.fill: Timeout 30000ms exceeded.\nCall log:\n'
             f'  - fill("{PASSWORD}")\n  - navigated to "http://localhost:8747/callback?state=abcdefg1&code=1234567"\n'
             "  - waiting for http://127.0.0.1:8081/realms/bus/login-actions/authenticate#session_code=abcdefg\n")
    said = scrub.scrub(error)
    assert PASSWORD not in said and "code=" not in said and "abcdefg" not in said
    assert "http://localhost:8747/callback?…" in said and "Timeout 30000ms" in said


def test_a_place_is_an_address_without_its_query() -> None:
    assert scrub.place("http://u:p@localhost:8747/callback?code=1#x") == "http://localhost:8747/callback"


# --- the script ----------------------------------------------------------------------

def test_the_script_starts_only_on_a_github_runner() -> None:
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
    env["PATH"] = "/usr/bin:/bin"
    got = subprocess.run(["bash", str(BROWSER / "run.sh")], env=env, capture_output=True, text=True, timeout=30)
    assert (got.returncode, got.stdout) == (2, "")
    assert "only on a GitHub Actions runner" in got.stderr


def test_the_script_traces_nothing_and_shows_a_log_of_the_stack_only_when_checked() -> None:
    text = (BROWSER / "run.sh").read_text()
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if re.search(r"set -\w*x|xtrace|bash -\w*x", line)]
    raw = [line for line in code if re.search(r"(?<!-)\b(cat|tail|head|tee)\b", line)]
    assert len(raw) == 1 and '"$LOGS/install"' in raw[0]   # the tools' log, written before there is a secret


def test_no_other_pytest_run_collects_the_browser_test(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    got = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                          "-c", str(tmp_path / "pytest.ini"), "--rootdir", str(BROWSER.parent), str(BROWSER.parent)],
                         cwd=BROWSER.parent, capture_output=True, text=True, timeout=60)
    assert got.returncode == 5, got.stdout + got.stderr   # nothing collected, and no error
