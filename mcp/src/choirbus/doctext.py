"""The reader of a person's document, a process of its own (RT-6.23 step 5): the file's bytes on
stdin, one JSON object on stdout, `{"text": ..., "note": ...}` or `{"refused": why}`.

`documents.read` starts it as `python -I -m choirbus.doctext`, with an empty environment and
nothing of the server's: a hostile file that hangs the parser, fills the memory or breaks it ends
this process, never the agent's session. Its limits hold where the platform keeps them:

- memory: RLIMIT_AS on Linux; macOS refuses or ignores it, so a thread also ends the process once
  its resident memory passes the limit, on both (looked at 20 times a second, so a single large
  allocation may pass it for a moment);
- CPU seconds (RLIMIT_CPU) on both, so it ends even when the server died; the time as such is the
  server's to limit, which kills it;
- no file written (RLIMIT_FSIZE 0), no core dump.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Callable

from .docout import MEMORY_EXIT, TOO_LARGE, Full, Out, Refused

INPUT_MAX = 8 * 1024 * 1024  # files.DOCUMENT_MAX
MEMORY_MAX = 512 * 1024 * 1024
CPU_SEC = 20

Reader = Callable[[bytes, Out], None]


def _limit_process() -> None:
    try:
        import resource
    except ImportError:  # no POSIX: the server's time limit is what remains
        return
    for what, most in ((resource.RLIMIT_AS, MEMORY_MAX), (resource.RLIMIT_CPU, CPU_SEC),
                       (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(what, (most, most))
        except (ValueError, OSError):  # macOS takes no RLIMIT_AS: the thread below stands in
            pass
    threading.Thread(target=_watch_memory, daemon=True).start()


def _watch_memory() -> None:
    while _peak_memory() < MEMORY_MAX:
        time.sleep(0.05)
    os._exit(MEMORY_EXIT)


def _peak_memory() -> int:
    """The most resident memory this process has had, in bytes. Linux keeps `ru_maxrss` across an exec, so
    there it starts with the server's own peak, and a server once past the limit would read no document any
    more (#1483): VmHWM starts anew. Where that is not told, 0: RLIMIT_AS holds there."""
    if sys.platform == "linux":
        try:
            with open("/proc/self/status", "rb") as status:
                return next((int(line.split()[1]) * 1024 for line in status if line.startswith(b"VmHWM:")), 0)
        except OSError:
            return 0
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def _reader(data: bytes) -> Reader:
    """The reader by the content, never by the name."""
    if data.startswith(b"%PDF-"):
        from . import pdftext
        return pdftext.read
    from . import office
    return office.read


def answer(data: bytes) -> dict[str, str]:
    """The document's text, or why there is none. Never the parser's own words: they may quote
    the document."""
    out = Out()
    try:
        reader = _reader(data)
        _limit_process()  # after the parser's import, which may write its byte code
        reader(data, out)
    except Refused as exc:
        return {"refused": str(exc)}
    except Full:
        out.note(f"cut after {len(out.text)} characters" + (f", in {out.where}" if out.where else ""))
    except MemoryError:
        return {"refused": TOO_LARGE}
    except Exception as exc:  # noqa: BLE001 - a broken file breaks its parser in any way
        return {"refused": f"broken or not a valid file ({type(exc).__name__})"}
    return {"text": out.text, "note": out.summary}


def main() -> None:
    data = sys.stdin.buffer.read(INPUT_MAX + 1)
    got = answer(data) if len(data) <= INPUT_MAX else {"refused": "over 8 MB"}
    sys.stdout.write(json.dumps(got))


if __name__ == "__main__":
    main()
