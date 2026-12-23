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
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

#: how often the watcher looks whether its server is still there
_LOOK_SEC = 0.2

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
