"""A process group whose leader exits first: forks a child that ignores SIGTERM and outlives it,
prints the child's pid, exits. The child ends by itself after 60 s at the latest."""

from __future__ import annotations

import os
import signal
import time

ready_r, ready_w = os.pipe()
child = os.fork()
if child == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)        # holds no pipe of the test open
    os.write(ready_w, b"x")         # SIGTERM is ignored from here on
    time.sleep(60)
    os._exit(0)
os.close(ready_w)
os.read(ready_r, 1)
print(child, flush=True)
os._exit(0)
