"""A test's nats-server ends with the test process, also after `kill -9` of it (#1377)."""

from __future__ import annotations

import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bus_testrig import natsproc

SRC = Path(natsproc.__file__).resolve().parents[1]
REAL = os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server")

#: stands in for nats-server, so the tests run without one: listens on the config's port
FAKE = """#!{python}
import re, socket, sys, time
conf = open(sys.argv[2]).read()
s = socket.socket()
s.bind(("127.0.0.1", int(re.search(r"port: (\\d+)", conf).group(1))))
s.listen()
time.sleep(120)
"""

#: the test process that gets killed: it starts a server and waits
HOLDER = """
import sys, time
from bus_testrig import natsproc
proc = natsproc.popen([sys.argv[1], "-c", sys.argv[2]])
print(proc.pid, flush=True)
time.sleep(120)
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _listens(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _until(pred, what: str, sec: float = 10.0) -> None:
    end = time.monotonic() + sec
    while not pred():
        assert time.monotonic() < end, what
        time.sleep(0.05)


def _fake(tmp_path: Path) -> str:
    binary = tmp_path / "nats-server-fake"
    binary.write_text(FAKE.format(python=sys.executable))
    binary.chmod(0o700)
    return str(binary)


def _conf(tmp_path: Path, port: int) -> Path:
    conf = tmp_path / "nats.conf"
    conf.write_text(f"port: {port}\nhost: 127.0.0.1\n")
    return conf


@pytest.fixture(params=["fake", "nats-server"])
def binary(request, tmp_path: Path) -> str:
    if request.param == "fake":
        return _fake(tmp_path)
    if not REAL:
        pytest.skip("no nats-server: set CB_NATS_SERVER or put it on PATH")
    return REAL


@pytest.mark.parametrize("stopped", [False, True], ids=["running", "stopped"])
def test_no_server_is_left_after_kill_9_of_its_process(binary, tmp_path, stopped) -> None:
    port = _free_port()
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, binary, str(_conf(tmp_path, port))],
        env=dict(os.environ, PYTHONPATH=str(SRC)), stdout=subprocess.PIPE, text=True)
    server = 0
    try:
        assert holder.stdout is not None
        assert select.select([holder.stdout], [], [], 20)[0], "the holder printed no pid"
        server = int(holder.stdout.readline())
        _until(lambda: _listens(port), "the server never listened")
        if stopped:
            os.kill(server, signal.SIGSTOP)  # a hung server (`NatsServer.hang`)
        holder.kill()
        holder.wait(10)
        _until(lambda: not _exists(server), f"the server {server} outlived its test process")
        assert not _listens(port)
    finally:
        holder.kill()
        holder.wait(10)
        if server and _listens(port):  # still ours: it holds our port
            os.kill(server, signal.SIGKILL)


def test_a_stopped_server_takes_its_watcher_along(binary, tmp_path) -> None:
    """The `Popen` is the server itself, and after its end nothing is left that holds what
    it got: the pipe below ends only once the server and its watcher are both gone."""
    port = _free_port()
    end, held = os.pipe()
    proc = natsproc.popen([binary, "-c", str(_conf(tmp_path, port))], pass_fds=(held,))
    try:
        os.close(held)
        _until(lambda: _listens(port), "the server never listened")
        proc.terminate()
        proc.wait(10)
        assert select.select([end], [], [], 10)[0], "the watcher stayed after its server"
        assert os.read(end, 1) == b""
    finally:
        proc.kill()
        proc.wait(10)
        os.close(end)


@pytest.mark.parametrize("conf", [
    "port: 4222\n",
    "listen: 4222\n",
    "listen: 0.0.0.0:4222\n",
    'listen: "*:4222"\n',
    "port: 4222\nhost: 0.0.0.0\n",
    "port: 4222\n# host: 127.0.0.1\n",
    "listen: 127.0.0.1:4222\nhttp_port: 8222\nhttp: 0.0.0.0:8222\n",
    "listen: 127.0.0.1:4222\nwebsocket { port: 8080\n no_tls: true }\n",
    "listen: 127.0.0.1:4222\ncluster {\n listen: 0.0.0.0:6222 }\n",
    "websocket { port: 8080\n host: 127.0.0.1 }\n",
])
def test_a_config_that_listens_beyond_loopback_is_refused(tmp_path, conf) -> None:
    path = tmp_path / "nats.conf"
    path.write_text(conf)
    with pytest.raises(ValueError, match="127.0.0.1"):
        natsproc.popen([_fake(tmp_path), "-c", str(path)])


@pytest.mark.parametrize("conf", [
    "port: 4222\nhost: 127.0.0.1\n",
    'listen: "127.0.0.1:-1"\nwebsocket { listen: "127.0.0.1:-1", no_tls: true }\n',
    'port: 1\nhost: 127.0.0.1\nwebsocket { port: 2\n host: 127.0.0.1\n tls { cert_file: "c" } }\n'
    'accounts { BUS { users: [ { nkey: "U", permissions: { publish: { allow: ["a"] } } } ] } }\n',
])
def test_a_loopback_config_passes(conf) -> None:
    assert natsproc.not_loopback(conf) == []


def test_other_arguments_and_a_missing_binary_are_refused(tmp_path) -> None:
    conf = str(_conf(tmp_path, 4222))
    with pytest.raises(ValueError):
        natsproc.popen([_fake(tmp_path), "-p", "4222"])
    with pytest.raises(FileNotFoundError):
        natsproc.popen([str(tmp_path / "none"), "-c", conf])


#: a server that ends at its start as long as `.fails` holds a number above 0, else greets like nats-server
FLAKY = """#!{python}
import pathlib, re, socket, sys
conf = pathlib.Path(sys.argv[2])
left = conf.with_suffix(".fails")
n = int(left.read_text())
if n:
    left.write_text(str(n - 1))
    sys.exit("[FTL] address already in use")
