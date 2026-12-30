"""The host's pin: the key of its own person, the owner (ADR-024 points 1 and 2, RT-6.52, RT-6.55).

From 0.130.0 (ADR-038 points 3 and 4) no command runs at the host and the settings directory
`~/.config/choirbus` holds nothing the server reads: the pin comes from the environment's fixed pin
(`CB_OWNER_PIN`, `CB_OWNER_PIN_FILE`, `ownerpin.py`) or from the memory of the owner's keys, each
against the login service's key list record (`ownerkeys.py`, RT-6.55). A host with none of them is
unpinned and runs on names as before; a host with any of them is **pinned**: the pins alone say who
is trusted, neither `CB_TRUSTED_HUMANS` nor the login service's attestation adds a person, and an
approval that is not signed approves nothing (ADR-022 point 5; the gate is in `nats_port` and
`server`).

A `trust.json` or `trust.pinned` that an older host's `choirbus-trust` wrote is no longer read; one
that is still there earns a line at the session's start (`note`), never a pin.
"""
from __future__ import annotations

import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from . import joinfile

MAX_KEYS = 8  # point 1: one to eight keys a pin
# the files an older host's `choirbus-trust` wrote; no longer read (ADR-038 point 4)
_OLD_FILES = ("trust.json", "trust.pinned")
OLD_FILE_NOTE = ("trust: trust.json is no longer read (0.130.0): set CB_OWNER_PIN to the console's pin line, "
                 "or let the console's key list pin this host (RT-6.55); then remove trust.json and trust.pinned")


@dataclass(frozen=True)
class Pin:
    """The owner on this host (ADR-024 point 1): every class, all of the host's agents."""

    anchor: str
    name: str
    keys: tuple[Mapping[str, str], ...]  # cred, pub, alg, label of each key
    until: int
    confirmed: int
    # the credential ids that count for approvals (RT-6.55); None: every key does (a fixed pin).
    # Following counts every key of the pin.
    approves: frozenset[str] | None = None

    def live(self, now: float) -> bool:
        return self.until > now


@dataclass(frozen=True)
class State:
    """The host's pin state (`ownerkeys` makes it).

    - `pinned`: a fixed pin or the memory of the owner's keys applies; the pins are then the only trust.
    - `pins`: the owner's pin, at most one (empty with a `problem`).
    - `removed`: anchor -> `iat` of the latest removal (point 7), read by `pinning`.
    - `problem`: why nobody is trusted although the host pinned, '' when all is well.
    - `unread`: the problem is only that the login service's word is not read yet: this session's own attestation,
      or the key list record of the owner it names, who is this host's own login (RT-6.63 step 4); or another
      process holds the lock of the memory of the owner's keys right now."""

    pinned: bool = False
    pins: tuple[Pin, ...] = ()
    rp: str = ""  # the console's WebAuthn relying party id and web origin the host pinned
    origin: str = ""  # (ADR-022 point 5), with the owner's keys (ADR-024 point 3)
    # a mappingproxy is unhashable: Python 3.11's dataclasses refuse it as a default
    removed: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    problem: str = ""
    unread: bool = False

    def trusted(self, now: float | None = None) -> dict[str, str]:
        """{anchor: name} of who is trusted now: the owner while their pin is live, nobody on a problem."""
        at = time.time() if now is None else now
        return {p.anchor: p.name for p in self.pins if p.live(at)} if self.pinned and not self.problem else {}


UNPINNED = State()
# a host an older `choirbus-trust` pinned stays closed until the key list record or CB_OWNER_PIN pins it
OLD_FILE_CLOSED = "trust.json is no longer read; waiting for the key list record or CB_OWNER_PIN"


def load() -> State:
    """The host's pin state: the environment's fixed pin or the memory of the owner's keys, each
    against the login service's key list record (`ownerkeys.overlay`, RT-6.55); closed while an older
    host's trust.json is still there and nothing else pins it; unpinned otherwise."""
    from . import ownerkeys  # it imports this module

    st = ownerkeys.overlay(UNPINNED)
    if not st.pinned and _old_files_there():
        # it was pinned by trust.json and has no memory of the list yet: closed, never open (ADR-038 point 4)
        return State(True, (), problem=OLD_FILE_CLOSED)
    return st


