"""scripts/vibe-plugin-install.sh: what it writes into a project, and what it leaves alone (#532).

`uv` is a stand-in here, so nothing is built and no Vibe is needed, which is why it runs in
`tests/hooks` with the checks CI makes; the install with the real `uv`, the real server and a real
Vibe is in [tests/vibe/test_vibe_e2e.py](../vibe/test_vibe_e2e.py).

    uv run --directory mcp pytest ../tests/hooks/test_vibe_install.py -q
"""

from __future__ import annotations

import json
import os
import pty
import select
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
#: A folder name that is code to a shell which does not quote it.
AWKWARD = "it's a $(touch pwned) \"projéct\""
FAKE_UV = f"""\
#!/bin/sh
echo "$*" >> "$HOME/uv-calls"
[ ! -e "$HOME/uv-fails" ] || exit 1
mkdir -p "$UV_PROJECT_ENVIRONMENT/bin"
printf '#!/bin/sh\\nexec "{sys.executable}" "$@"\\n' > "$UV_PROJECT_ENVIRONMENT/bin/python"
chmod +x "$UV_PROJECT_ENVIRONMENT/bin/python"
"""


@dataclass
class Machine:
    top: Path

    def __post_init__(self) -> None:
        for name in ("home", "bin", AWKWARD):
            (self.top / name).mkdir()
        (self.top / "bin/uv").write_text(FAKE_UV)
        (self.top / "bin/uv").chmod(0o755)

    @property
    def project(self) -> Path:
        return self.top / AWKWARD

    @property
    def plugin(self) -> Path:
        return self.project / ".vibe/plugins/choirbus-vibe"

    def source(self) -> Path:
        """A copy of vibe/ to break."""
        return Path(shutil.copytree(ROOT / "vibe", self.top / "source"))

    def install(self, *args: str, workspace: Path | None = None, homes: str = "lab",
                settings: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = {"PATH": f"{self.top}/bin:{os.environ['PATH']}", "HOME": f"{self.top}/home", "LANG": "en_US.UTF-8",
               "TMPDIR": str(self.top), "CB_AGENT_HOMES": homes, **(settings or {})}
        return subprocess.run(
            [str(ROOT / "scripts/vibe-plugin-install.sh"), "--checkout", str(ROOT),
             "--workspace", str(workspace or self.project), *args],
            env=env, cwd=self.top, capture_output=True, text=True, timeout=60)

    def install_pty(self, answer: bytes = b"", *, early: bytes = b"",
                    settings: dict[str, str] | None = None,
                    workspace: Path | None = None) -> tuple[int, str, str]:
        """Install with stdin and stdout on one pseudo-terminal (#1904).

        `early` is typed when the build starts ("building the server's environment");
        `answer` is typed only once the question "[y/N]" appears, so an answer the parser
        flushed before the question cannot count. `workspace` overrides the project folder
        (a name with control characters, for the %q test). Returns (returncode, terminal
        text with CRLF normalized, stderr). The child is killed in `finally`, so a hang
        leaves nothing running (#1377).
        """
        env = {"PATH": f"{self.top}/bin:{os.environ['PATH']}", "HOME": f"{self.top}/home", "LANG": "en_US.UTF-8",
               "TMPDIR": str(self.top), "CB_AGENT_HOMES": "lab", **(settings or {})}
        master, slave = pty.openpty()
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                [str(ROOT / "scripts/vibe-plugin-install.sh"), "--checkout", str(ROOT),
                 "--workspace", str(workspace or self.project)],
                env=env, cwd=self.top, stdin=slave, stdout=slave, stderr=subprocess.PIPE)
            os.close(slave)
            slave = -1
            out = b""
            sent = not answer
            early_sent = not early
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], max(0.0, deadline - time.monotonic()))
                if not ready:
                    break
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break  # the child exited: EIO on Linux, EOF on macOS
                if not chunk:
                    break
                out += chunk
                if not early_sent and b"building the server's environment" in out:
                    try:
                        os.write(master, early)
                    except OSError:
                        pass  # the child already exited
                    early_sent = True
                if not sent and b"[y/N]" in out:
                    try:
                        os.write(master, answer)
                    except OSError:
                        pass  # the child already exited
                    sent = True
            proc.wait(timeout=10)
            err = proc.stderr.read().decode()
            return proc.returncode, out.decode().replace("\r\n", "\n"), err
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            os.close(master)
            if slave >= 0:
                os.close(slave)

    def server_env(self) -> dict[str, str]:
        env = json.loads((self.plugin / "mcp.json").read_text())["mcpServers"]["choirbus-vibe"]["env"]
        assert isinstance(env, dict)
        return env

    def files(self) -> dict[str, bytes]:
        """Everything under the project's .vibe, so a leftover shows too."""
        return {str(p.relative_to(self.project)): p.read_bytes() if p.is_file() else b""
                for p in (self.project / ".vibe").rglob("*")}


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path.resolve())


