"""Which other console this computer already knows passkeys from (#1400, RT-6.34 step 13), for the
notice the person sees while they decide about a login.

It is **display, not protection**: nothing here says what counts (`ownerkeys`, `ownertakeover`), and
the known addresses are what each console's own login service wrote into its key list record, so a
console this computer already knows can name any address. Every failure ends in no notice.

Two things are read, both of this login store: the memories of the owner's keys (`ownerkeys`, their
`origin`) and `console_logins`, the console addresses a login of this host has succeeded through.
The latter is a small file of its own, which an older host never reads. A console in it is never
warned for again, so a console whose passkeys name another address than the join URL (an alias)
warns at most until the first login.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import stat
from urllib.parse import urlsplit

from . import keystore, ownerkeys

SEEN = "console_logins"
SEEN_MAX = 16
MEMORIES_MAX = 32  # memory files read at most
ADDRESS_MAX = 60  # three of them keep the notice under the 300 characters the login commands show
WAIT_SEC = 1.0  # what a login waits for the store at most
ANOTHER = "another console"
_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?|::1")
_LOOPBACK = ("127.0.0.1", "::1", "localhost")
_PORTS = {"https": 443, "http": 80}


def address(url: str) -> str:
    """`url`'s scheme, host and port as one short printable address, "" for anything else: https, or
    http on this machine alone, ASCII, no user info."""
    if not url.isascii() or not url.isprintable() or " " in url or "\\" in url:
        return ""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return ""
    if not _allowed(parts.scheme, host) or "@" in parts.netloc:
        return ""
    shown = f"[{host}]" if ":" in host else host
    if port is not None and port != _PORTS[parts.scheme]:
        shown += f":{port}"
    out = f"{parts.scheme}://{shown}"
    return out if len(out) <= ADDRESS_MAX else ""


def _allowed(scheme: str, host: str) -> bool:
    return (scheme == "https" or (scheme == "http" and host in _LOOPBACK)) and bool(_HOST.fullmatch(host))


def _origin(value: str) -> str:
    """A memory's origin as an address, "" when it is not one (a path, a query, anything odd)."""
    out = address(value)
    if not out:
        return ""
    parts = urlsplit(value)
    return out if parts.path in ("", "/") and "?" not in value and "#" not in value else ""


def _plain_file(store: keystore.HostFile, name: str) -> bool:
    """A regular file or none: opening a FIFO would block."""
    try:
        return stat.S_ISREG(os.lstat(store.directory / name).st_mode)
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _store() -> keystore.HostFile:
    return keystore.HostFile(keystore.store_directory())


def _seen() -> list[str] | None:
    """The addresses logins succeeded through, oldest first; None when the file cannot be read."""
    store = _store()
    try:
        if not _plain_file(store, SEEN):
            return None
        held = json.loads(store.load(SEEN) or "[]")
    except (keystore.KeyStoreError, OSError, ValueError, RecursionError):
        return None
    return [a for a in held if isinstance(a, str)] if isinstance(held, list) else None


def remember(console: str) -> None:
    """A login succeeded through `console`: no notice for it from now on."""
    here, seen = address(console), _seen() or []
    if not here or seen[-1:] == [here]:
        return
    kept = [a for a in seen if a != here] + [here]
    try:
        _store().save(SEEN, json.dumps(kept[-SEEN_MAX:]))
    except (keystore.KeyStoreError, OSError):
        pass


def _known() -> list[str]:
    """Each origin a memory holds, newest record first, "" for one that is no address. A memory that
    cannot be read is left out."""
    store = _store()
    found: list[tuple[int, str]] = []
    for name in ownerkeys.memory_files()[:MEMORIES_MAX]:
        try:
            if not _plain_file(store, name):
                continue
            entries = ownerkeys.load_memory(store, name=name).values()
        except (keystore.KeyStoreError, OSError, ValueError, RecursionError):
            continue
        found += [(e["newest_iat"], _origin(e["origin"])) for e in entries]
    return [a for _, a in sorted(found, reverse=True)]


def notice(console: str) -> str:
    """The notice for a login through `console`, "" for none: passkeys are remembered, none of them
    from this address, and no login has succeeded through it. It says nothing of whose they are:
    before the login the owner is unconfirmed."""
    here, seen = address(console), _seen()
    if not here or seen is None or here in seen:
        return ""
    known = _known()
    if not known or here in known:
        return ""
    other = next((f"console {a}" for a in known if a), ANOTHER)
    return (f"Note: this computer already knows passkeys from {other}. This login is for console {here}. "
            f"Approve only if you want to add {here}.")


def others(console: str, record_origin: str = "") -> list[str]:
    """For `bus_info`: the other consoles whose passkeys are remembered, neither this session's
    console nor the one its key list record names."""
    mine = {address(console), address(record_origin)} - {""}
    return list(dict.fromkeys(a or ANOTHER for a in _known() if a not in mine))


def console() -> str:
    """The console address this start follows, "" without one."""
    from . import hostsettings

    return hostsettings.console_address()


async def read() -> str:
    """The notice for this start's console, off the event loop and bounded: "" when the store does
    not answer in WAIT_SEC or anything fails."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(lambda: notice(console())), WAIT_SEC)
    except Exception:  # noqa: BLE001 - a notice never delays or fails a login
        return ""


async def succeeded() -> None:
    """A token was accepted: remember the console it came through, bounded as `read`."""
    try:
        await asyncio.wait_for(asyncio.to_thread(lambda: remember(console())), WAIT_SEC)
    except Exception:  # noqa: BLE001 - a notice never delays or fails a login
        pass
