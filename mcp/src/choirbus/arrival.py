"""How a session's coming and going shows on the bus without the agent's word.

- **The auto-HELLO (RT-6.14 step 12).** A session that has not called `announce` within
  AUTO_HELLO_SEC after its bus came up gets a HELLO from its MCP server, in announce's format,
  with the task `pending`: the roster, the console and the crown see it as soon as it is
  reachable, not first when its model remembers the skill. A later `announce` replies in that
  thread as it does in its own (#688). None where the session's record already holds a HELLO in
  this home (a restarted server of the same session).
- **Guest lines (RT-6.22 step 9).** In each guest channel the server posts `joined as guest`
  when the bus comes up and `left` when the session leaves the bus or ends: a server's own line
  (`a2a.GUEST_LINE`), fyi and quiet, so it wakes nobody and enters no digest.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable

from . import a2a, stats
from .homes import guest_ids
from .port import ChatPort

log = logging.getLogger("choirbus.arrival")

# How long after the bus came up the server waits for the agent's own announce.
AUTO_HELLO_SEC = 120.0
# The task an auto-HELLO states: the same word as announce(task="pending").
PENDING = "pending"
JOINED = "joined as guest"
LEFT = "left"
# The guest channels this process said `joined as guest` in, by id: each gets its `left`.
_joined: set[str] = set()
_saying: set[str] = set()  # those whose line is on its way: a grant can come while the arrival tells them


def joined_text(home: str) -> str:
    return f"{JOINED} · home ~{home}" if home else JOINED


async def guests_joined(client: ChatPort, home: str) -> list[str]:
    """`joined as guest` in each guest channel not yet told since the last leave; the ids posted
    in. Never raises: a channel whose post fails is left out (and gets no `left`)."""
    done: list[str] = []
    for cid in sorted(await guest_ids(client) - _joined):
        if cid in _joined or cid in _saying:
            continue
        _saying.add(cid)
        try:
            stats.record("post", chars=len(joined_text(home)), w="other")  # RT-6.9 step 1
            await client.post(joined_text(home), channel_id=cid,
                              props=a2a.props(kind=a2a.GUEST_LINE, home=home))
        except Exception as exc:  # noqa: BLE001 — a guest line never fails the start
            log.info("guest line not posted: %s", type(exc).__name__)
            continue
        finally:
            here = cid in _saying  # not when it went meanwhile (lost)
            _saying.discard(cid)
        if not here:
            continue
        _joined.add(cid)
        done.append(cid)
    return done


def lost(ids: Iterable[str]) -> None:
    """These channels are no longer granted (RT-6.10 step 8): no `left` can go out there, and one that
    comes back is told `joined as guest` again."""
    gone = set(ids)
    _joined.difference_update(gone)
    _saying.difference_update(gone)


async def guests_left(client: ChatPort, home: str, timeout: float) -> int:
    """`left` in each guest channel told `joined as guest`, all at once within `timeout`
    (the exit's budget); how many went out. The channels are forgotten either way, so a rejoin
    says `joined as guest` again. Never raises."""
    ids = sorted(_joined)
    _joined.clear()
    if not ids:
        return 0
    props = a2a.props(kind=a2a.GUEST_LINE, home=home)
    for _ in ids:
        stats.record("post", chars=len(LEFT), w="other")  # RT-6.9 step 1
    try:
        results = await asyncio.wait_for(asyncio.gather(
            *(client.post(LEFT, channel_id=cid, props=props) for cid in ids),
            return_exceptions=True), timeout)
    except Exception as exc:  # noqa: BLE001 — the leave or the exit goes on
        log.info("guest lines not posted: %s", type(exc).__name__)
        return 0
    return sum(not isinstance(r, BaseException) for r in results)


def reset() -> None:
    """For tests: no guest told."""
    _joined.clear()
    _saying.clear()
