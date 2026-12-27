"""The session's own identity: who "me" is (plan B piece 14c-2a; RT-6.2 step 9, RT-6.6, RT-6.38).

Every site that decides "is this me, my state, may I act" asks here, not Mattermost's users/me:
`self_key` is the key of the session's state and of its own posts, `self_name` the name it is
mentioned by, `self_me` both as a Me.

No session holds a Mattermost bot (ADR-032): the key is the session's own NATS name, the rule
NatsPort._uid applies to the own sender, and the name is the bridge's bot of that name
(NatsPort.owned_link, as roster_rows names it), else the NATS name itself. The sites still allowed to read users/me
are listed, each with its reason, in mcp/tests/test_identity_without_bot.py.
"""

from __future__ import annotations

import logging
from typing import Any

from . import session_file
from .model import Me

log = logging.getLogger(__name__)


_settled = False

# What bus_info and session_start say of a session with no Mattermost bot (#637).
NO_BOT_STATE = ("no Mattermost bot needed: every channel of this session runs over NATS "
                "(plan B is the only plan, ADR-032; RT-6.18 step 13)")


def settle(client: Any) -> None:
    """Once per session, when its NATS side has a name (RT-6.18 step 13, RT-6.10 step 8): the
    counters and the presence card's asks are keyed by the NATS name (stats.set_user), and an
    earlier session's open login ask is settled by the bus record, without a Mattermost call
    (RT-6.34). Called at the server's NATS start and by session_start when that comes first."""
    global _settled
    if _settled or not (name := nats_name(client)):
        return
    _settled = True
    from . import login_notice, stats

    stats.set_user(name)
    if why := session_file.latch_refused():
        # The name is another live server's (the latch was refused, RT-6.2 step 9): its
        # asks-<name>.env is that process's, whose own login ask may be running; leave it
        # (review of #369).
        log.info("registration: the open login asks are left alone, the latch was refused (%s)", why)
    else:
        try:
            login_notice.settle_without_bot(name)
        except Exception as exc:  # noqa: BLE001 — a kept file: the decision stands
            log.warning("registration: the open login asks were not resolved (%s)", type(exc).__name__)
    log.info("registration: no Mattermost bot for this session, every channel and piece runs over NATS")


def reset() -> None:
    """Tests only."""
    global _settled
    _settled = False


def nats_name(client: Any) -> str:
    """The session's own NATS name ('' without a NATS bus, or one that is no state key)."""
    from .compose import nats_port_of

    port = nats_port_of(client)
    if port is None:
        return ""
    try:
        name = port.own_name()
    except Exception:  # noqa: BLE001 — no bus: no name
        return ""
    return name if name and session_file.key_ok(name) else ""


def _shown(client: Any, name: str) -> str:
    """The username people see the NATS name `name` by: the bridge's bot of the name in the
    home while its record is the name's link (NatsPort.owned_link), else the name."""
    from .compose import nats_port_of

    port = nats_port_of(client)
    home = str(getattr(client, "work_channel_name", "") or "").strip().lstrip("~").lower()
    try:
        rec = port.owned_link(name, home) if port is not None and home else None
    except Exception:  # noqa: BLE001 — a label: the name
        rec = None
    return rec.username if rec is not None and rec.username else name


def own_names(client: Any) -> frozenset[str]:
    """The names besides self_name that are this session's own (#402, RT-6.36 step 8): its NATS
    name, which its credential pins, and the bridge's bot of it while the bridge's record bound
    to the name's owner is its link (_shown) — and, since #413, the readable name its own
    fresh record states (read at use with the two-holders rule, #523's read 3: as
    unforgeable as the record). A mention of any is a mention of this session
    (unread.names_me). Never a name a presence states of itself. No Mattermost call."""
    name = nats_name(client)
    if not name:
        return frozenset()
    own = {name, _shown(client, name)}
    # #523's whole read, 3: the readable name is read at use from the own fresh
    # record (NatsPort.own_alias, with the two-holders rule), never latched —
    # a re-formed name stops waking the moment the record changes.
    if fn := getattr(client, "own_alias", None):
        if alias := fn():
            own.add(alias)
    return frozenset(own)


def key_now(client: Any) -> str:
    """self_key without a request, for the synchronous comparisons: the session's own NATS name,
    '' while it has none (its bus is not up)."""
    return nats_name(client)


class NoName(RuntimeError):
    """A session has no NATS name (its bus is down or going down): it has no identity then
    (review of #342)."""


async def self_key(client: Any) -> str:
    """The session's own key, its NATS name (no session holds a Mattermost bot, ADR-032); a
    session that has no name (yet) has no key: NoName."""
    if name := nats_name(client):
        return name
    raise NoName("no NATS name yet")


async def self_me(client: Any) -> Me:
    """The session's own Me: the id is the NATS name, the username the name it is mentioned
    by (_shown)."""
    if not (name := nats_name(client)):
        raise NoName("no NATS name yet")
    return Me(id=name, username=_shown(client, name))


async def self_name(client: Any) -> str:
    """The name the session is mentioned by: the bot's username with a bot, else _shown."""
    return (await self_me(client)).username