def test_it_installs_into_the_project_with_resolved_paths(machine: Machine) -> None:
    link = machine.top / "link"
    link.symlink_to(machine.project)
    got = machine.install(workspace=Path("link"))
    assert got.returncode == 0, got.stderr
    env = machine.server_env()
    assert env["CB_WORKSPACE"] == str(machine.project)
    assert env["CB_AGENT_BUS_ROOT"] == str(ROOT)
    assert "HOME" not in env
    assert (machine.plugin / "skills/choirbus/SKILL.md").is_file()
    assert not (machine.top / "home/.vibe").exists()
    assert "start a new session" in got.stdout


def test_the_environment_is_built_where_the_server_looks(machine: Machine) -> None:
    machine.install()
    assert "sync" in (machine.top / "home/uv-calls").read_text()
    assert (Path(machine.server_env()["UV_PROJECT_ENVIRONMENT"]) / "bin/python").is_file()


def test_paths_are_quoted_where_they_become_shell_code(machine: Machine) -> None:
    venv = machine.top / "home" / AWKWARD
    got = machine.install("--venv", str(venv))
    assert got.returncode == 0, got.stderr
    said = subprocess.run(["sh", "-c", '. "$1" && printf %s "$CB_PLUGIN_PYTHON"', "sh",
                           str(machine.plugin / "hooks/plugin-env.sh")], cwd=machine.top,
                          capture_output=True, text=True, check=True).stdout
    assert said == f"{venv}/bin/python"
    # The one copy of /choirbus-join's lines, run by the pre_agent hook (join.py)
    script = subprocess.run(["sh", "-c", '. "$1" && printf %s "$CB_LOGIN_SCRIPT"', "sh",
                             str(machine.plugin / "hooks/plugin-env.sh")], cwd=machine.top,
                            capture_output=True, text=True, check=True).stdout
    assert script == f"{ROOT}/cli/choirbus-login.sh"
    assert not list(machine.top.rglob("pwned"))


def test_settings_are_carried_as_they_are_and_printed(machine: Machine) -> None:
    settings = {"CB_AGENT_HOMES": "lab, guests", "CB_JOIN_URL": "https://console.invalid/join/lab?owner=alex",
                "CB_SETTINGS_URL": "https://console.invalid", "CB_SETTINGS_FINGERPRINT": " Not-Checked Here ",
                "CB_RESPONSIBLE_HUMAN": "alex", "CB_TRUSTED_HUMANS": "alex,sam", "CB_AGENT_LOBBY": "lobby",
                "CB_NATS_CA_FILE": "/ca.pem"}
    got = machine.install(settings=settings | {"CB_NATS_URL": "nats://secret.invalid", "CB_SOME_TOKEN": "hunter2"})
    env = machine.server_env()
    assert {name: env.get(name) for name in settings} == settings
    for name, value in env.items():
        assert f"  {name}={value}\n" in got.stdout
    assert not {"CB_NATS_URL", "CB_SOME_TOKEN"} & set(env)
    assert "not written: CB_NATS_URL, CB_SOME_TOKEN" in got.stdout
    assert "secret.invalid" not in got.stdout and "hunter2" not in got.stdout


#: A pin line as the console shows one: `cbpin1-` and base64url (ownerpin.py). The installer
#: writes it as it is and parses nothing, so the test's line need not be a real key list.
PIN = "cbpin1-Ab3-_the-owners-keys-that-answer-for-them"


def test_the_owner_pin_is_carried_and_never_printed(machine: Machine) -> None:
    """#532, RT-6.55: an installed copy carries the owner's fixed pin as the other settings, and
    no line of the run holds it: the name alone says it was written."""
    got = machine.install(settings={"CB_OWNER_PIN": PIN})
    assert got.returncode == 0, got.stderr
    assert machine.server_env()["CB_OWNER_PIN"] == PIN
    assert "  CB_OWNER_PIN=<set>\n" in got.stdout
    assert PIN not in got.stdout + got.stderr
    assert "not written" not in got.stdout  # it is written, not left out like an unknown name


def test_a_setting_that_is_not_set_is_not_written(machine: Machine) -> None:
    machine.install()
    assert {n for n in machine.server_env() if n.startswith("CB_")} == {
        "CB_AGENT_BUS_ROOT", "CB_WORKSPACE", "CB_CHANNEL_PUSH", "CB_AGENT_HOMES"}


