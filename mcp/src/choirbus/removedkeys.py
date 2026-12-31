"""What `bus_info.trust.keys` says of the passkeys the owner removed (#1768, RT-6.55 step 11): the start of the
credential id, the day, and which signed settings stopped counting because that passkey had signed them.

Display only: no rule asks it. A removed key's public key is gone, so the signature of a record by it cannot be checked
any more; what says that the owner signed it is the subject it came on, which only their own login may publish to. Per
person, kind and home the newest record is noted (`saw`), whether the host took it or not: a setting stopped counting
where that one is by a removed key and had not ended by itself before. No label: the key list record names none for a
removed key."""
from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import pinning, signedobj

SETTINGS = {"chat-approvals": "signed approvals", "foreign-requests": "foreign requests", "follow": "follow",
            "pattern": "pattern", "mandate": "mandate"}
SEEN_MAX = 256   # settings noted, of all people together; the oldest record goes first
SHOWN_MAX = 8    # removed keys shown, the newest first


@dataclass(frozen=True)
class _Seen:
    iat: int
    key: str
    until: int
    says: bool  # False: the record itself ends its setting (_says)


_lock = threading.Lock()
_newest: dict[tuple[str, str, str], _Seen] = {}  # (signer, kind, home or "") -> the newest record


def _says(kind: str, o: Mapping[str, Any]) -> bool:
    """Whether a record gives its setting a value: a follow that names nobody and a mandate that names no home end it."""
    if kind == "follow":
        return bool(o["persons"]) or o["owner"] == "any"
    return kind != "mandate" or bool(o["coordinator"])


def reset() -> None:
    with _lock:
        _newest.clear()


def saw(raw: bytes, *, sender: str, now: float | None = None) -> None:
    """A record of the trust carrier (natsbus._take_trust_object), on the subject of `sender`. Never raises for one
    that is none of these."""
    try:
        c = pinning.parse_envelope(raw)
    except signedobj.SignedObjectError:
        return
    o = c.obj
    if c.kind not in SETTINGS or o["signer"] != sender or o["iat"] > (time.time() if now is None else now) + signedobj.SKEW_SEC:
        return
    at = (sender, c.kind, o.get("home", ""))
    seen = _Seen(o["iat"], o["signer_key"], o["until"], _says(c.kind, o))
    with _lock:
        held = _newest.get(at)
        if held is not None and (held.iat, not held.says) >= (seen.iat, not seen.says):  # of one second the end wins, else the first stays
            return
        _newest[at] = seen
        while len(_newest) > SEEN_MAX:
            del _newest[min(_newest, key=lambda k: _newest[k].iat)]


def shown(owner: str, removed: Mapping[str, int]) -> list[dict[str, Any]]:
    """`removed`: credential id -> when, from the owner's key list record."""
    with _lock:
        mine = [(kind, s) for (signer, kind, _home), s in _newest.items() if signer == owner]
    out = []
    for cred, at in sorted(removed.items(), key=lambda kv: (-kv[1], kv[0]))[:SHOWN_MAX]:
        ended = {kind for kind, s in mine if s.key == cred and s.says and s.until > at}
        out.append({"id": cred[:8], "removed": time.strftime("%Y-%m-%d", time.gmtime(at)),
                    "stopped_counting": [name for kind, name in SETTINGS.items() if kind in ended]})
    return out
