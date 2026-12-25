"""RT-6.63 step 4: the agent's own readable name while this process has not read it.

Its own attestation states it. Not read (a process just started, an outage that let it run out), a post that
@-names somebody may name this agent: it is not passed as one that names nobody. It waits at most
foreignrecord.WAIT_SEC and is judged as one that names the agent afterwards. An attestation that is read and
states no readable name means there is none: nothing waits for it.
"""

from __future__ import annotations

from typing import Any

from . import foreignrecord, foreignterm, identity, unread

_UNREAD: dict[str, foreignterm.Term] = {}  # agent -> how long its own attestation is not read, this process


def names_it(client: Any, me: str, message: str) -> bool:
    """The text names the agent by a name read now (a post classified before the names were read is judged so)."""
    return unread.names_me(message, me, me, identity.own_names(client))


def may_name_it(client: Any, me: str, message: str) -> bool:
    """The text @-names somebody while the agent's own readable name is not read."""
    own = getattr(client, "own_attestation", None)
    if callable(own) and own() is not None:
        _UNREAD.pop(me, None)
        return False
    return "@" in message


def waits(me: str) -> bool:
    """Within the term such a post waits."""
    return _UNREAD.setdefault(me, foreignterm.Term()).waited() < foreignrecord.WAIT_SEC