def pinned() -> bool:
    """Whether this host pins: the gate's one question."""
    return load().pinned


def trusted(now: float | None = None) -> dict[str, str]:
    """{anchor: name} of the pinned owner while trusted; {} on an unpinned host."""
    return load().trusted(now)


# What `bus_info` says on a host without a pin (ADR-024 point 9, RT-6.52 step 1): trust still
# comes from names there; no command at the host pins it (ADR-038).
UNPINNED_WARNING = ("this host pins nobody: who is trusted still comes from names (CB_TRUSTED_HUMANS, "
                    "the login service), which an administrator who rebinds a chat account can change. "
                    "Your human registers their passkey on the console's page \"Manage\", under \"Your Passkeys\": once the login "
                    "service lists a key, this host is pinned to it, and only that key's owner counts then; "
                    "or the host's operator sets CB_OWNER_PIN to the pin line shown there (RT-6.55, "
                    "ADR-024 point 3); never you")


NO_APPROVING_KEY_WARNING = (
    "this host pins your keys, but none of them counts for approvals: no signed answer can be taken here, so an ask "
    "of class effect or host stays open however often it is signed, and the console offers no passkey for it "
    "(RT-6.56). A key that a key which counted signed in counts (RT-6.55): the console's page \"Manage\", under "
    "\"Your Passkeys\", says which one does")


def info(now: float | None = None) -> dict[str, Any]:
    """What `bus_info` shows of the pins (ADR-024 point 9): never a key's bytes, only the
    credential label and when it was confirmed. On a host without a pin, the warning."""
    st = load()
    at = time.time() if now is None else now
    out: dict[str, Any] = {"pinned": st.pinned}
    if st.pinned:
        out["pins"] = [{"anchor": p.anchor, "name": p.name, "owner": True, "until": p.until,
                        "ended": not p.live(at), "confirmed": p.confirmed,
                        "keys": [k["label"] for k in p.keys]} for p in st.pins]
    if st.problem:
        out["problem"] = f"{st.problem}: nobody is trusted on this host until the owner's keys are read from the console (RT-6.55)"
    if not st.pinned:
        out["warning"] = UNPINNED_WARNING
    elif _no_approving_key(st, at):  # #1881, RT-6.56 step 5b: pinned, yet no signature can count
        out["warning"] = NO_APPROVING_KEY_WARNING
    from . import everpinned, ownerkeys  # they import this module

    # #1494: whether a key of the owner was ever pinned here
    out["ever_pinned"] = everpinned.shown(at)
    if keys := ownerkeys.info(at):
        out["keys"] = keys  # where the owner's keys come from and which count (RT-6.55), never a key's bytes
    return out


def _no_approving_key(st: State, at: float) -> bool:
    """#1881 (RT-6.56 step 5b): pinned and no problem, yet no key of the owner's that counts for approvals (RT-6.55):
    every signed answer is refused there, and the console offers no gesture for it (approvals.can_sign)."""
    return st.pinned and not st.problem and not any(
        p.live(at) and any(p.approves is None or k["cred"] in p.approves for k in p.keys) for p in st.pins)


def _old_files_there() -> bool:
    """Whether an older host's `trust.json` or `trust.pinned` is still in the settings directory. Under
    corral an ungranted path may look absent: then nothing is said."""
    try:
        folder = joinfile.directory()
        return any(os.path.lexists(folder / name) for name in _OLD_FILES)
    except OSError:  # no home in the user database
        return False


def note() -> str:
    """The line a session's start says of the pins (RT-6.52): a pin that cannot be used (nobody is
    trusted), or an old `trust.json` that is no longer read; '' otherwise. Never a key."""
    st = load()
    if st.problem:
        return f"trust: {st.problem}; nobody is trusted on this host until the owner's key list is read, or the fixed pin or the memory is put right (RT-6.55)"
    return OLD_FILE_NOTE if _old_files_there() else ""
