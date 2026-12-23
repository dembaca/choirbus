"""The agent's channels as the bus watches them, read through the port (arc42 §5.1).

The home, the lobby and the guest channels (ADR-002, RT-6.2 step 1, RT-6.22)
from a ChatPort's members. Each helper swallows what cannot be read and logs
it: a channel that does not resolve is left out, the others still count.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)


async def watched_channel_ids(client: ChatPort) -> set[str]:
    """The channels the bus watches (RT-6.2 step 1): the work channel (the
    home), the project channel and the default channel (the lobby), by name (no
    Mattermost id the host passes is read since 0.131.0, #1130),
    and the guest channels (RT-6.22: the bot's other team channels, where
    only a mention or a reply in its own thread wakes it). Never a DM or
    group channel. The one list for both sides: the inbox delivers their
    posts (websocket_inbox), the hook API counts and reads them (hookapi), so
    what the Stop hook counts is what wait_for_events can hand over. A
    channel that does not resolve is left out, the others still count."""
    ids: set[str] = set()
    for name in dict.fromkeys(n for n in (client.channel_name, client.project_channel_name) if n):
        try:
            ids.add(await client.get_channel_id(name))
        except Exception as exc:  # noqa: BLE001 — a channel that is not there
            log.warning("could not resolve watched channel %r: %s", name, exc)
    try:
        ids.add(await client.work_channel_id())
    except Exception as exc:  # noqa: BLE001
        log.warning("could not resolve the work channel: %s", exc)
    return ids | await guest_ids(client)


async def lobby_ids(client: ChatPort) -> set[str]:
    """The lobby (ADR-002, RT-6.22 step 3): CB_AGENT_LOBBY's id while it is not the
    home. None without a configured lobby (#1326): nothing is asked or logged, that
    is no failure. None when it is the home (no project channel) or cannot be resolved.
    While the home has no id here (not granted, halted, retired: RT-6.10 step 8)
    the names tell the two apart: a lobby read as the home would let a post there
    count as a task or a mandate's, which only the home's may."""
    if not client.channel_name:
        return set()
    try:
        cid = await client.lobby_channel_id()
    except Exception as exc:  # noqa: BLE001
        log.warning("could not resolve the lobby: %s", exc)
        return set()
    try:
        home = await client.work_channel_id()
    except Exception as exc:  # noqa: BLE001
        log.info("the home is not known, told from the lobby by its name: %s", exc)
        home = cid if _same_name(client.channel_name, client.work_channel_name) else ""
    return {cid} - {home, ""}


def _same_name(one: str | None, other: str | None) -> bool:
    return (one or "").strip().lstrip("~").lower() == (other or "").strip().lstrip("~").lower()


async def guest_ids(client: ChatPort) -> set[str]:
    """client.guest_channel_ids, none when the memberships cannot be read
    (RT-6.22): the home and the lobby still count."""
    try:
        return set(await client.guest_channel_ids())
    except Exception as exc:  # noqa: BLE001
        log.warning("could not read the guest channels: %s", exc)
        return set()