@pytest.mark.parametrize("homes", ["", " "])
def test_it_stops_without_a_home(machine: Machine, homes: str) -> None:
    got = machine.install(homes=homes)
    assert got.returncode == 1
    assert "CB_AGENT_HOMES is not set" in got.stderr
    assert not (machine.project / ".vibe").exists()


@pytest.mark.parametrize("human", [{}, {"CB_RESPONSIBLE_HUMAN": " "}])
def test_a_join_url_needs_the_person_named_beside_it(machine: Machine, human: dict[str, str]) -> None:
    got = machine.install(settings={"CB_JOIN_URL": "https://console.invalid/join/lab?owner=alex", **human})
    assert got.returncode == 1
    assert "pass through the model" in got.stderr
    assert "export CB_RESPONSIBLE_HUMAN=" in got.stderr
    assert "alex" not in got.stdout + got.stderr  # the URL's word is never offered as the person's own
    assert not (machine.project / ".vibe").exists()


JOIN_URL = "https://Console.INVALID/join/lab?owner=Alex"


def test_a_terminal_asks_and_a_typed_yes_writes_the_urls_owner(machine: Machine) -> None:
    code, term, err = machine.install_pty(b"y\n", settings={"CB_JOIN_URL": JOIN_URL})
    assert code == 0, err + term
    env = machine.server_env()
    assert env["CB_RESPONSIBLE_HUMAN"] == "Alex"  # exactly as the URL has it
    assert env["CB_JOIN_URL"] == JOIN_URL
    # the console's address is shown too, lowercased as joinfile.parse_url reads it
    assert "This join goes to https://console.invalid and names Alex as the owner" in term
    assert "Is that you? [y/N]" in term


@pytest.mark.parametrize("answer", [b"n\n", b"\n", b"\x04"])  # no, empty line, ctrl-D: all default to no
def test_a_terminal_no_or_eof_writes_nothing(machine: Machine, answer: bytes) -> None:
    code, term, err = machine.install_pty(answer, settings={"CB_JOIN_URL": JOIN_URL})
    assert code == 1
    assert "Is that you? [y/N]" in term  # the question was asked and not answered yes
    assert "export CB_RESPONSIBLE_HUMAN=" in err  # the way to set it yourself is named
    assert not (machine.project / ".vibe").exists()  # a no leaves the project untouched


@pytest.mark.parametrize("url, reason, forbidden", [
    ("https://console.invalid/join/lab?owner=al%20ex", "the owner is a login username", ["al ex", "al%20ex"]),
    ("https://console.invalid/join/lab?owner=alex&owner=sam", "?owner=<username> alone", ["alex", "sam"]),
    ("https://console.invalid/join/lab?owner=al%01ex", "the owner is a login username", ["al\x01ex"]),
])
def test_a_refused_url_shows_the_reason_never_the_value(
        machine: Machine, url: str, reason: str, forbidden: list[str]) -> None:
    code, term, err = machine.install_pty(b"", settings={"CB_JOIN_URL": url})
    assert code == 1
    assert reason in err
    assert not (machine.project / ".vibe").exists()
    shown = term + err
    assert url not in shown
    for value in forbidden:
        assert value not in shown


def test_a_hand_set_name_is_not_asked(machine: Machine) -> None:
    code, term, err = machine.install_pty(b"", settings={"CB_JOIN_URL": JOIN_URL, "CB_RESPONSIBLE_HUMAN": "sam"})
    assert code == 0, err + term
    assert "Is that you?" not in term
    assert machine.server_env()["CB_RESPONSIBLE_HUMAN"] == "sam"


def test_a_terminal_url_without_owner_stops_as_before(machine: Machine) -> None:
    code, term, err = machine.install_pty(b"", early=b"y\n",
                                         settings={"CB_JOIN_URL": "https://console.invalid/join/lab"})
    assert code == 1
    assert "pass through the model" in err  # the usual text; no name to confirm, no question
    assert "Is that you?" not in term
    assert not (machine.project / ".vibe").exists()


def test_an_answer_typed_before_the_question_does_not_count(machine: Machine) -> None:
    # a y typed during the build is flushed before the question (#1904 review), so only the
    # answer given after it counts
    code, term, err = machine.install_pty(b"n\n", early=b"y\n", settings={"CB_JOIN_URL": JOIN_URL})
    assert code == 1
    assert "Is that you? [y/N]" in term  # the question was asked after the flush
    assert not (machine.project / ".vibe").exists()  # the early y did not install


