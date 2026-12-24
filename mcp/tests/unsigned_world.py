"""A host as RT-6.64's tests need it (#1494): a real login store and a real answer to "was a key ever pinned", alice's
session in projekt-x, and her two settings as unsigned and as signed envelopes."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from test_everpinned import AT, HERE, _certain, _restart as _new_process, _says
from test_ownerkeys import _entry, _rec, make_host
from test_ownerkeys_login import ALICE
from test_pinning import DAY, NOW, ORIGIN, OWN, RP, Dev, _times

from choirbus import approvallevel, everpinned, follow, foreignrecord, keystore, natsbus, ownerkeys, pinning, signedobj, trust, unsigned

HOME = "projekt-x"
BOB = "bob"          # the owner of the home, whose agent holds the crown
FRIEND, STRANGER = "ann", "mallory"
KEYS = (RP, ORIGIN)
ENTRY = keystore.unsigned_requests_entry(*HERE, ALICE)
SIGNED_ENTRY = keystore.foreign_requests_entry(*HERE, ALICE)
Setting = foreignrecord.Setting


def begin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host with nothing on it, where every input to `never` is certain; the clock stands at AT."""
    folder = make_host(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerkeys.time, "time", lambda: float(AT))
    monkeypatch.setattr(everpinned, "LOCK_SEC", 0.0)
    _certain()
    foreignrecord.reset()
    approvallevel.reset()
    approvallevel.bind(lambda: HOME)
    return folder


# --- the records -----------------------------------------------------------------------------------------------

def follow_obj(at: int = 0, **kw: Any) -> dict[str, Any]:
    """"Accept tasks from" bob's coordinator, made `at` seconds after NOW."""
    return {"v": 1, "kind": "follow", "signer": ALICE, "signer_key": "", "home": HOME, "persons": [BOB], "owner": "named",
            "sandboxed": "no", "repo": "", "hosts": [], "until": NOW + at + 30 * DAY, **_times(NOW + at)} | kw


def requests_obj(level: str = "approved", at: int = 0, *people: str, **kw: Any) -> dict[str, Any]:
    """"Accept foreign requests from", this home at `level`, made `at` seconds after NOW."""
    return {"v": 1, "kind": "foreign-requests", "signer": ALICE, "signer_key": "", "default": "members",
            "homes": [{"home": HOME, "level": level, "people": list(people)}], "until": NOW + at + 30 * DAY,
            **_times(NOW + at)} | kw


def bare(obj: dict[str, Any]) -> bytes:
    return pinning.make_envelope(obj, {})


def signed(obj: dict[str, Any], dev: Dev = OWN) -> bytes:
    obj = obj | {"signer_key": dev.cred}
    return pinning.make_envelope(obj, {"assertion": dev.assertion(signedobj.canonical(obj))})


def send(*raws: bytes, sender: str = ALICE) -> list[bool]:
    """Each as the carrier's handler hands it to the kinds' readers."""
    return [natsbus._take_trust_object(raw, sender) for raw in raws]


# --- what happens to the host --------------------------------------------------------------------------------------

def key_list(*devs: Dev, added: int = NOW, iat: int = NOW) -> None:
    """The login service's key list record of alice arrives: her passkeys, or none left."""
    everpinned.seen(ALICE)  # as natsbus._on_keys_msg
    ownerkeys.offer(_rec(*(_entry(d, at=added) for d in devs), anchor=ALICE, iat=iat), ALICE, 1, AT)


def restart(word: str | None = "never") -> None:
    """A new process on the same login store; the carrier read to its end, with nothing on it."""
    _new_process(word)
    foreignrecord.reset()


def word(said: str | None) -> None:
    """What this session's own attestation says of the key list; None: no valid attestation."""
    _says(said)


def setting(now: int = AT) -> Setting:
    return asyncio.run(foreignrecord.current(now))


def told(now: int = AT) -> dict[str, Any]:
    return dict(asyncio.run(foreignrecord.info(now)))


def entry(folder: Path, name: str = ENTRY) -> dict[str, Any] | None:
    path = folder / name
    return json.loads(path.read_text()) if path.exists() else None


__all__ = ["ALICE", "AT", "DAY", "NOW", "OWN", "follow", "trust", "unsigned"]
