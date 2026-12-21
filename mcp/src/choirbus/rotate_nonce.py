"""The proof that the person typed `/choirbus:join rotate` (RT-6.34 step 10): a one-time nonce.

The prompt hook (hooks/join-command.sh, cb_rotate_nonce in cli/choirbus-lib.sh) writes a random
nonce, 32 bytes as 64 hex, into this session's state file `rotate-nonce-<key>.env`, beside the
endpoint file and keyed as it is (session_file.keyed_path), 0600 and renamed into place, and sends
the same nonce in the body of `POST /v1/login/rotate`. The route takes the file once (`take`): it
is removed before it is compared, whether or not it matches, and one older than TTL_SEC counts as
none. Without a nonce that matches, nothing rotates.

Before it writes the nonce the hook checks that it runs as Claude Code's hook for a prompt the
person typed (cb_typed_by_person: the hook input's event and prompt, and a transcript that ends in the
assistant's closing words or the typed command, never in a running turn's tool call or result). The limit: together they stop an agent that calls
the route, the script or the hook in its turn (by mistake, or told to by a post). They do not stop
a process of the same user that forges the hook input and a transcript on purpose.
"""

from __future__ import annotations

import hmac
import os
import re
import time
from pathlib import Path

from . import session_file

PREFIX = "rotate-nonce"
# How long a written nonce stays good: the hook sends it at once, so two minutes is plenty.
TTL_SEC = 120
_NONCE_RE = re.compile(r"[0-9a-f]{64}")
# The person's line when no proof came: fixed, it never repeats a nonce. `{why}` is one of the
# reasons `take` gives.
REFUSED = ("Host key not rotated: only the person's own /choirbus:join rotate, typed in Claude Code, "
           "rotates it, and this call carried no proof of that ({why}). Type the command there.")


def path() -> Path:
    """This session's nonce file: rotate-nonce-sid-<key>.env or rotate-nonce-<key>.env."""
    return session_file.keyed_path(PREFIX)


def _remove(p: Path) -> None:
    try:
        p.unlink()
    except OSError:
        pass


def _read_once(p: Path) -> tuple[str, float] | None:
    """The stored nonce and when it was written, the file removed in any case; None without a
    regular file of this user closed to group and world (never through a link)."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        _remove(p)  # a link or something else in its place: gone too
        return None
    try:
        _remove(p)  # one use: gone before it is compared
        st = os.fstat(fd)
        if session_file.file_problem(st):
            return None
        return os.read(fd, 256).decode("ascii", "replace").strip(), st.st_mtime
    except OSError:
        return None
    finally:
        os.close(fd)


def take(given: object, now: float | None = None) -> str:
    """'' when `given` is this session's nonce, written at most TTL_SEC ago; else why not, as a
    few words without the nonce: `missing`, `wrong` or `expired`. The file is removed either way."""
    got = _read_once(path())
    if got is None or not _NONCE_RE.fullmatch(got[0]):
        return "missing"
    stored, at = got
    if not isinstance(given, str) or not hmac.compare_digest(given.encode(), stored.encode()):
        return "wrong"
    age = (time.time() if now is None else now) - at
    if not 0 <= age <= TTL_SEC:
        return "expired"
    return ""


def refusal(why: str) -> str:
    """The person's line for a rotation refused for `why` (one of `take`'s reasons)."""
    return REFUSED.format(why=why)
