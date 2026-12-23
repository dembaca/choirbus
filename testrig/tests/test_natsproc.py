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
