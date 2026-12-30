"""The one way the tests and the rig start a nats-server: it ends with the process that
started it, also after `kill -9` of that process (#1377), and it listens on 127.0.0.1 only.

macOS has no parent-death signal, and a `finally` does not run in a killed process. So every
server gets a watcher that reads a pipe whose write end only the starting process holds: the
kernel closes it however that process ends, and the watcher then kills the server.

`popen` runs this file as a launcher: it forks the watcher and execs nats-server, so the
`Popen` it returns is the server itself (its pid, its signals, its exit code, its output).
The watcher is the server's child, which makes the kill safe: it signals the pid only while
that pid is still its parent, so never a later process that got the same number.

Standard library only: mcp/tests and console/server/tests import it from `testrig/src`, and
the launcher runs it with `-I -S`.
"""

from __future__ import annotations

import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: how often the watcher looks whether its server is still there
_LOOK_SEC = 0.2
#: `start`: how often it takes new ports, and how long all its tries may last (#1846)
TRIES = 3
START_SEC = 20.0

_lock = threading.Lock()
#: the pipe of this process: never written, never closed
_pipe: tuple[int, int] | None = None

_KEY = re.compile(r"""(?<![\w.$-])["']?(listen|host|net|http|https)["']?[ \t]*[:=]?[ \t]*"""
                  r"""(?![{ \t])["']?([^\s"',{}]+)""", re.IGNORECASE)
_BLOCK = re.compile(r"(?<![\w.$-])(websocket|cluster|gateway|leafnodes?|mqtt)[ \t]*[:=]?\s*\{",
                    re.IGNORECASE)


def _block_body(text: str, start: int) -> str:
    """What stands between the brace before `start` and the one that closes it."""
    depth = 1
    for i in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[start:i]
    return text[start:]


def _loopback(value: str) -> bool:
    return value == "127.0.0.1" or value.startswith("127.0.0.1:")


def _names_loopback(section: str) -> bool:
    return any(k.lower() in ("listen", "host", "net") and _loopback(v)
               for k, v in _KEY.findall(section))


def not_loopback(conf: str) -> list[str]:
    """What of a nats-server configuration does not name 127.0.0.1: empty when all does.
    A listener without a host is open on every interface, so naming none counts."""
    text = re.sub(r"(?m)(^|\s)(#|//).*$", r"\1", conf)
    found = [f"{k}: {v}" for k, v in _KEY.findall(text) if not _loopback(v)]
    top = text
    for block in _BLOCK.finditer(text):
        body = _block_body(text, block.end())
        top = top.replace(body, "", 1)
        if not _names_loopback(body):
            found.append(f"{block.group(1)} block names no 127.0.0.1")
    if not _names_loopback(top):
        found.append("the client listener names no 127.0.0.1")
    return found


def _read_end() -> int:
    global _pipe
    with _lock:
        if _pipe is None:
            _pipe = os.pipe()  # not inheritable: only pass_fds hands the read end on
        return _pipe[0]


def popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
    """`subprocess.Popen([binary, "-c", conf], **kwargs)` for a nats-server that does not
    outlive this process. Refused when the configuration would listen beyond 127.0.0.1,
    and for any other arguments, since a flag could open a listener the file does not show."""
    if len(argv) != 3 or argv[1] != "-c":
        raise ValueError(f"a test server is started as [nats-server, -c, config]: {argv}")
    wrong = not_loopback(Path(argv[2]).read_text(encoding="utf-8"))
    if wrong:
        raise ValueError(f"a test server listens on 127.0.0.1 only: {', '.join(wrong)}")
    if shutil.which(argv[0]) is None:
        raise FileNotFoundError(f"no nats-server at {argv[0]}")
    fd = _read_end()
    kwargs["pass_fds"] = (*kwargs.get("pass_fds", ()), fd)
    return subprocess.Popen([sys.executable, "-I", "-S", __file__, str(fd), *argv], **kwargs)


class NotStarted(Exception):
    """A test's nats-server ended at its start or never listened; the text holds its last line."""


def free_ports(count: int) -> list[int]:
    """`count` different free ports: all are held until the last one is taken, since a port given back at
    once may be the next one handed out (#1846)."""
    held = [socket.socket() for _ in range(count)]
    try:
        for s in held:
            s.bind(("127.0.0.1", 0))
        return [int(s.getsockname()[1]) for s in held]
    finally:
        for s in held:
            s.close()


def _greets(port: int) -> bool:
    """Whether a nats-server answers there: it speaks first, `INFO {...}`."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as s:
            return s.recv(5) == b"INFO "
    except OSError:
        return False


def await_up(proc: subprocess.Popen[bytes], port: int, log: Path, end: float | None = None) -> None:
    """Until `proc` answers on `port`. NotStarted once it has ended, or at `end` (a time.monotonic(), else
    START_SEC from now); then it is killed. `log` is the file its output goes to."""
    end = time.monotonic() + START_SEC if end is None else end
    while proc.poll() is None:
        if _greets(port):
            return
        if time.monotonic() > end:
            proc.kill()
            proc.wait(10)
            raise NotStarted(f"nats-server did not listen in time: {_last_line(log)}")
        time.sleep(0.02)
    raise NotStarted(f"nats-server ended with {proc.returncode}: {_last_line(log)}")


def _last_line(log: Path) -> str:
    lines = log.read_text(encoding="utf-8", errors="replace").split("\n") if log.exists() else []
    return next((line.strip() for line in reversed(lines) if line.strip()), "it wrote nothing")


def start(binary: str, conf: Path, config: Callable[..., str],
          ports: int = 1) -> tuple[subprocess.Popen[bytes], list[int]]:
    """A nats-server that listens, and its ports. `config` gives the configuration for `ports` free ports,
    the client listener's first; it goes to `conf`, the server's output beside it (`.log`). A server that
    ends at its start, as when something took a port meanwhile, is tried again on new ones: TRIES times and
    START_SEC in all, then NotStarted."""
    end, log = time.monotonic() + START_SEC, conf.with_suffix(".log")
    for left in reversed(range(TRIES)):
        got = free_ports(ports)
        conf.write_text(config(*got), encoding="utf-8")
        with log.open("wb") as out:
            proc = popen([binary, "-c", str(conf)], stdout=out, stderr=subprocess.STDOUT)
        try:
            await_up(proc, got[0], log, end)
            return proc, got
        except NotStarted:
            if not left or time.monotonic() > end:
                raise
    raise AssertionError("TRIES is at least 1")


def _watch(fd: int, server: int) -> None:
    """Until `server` is gone: kill it once the pipe closes."""
    # A signal to the whole group must not end the watcher before its server ended.
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)
    # Not the server's output: a reader of it gets its end of file when the server exits.
    null = os.open(os.devnull, os.O_RDWR)
    for std in (0, 1, 2):
        os.dup2(null, std)
    while os.getppid() == server:
        if select.select([fd], [], [], _LOOK_SEC)[0] and not os.read(fd, 1):
            if os.getppid() == server:
                os.kill(server, signal.SIGKILL)
            return


def _launch(args: list[str]) -> None:
    fd, argv = int(args[0]), args[1:]
    server = os.getpid()
    if os.fork() == 0:
        try:
            _watch(fd, server)
        finally:
            os._exit(0)
    os.close(fd)
    os.execvp(argv[0], argv)


if __name__ == "__main__":
    _launch(sys.argv[1:])
