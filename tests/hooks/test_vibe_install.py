"""scripts/vibe-plugin-install.sh: what it writes into a project, and what it leaves alone (#532).

`uv` is a stand-in here, so nothing is built and no Vibe is needed, which is why it runs in
`tests/hooks` with the checks CI makes; the install with the real `uv`, the real server and a real
Vibe is in [tests/vibe/test_vibe_e2e.py](../vibe/test_vibe_e2e.py).

    uv run --directory mcp pytest ../tests/hooks/test_vibe_install.py -q
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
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