s = socket.socket()
s.bind(("127.0.0.1", int(re.search(r"port: (\\d+)", conf.read_text()).group(1))))
s.listen()
while True:
    s.accept()[0].sendall({greeting!r})
"""


def _flaky(tmp_path: Path, fails: int, greeting: bytes = b"INFO {}\r\n") -> str:
    path = tmp_path / "flaky-nats-server"
    path.write_text(FLAKY.format(python=sys.executable, greeting=greeting))
    path.chmod(0o755)
    (tmp_path / "nats.fails").write_text(str(fails))
    return str(path)


def _start(binary: str, tmp_path: Path, tried: list[int]) -> tuple[subprocess.Popen[bytes], list[int]]:
    def config(port: int, second: int) -> str:
        tried.append(port)
        assert port != second
        return f"port: {port}\nhost: 127.0.0.1\n"

    return natsproc.start(binary, tmp_path / "nats.conf", config, ports=2)


def test_a_server_that_ends_at_its_start_is_tried_on_new_ports(tmp_path) -> None:
    tried: list[int] = []
    proc, (port, _) = _start(_flaky(tmp_path, 2), tmp_path, tried)
    try:
        assert len(tried) == 3 and port == tried[-1] and _listens(port)
    finally:
        proc.kill()
        proc.wait(10)


def test_a_server_that_never_starts_fails_soon_with_its_last_line(tmp_path) -> None:
    """#1846: a rig that asked a dead server on and on held the whole suite up."""
    tried: list[int] = []
    begun = time.monotonic()
    with pytest.raises(natsproc.NotStarted, match="address already in use"):
        _start(_flaky(tmp_path, 99), tmp_path, tried)
    assert len(tried) == natsproc.TRIES and time.monotonic() - begun < natsproc.START_SEC / 2


def test_a_server_that_does_not_greet_is_ended_at_the_bound(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(natsproc, "START_SEC", 1.0)
    tried: list[int] = []
    with pytest.raises(natsproc.NotStarted, match="in time"):
        _start(_flaky(tmp_path, 0, b"HELLO\r\n"), tmp_path, tried)
    assert len(tried) == 1 and not _listens(tried[0])


def test_the_free_ports_differ() -> None:
    assert all(len(set(natsproc.free_ports(2))) == 2 for _ in range(200))
