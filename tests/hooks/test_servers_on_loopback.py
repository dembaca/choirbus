"""Every server a test starts names 127.0.0.1 (#1377): a listener without a host is open on
every interface.

Python starts its nats-servers through `bus_testrig.natsproc`, which refuses at run time a
configuration that names anything else, so the check here is that nothing goes past it. The Go
tests run nats-server in their own process, and the smoke scripts and compose files publish
ports: those are read as text.
"""

from __future__ import annotations

import itertools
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
    files = _tracked("mcp/tests/*.py", "console/server/tests/*.py", "testrig/*.py", "tests/*.py",
                     "experiments/*.py")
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


def _go_options(text: str) -> list[str]:
    """The bodies of the `server.Options{…}` literals (`natsserver.` too); not the empty
    ones a function signature shows."""
    bodies = (_braces(text, m.end()) for m in re.finditer(r"server\.Options\{", text))
    return [body for body in bodies if body]


#: options read from a configuration: it names the host, or the test sets it
_NAMED = re.compile(r'host: 127\.0\.0\.1|listen: "127\.0\.0\.1:|Host, \w+\.Port = "127\.0\.0\.1"')


def _go_wrong(text: str) -> list[str]:
    """What of one Go test file starts a listener that does not name loopback."""
    wrong = ["server.Options without Host 127.0.0.1"
             for body in _go_options(text) if 'Host: "127.0.0.1"' not in body]
    if "ProcessConfigFile(" in text and not _NAMED.search(text):
        wrong.append("ProcessConfigFile without 127.0.0.1")
    confs = re.findall(r'(?m)^\s*(?:listen|host):\s*"?([^\s",}]+)', text)
    wrong += [f"a configuration listens on {v}" for v in confs if not v.startswith("127.0.0.1")]
    direct = re.findall(r'net\.Listen(?:TCP)?\("tcp\d?",\s*"([^"]*)"', text)
    wrong += [f"net.Listen on {v!r}" for v in direct if not v.startswith(("127.0.0.1:", "[::1]:"))]
    return wrong


def test_the_go_tests_servers_name_loopback() -> None:
    texts = {_rel(f): f.read_text() for f in _tracked("*_test.go")}
    assert sum(len(_go_options(t)) for t in texts.values()) > 20
    wrong = [f"{name}: {what}" for name, text in texts.items() for what in _go_wrong(text)]
    assert not wrong, wrong


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _entries(key: str, below: list[str]) -> list[str]:
    """One `ports:` list: an inline value as it is (refused unless loopback), else the items."""
    inline = key.partition(":")[2].strip()
    if inline:
        return [inline]
    # YAML allows the items at the key's own indent.
    items = itertools.takewhile(
        lambda line: _indent(line) > _indent(key) or (_indent(line) == _indent(key) and line.lstrip().startswith("- ")),
        below)
    return [line.strip()[2:].strip().strip("\"'") for line in items if line.strip().startswith("- ")]


def _published(compose: str) -> list[str]:
    """The entries of every `ports:` list of a compose file."""
    bare = (line.split(" #")[0].rstrip() for line in compose.splitlines())
    lines = [line for line in bare if line.strip() and not line.lstrip().startswith("#")]
    return [entry for i, line in enumerate(lines) if line.strip().startswith("ports:")
            for entry in _entries(line, lines[i + 1:])]


def test_a_ports_list_at_the_keys_indent_is_read() -> None:
    compose = "  a:\n    ports:\n    - 0.0.0.0:1:1\n    - '127.0.0.1:2:2'\n    image: x\n"
    assert _published(compose) == ["0.0.0.0:1:1", "127.0.0.1:2:2"]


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