@pytest.mark.parametrize("answer, installs", [
    (b"y\n", True), (b"Y\n", True), (b"yes\n", True), (b"YES\n", True),
    (b" y\n", False), (b"y \n", False), (b"ja\n", False), (b"yn\n", False),
])
def test_only_a_typed_yes_installs(machine: Machine, answer: bytes, installs: bool) -> None:
    code, term, err = machine.install_pty(answer, settings={"CB_JOIN_URL": JOIN_URL})
    assert (code == 0) == installs, err + term
    assert "Is that you? [y/N]" in term
    if installs:
        assert machine.server_env()["CB_RESPONSIBLE_HUMAN"] == "Alex"
    else:
        assert not (machine.project / ".vibe").exists()


def test_the_question_escapes_a_control_character_folder_name(machine: Machine) -> None:
    """%q holds (#1904 review): a folder name with ESC and CR must not reach the terminal
    raw — with %s put back this test goes red, which is what pins the escaping."""
    ws = machine.top / "bad\x1b[2K\rname"
    ws.mkdir()
    code, term, err = machine.install_pty(b"n\n", workspace=ws, settings={"CB_JOIN_URL": JOIN_URL})
    assert code == 1
    assert "Is that you? [y/N]" in term  # the question was asked, in the escaped folder
    assert "\x1b" not in term and "\r" not in term  # no raw escape or carriage return reaches the terminal
    assert not (ws / ".vibe").exists()
#: `CORRAL_SANDBOX` set: the sandbox's `$HOME` is not the person's, so a venv built there is
#: invisible to a Vibe outside the sandbox (README, *Under corral*).
CORRAL = {"CORRAL_SANDBOX": "1"}


def test_under_corral_it_stops_before_anything_is_written(machine: Machine) -> None:
    """#532: the corral note came after the install; the run stops before the first write now."""
    got = machine.install(settings=CORRAL)
    assert got.returncode == 1
    assert "runs under corral" in got.stderr
    assert "--venv" in got.stderr
    assert "Nothing was installed." in got.stderr
    assert not (machine.project / ".vibe").exists()
    assert not (machine.top / "home/uv-calls").exists()


def test_under_corral_a_named_environment_installs_and_keeps_the_note(machine: Machine) -> None:
    venv = machine.project / "mcp/.venv"
    got = machine.install("--venv", str(venv), settings=CORRAL)
    assert got.returncode == 0, got.stderr
    assert machine.server_env()["UV_PROJECT_ENVIRONMENT"] == str(venv)
    assert "ran under corral" in got.stdout


def test_a_flag_sets_no_setting(machine: Machine) -> None:
    got = machine.install("--agent-homes", "lab")
    assert got.returncode == 2 and "unknown option" in got.stderr


BREAKS: dict[str, Callable[[Path], object]] = {
    "no plugin.json": lambda s: (s / "plugin.json").unlink(),
    "bad mcp.json": lambda s: (s / "mcp.json").write_text("{"),
    "a hook's script is missing": lambda s: (s / "hooks/pre-tool.sh").unlink(),
    "a hook's script is no shell": lambda s: (s / "hooks/pre-tool.sh").write_text("if\n"),
    "no skill": lambda s: shutil.rmtree(s / "skills/choirbus"),
}


@pytest.mark.parametrize("name", BREAKS)
def test_a_broken_source_keeps_the_old_install(machine: Machine, name: str) -> None:
    source = machine.source()
    assert machine.install(homes="old").returncode == 0
    before = machine.files()
    BREAKS[name](source)
    got = machine.install("--source", str(source), homes="new")
    assert got.returncode == 1, got.stdout
    assert machine.files() == before


def test_a_failed_build_keeps_the_old_install(machine: Machine) -> None:
    machine.install(homes="old")
    before = machine.files()
    (machine.top / "home/uv-fails").touch()
    assert machine.install(homes="new").returncode == 1
    assert machine.files() == before


def test_a_second_install_replaces_the_first(machine: Machine) -> None:
    machine.install(homes="old")
    (machine.plugin / "gone.txt").touch()
    assert machine.install(homes="new").returncode == 0
    assert machine.server_env()["CB_AGENT_HOMES"] == "new"
    assert [p.name for p in (machine.project / ".vibe").rglob("*") if p.name == "gone.txt"] == []
    assert [p.name for p in (machine.project / ".vibe").iterdir()] == ["plugins"]


def test_it_never_installs_for_the_whole_user(machine: Machine) -> None:
    home = machine.top / "home"
    got = machine.install(workspace=home)
    assert got.returncode == 1 and "home directory" in got.stderr
    (home / ".vibe").mkdir()
    (machine.project / ".vibe").symlink_to(home / ".vibe")
    got = machine.install()
    assert got.returncode == 1 and "symlink" in got.stderr
    assert not list((home / ".vibe").rglob("choirbus-vibe"))
