"""Which other console this computer already knows passkeys from (#1400, RT-6.34 step 13), for the
notice the person sees while they decide about a login.

It is **display, not protection**: nothing here says what counts (`ownerkeys`, `ownertakeover`), and
the known addresses are what each console's own login service wrote into its key list record, so a
console this computer already knows can name any address. Every failure ends in no notice.

Two things are read, both of this login store: the memories of the owner's keys (`ownerkeys`, their
`origin`) and `console_logins`, the consoles a person has approved a login of this host through: only
a person's approval remembers a console. The latter is a small file of its own, which an older host
never reads. A console in it is never warned for again, so a console whose passkeys name another address than the join URL (an alias)
warns at most until the first approval.

Addresses are compared whole (`_key`) and shown only when short and plain (`address`); one that
cannot be shown is named without its address, never dropped.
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
ADDRESS_MAX = 60  # shown ones: three keep the notice under the 300 characters the login commands show
KEY_MAX = 300  # compared and stored ones
WAIT_SEC = 1.0  # what a login waits for the store at most
ANOTHER = "another console"
_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?|::1")
_LOOPBACK = ("127.0.0.1", "::1", "localhost")
_PORTS = {"https": 443, "http": 80}


def address(url: str) -> str:
    """`url`'s scheme, host and port as one short printable address, "" for anything else: https, or
    http on this machine alone, ASCII, no user info."""
    parts = _split(url) if _plain_text(url) else None
    if parts is None:
        return ""
    scheme, netloc, host, port = parts
    if not _allowed(scheme, host) or "@" in netloc:
        return ""
    return _joined(scheme, host, port, ADDRESS_MAX)


def _plain_text(url: str) -> bool:
    """Printable ASCII without a space or a backslash."""
    return url.isascii() and url.isprintable() and " " not in url and "\\" not in url


def _split(url: str) -> tuple[str, str, str, int | None] | None:
    """`url`'s scheme, netloc, host ("" for none) and port; None when it does not parse."""
    try:
        parts = urlsplit(url)
        return parts.scheme, parts.netloc, parts.hostname or "", parts.port
    except ValueError:
        return None


def _joined(scheme: str, host: str, port: int | None, limit: int) -> str:
    """The address of an http or https `scheme`, its default port left out; "" past `limit`."""
    shown = f"[{host}]" if ":" in host else host
    if port is not None and port != _PORTS[scheme]:
        shown += f":{port}"
    out = f"{scheme}://{shown}"
    return out if len(out) <= limit else ""


def _allowed(scheme: str, host: str) -> bool:
    return (scheme == "https" or (scheme == "http" and host in _LOOPBACK)) and bool(_HOST.fullmatch(host))


def _key(url: str) -> str:
    """What two addresses are compared by: scheme, host and port, whole; "" for no web address."""
    parts = _split(url)
    if parts is None:
        return ""
    scheme, _, host, port = parts
    if scheme not in _PORTS or not host:
        return ""
    return _joined(scheme, host, port, KEY_MAX)


def _origin(value: str) -> tuple[str, str]:
    """A memory's origin as (key, shown address): no key when it is not an origin (a path, a query),
    no address when it cannot be shown."""
    key = _key(value)
    if not key or urlsplit(value).path not in ("", "/") or "?" in value or "#" in value:
        return "", ""
    return key, address(value)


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
    """The consoles logins were approved through, oldest first; None when the file cannot be read."""
    store = _store()
    try:
        if not _plain_file(store, SEEN):
            return None
        held = json.loads(store.load(SEEN) or "[]")
    except (keystore.KeyStoreError, OSError, ValueError, RecursionError):
        return None
    return [a for a in held if isinstance(a, str)] if isinstance(held, list) else None


def remember(console: str) -> None:
    """A person approved a login through `console`: no notice for it from now on."""
    here, seen = _key(console), _seen() or []
    if not here or seen[-1:] == [here]:
        return
    kept = [a for a in seen if a != here] + [here]
    try:
        _store().save(SEEN, json.dumps(kept[-SEEN_MAX:]))
    except (keystore.KeyStoreError, OSError):
        pass


def _known() -> list[tuple[str, str]]:
    """Each origin a memory holds as `_origin` gives it, newest record first. A memory that cannot be
    read is left out."""
    store = _store()
    found: list[tuple[int, tuple[str, str]]] = []
    for name in ownerkeys.memory_files()[:MEMORIES_MAX]:
        try:
            if not _plain_file(store, name):
                continue
            entries = ownerkeys.load_memory(store, name=name).values()
        except (keystore.KeyStoreError, OSError, ValueError, RecursionError):
            continue
        found += [(e["newest_iat"], _origin(e["origin"])) for e in entries]
    return [origin for _, origin in sorted(found, reverse=True)]


def notice(console: str) -> str:
    """The notice for a login through `console`, "" for none: passkeys are remembered, none of them
    from this console, and no login through it has been approved. It says nothing of whose they are:
    before the login the owner is unconfirmed."""
    here, seen = _key(console), _seen()
    if not here or seen is None or here in seen:
        return ""
    known = _known()
    if not known or here in (key for key, _ in known):
        return ""
    other = next((f"console {shown}" for _, shown in known if shown), ANOTHER)
    mine = address(console)
    return (f"Note: this computer already knows passkeys from {other}. This login is for "
            f"{f'console {mine}' if mine else 'a different console'}. Approve only if you want to add {mine or 'it'}.")


def others(console: str, record_origin: str = "") -> list[str]:
    """For `bus_info`: the other consoles whose passkeys are remembered, neither this session's
    console nor the one its key list record names."""
    mine = {_key(console), _key(record_origin)} - {""}
    return list(dict.fromkeys(shown or ANOTHER for key, shown in _known() if key not in mine))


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


async def approved() -> None:
    """A person's approval gave a token: remember the console it was for, bounded as `read`."""
    try:
        await asyncio.wait_for(asyncio.to_thread(lambda: remember(console())), WAIT_SEC)
    except Exception:  # noqa: BLE001 - a notice never delays or fails a login
        pass
