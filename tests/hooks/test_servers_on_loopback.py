"""Every server a test starts names 127.0.0.1 (#1377): a listener without a host is open on
every interface.

Python starts its nats-servers through `bus_testrig.natsproc`, which refuses at run time a
configuration that names anything else, so the check here is that nothing goes past it. The Go
tests run nats-server in their own process, and the smoke scripts and compose files publish
ports: those are read as text.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _tracked(*patterns: str) -> list[Path]:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", *patterns],
                         capture_output=True, text=True, check=True).stdout
    return [ROOT / name for name in out.split("\0") if name]


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


#: a process start whose program is a nats-server
_DIRECT = re.compile(r"(?:Popen|create_subprocess_exec|subprocess\.run|check_output)\(\s*\[?\s*"
                     r"(?:str\()?(?:(?:\w+\.)?(?:binary|NATS_SERVER|nats_server|server_bin)\b|"
                     r"""["'][^"'\n]*nats-server["'])""")


def test_python_tests_and_the_rig_start_nats_server_through_the_one_helper() -> None:
    files = _tracked("mcp/tests/*.py", "console/server/tests/*.py", "testrig/*.py", "tests/*.py")
    # tests/helm runs `nats-server -t`, which checks a configuration and listens nowhere
    skip = {"testrig/src/bus_testrig/natsproc.py", "tests/helm/test_chart.py", _rel(Path(__file__))}
    found = [_rel(f) for f in files if _rel(f) not in skip and _DIRECT.search(f.read_text())]
    assert len(files) > 100
    assert not found, f"start nats-server with bus_testrig.natsproc.popen: {found}"


def test_the_pattern_sees_a_direct_start() -> None:
    for start in ('subprocess.Popen([binary, "-c", conf])', "Popen(\n    [NATS_SERVER, '-c', c])",
                  'subprocess.Popen([self.binary, "-c", str(self.conf)],',
                  'create_subprocess_exec("nats-server", "-p", "1")'):
        assert _DIRECT.search(start), start


def _braces(text: str, start: int) -> str:
    depth = 1
    for i in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[start:i]
    return text[start:]


def test_the_go_tests_servers_name_loopback() -> None:
    options = re.compile(r"server\.Options\{")
    wrong, seen = [], 0
    for f in _tracked("*_test.go"):
        text = f.read_text()
        for m in options.finditer(text):
            body = _braces(text, m.end())
            if not body:
                continue
            seen += 1
            if 'Host: "127.0.0.1"' not in body:
                wrong.append(f"{_rel(f)}: server.Options without Host 127.0.0.1")
        # options read from a configuration: it names the host, or the test sets it
        if "ProcessConfigFile(" in text and not re.search(
                r'(host: 127\.0\.0\.1|listen: "127\.0\.0\.1:|Host, \w+\.Port = "127\.0\.0\.1")', text):
            wrong.append(f"{_rel(f)}: ProcessConfigFile without 127.0.0.1")
        for value in re.findall(r'(?m)^\s*(?:listen|host):\s*"?([^\s",}]+)', text):
            if not value.startswith("127.0.0.1"):
                wrong.append(f"{_rel(f)}: a configuration listens on {value}")
        for value in re.findall(r'net\.Listen(?:TCP)?\("tcp\d?",\s*"([^"]*)"', text):
            if not value.startswith(("127.0.0.1:", "[::1]:")):
                wrong.append(f"{_rel(f)}: net.Listen on {value!r}")
    assert seen > 20
    assert not wrong, wrong


def _published(compose: str) -> list[str]:
    """The entries of every `ports:` list of a compose file."""
    found: list[str] = []
    indent = None
    for line in compose.splitlines():
        body = line.split(" #")[0].rstrip()
        if not body.strip() or body.lstrip().startswith("#"):
            continue
        depth = len(body) - len(body.lstrip())
        if indent is not None and depth > indent and body.lstrip().startswith("- "):
            found.append(body.lstrip()[2:].strip().strip("\"'"))
            continue
        indent = None
        key, _, rest = body.strip().partition(":")
        if key == "ports":
            if rest.strip():
                found.append(rest.strip())  # an inline list: refused below unless loopback
            else:
                indent = depth
    return found


def test_compose_publishes_on_loopback_only() -> None:
    files = _tracked("*compose*.yml", "*compose*.yaml")
    ports = [(_rel(f), p) for f in files for p in _published(f.read_text())]
    assert len(ports) > 5
    assert not [(f, p) for f, p in ports if not p.startswith("127.0.0.1:")]


@pytest.mark.parametrize("script", ["deploy/helm/smoke.sh", "dev/compose/smoke.sh", "dev/compose/seed.sh",
                                    "dev/compose/opencode-469.sh"])
def test_the_smoke_scripts_publish_on_loopback_only(script: str) -> None:
    text = (ROOT / script).read_text().replace("\\\n", " ")
    for line in text.splitlines():
        if re.search(r"\bdocker (run|create)\b", line):
            for value in re.findall(r"\s(?:-p|--publish)[ =]+[\"']?([^\s\"']+)", line):
                assert value.startswith("127.0.0.1:"), line
        assert not re.search(r"--address[ =]+[\"']?0\.0\.0\.0|apiServerAddress", line), line
    # no nats-server of their own on the machine
    assert not re.search(r"(?m)^\s*nats-server\s", text)
