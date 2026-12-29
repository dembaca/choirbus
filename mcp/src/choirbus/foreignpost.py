"""The foreign-request gate's calls out (RT-6.63 steps 5 to 7): into the store, which may wait for its lock or fail
to write (`off_loop`), and to the chat: the server's own reply to the requester, closing its ask, a held post that
is gone, and reading a held post again (`original`). foreigngate decides when."""
from __future__ import annotations

from dataclasses import replace

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any

from . import a2a, asks, foreignentry, foreignhold, foreignslot, stats
from .foreignask import ASKED_AGAIN_TEXT, ONCE_MANAGE_TEXT, ONCE_TEXT, WRITE_AGAIN_TEXT
from .foreignentry import Held
from .ids import dm_seq

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

UNREAD: Any = object()  # what `original` gives when the read failed: tried again, never "write anew"
BUSY_TRIES = 3  # a store call whose lock was not free, or whose write failed (foreignhold.Busy), so often in all,
BUSY_RETRY_SEC = 0.2  # this many seconds apart (the lock itself waits foreignhold.LOCK_SEC)


async def off_loop(fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    """A call into the store, whose lock may wait up to foreignhold.LOCK_SEC: in a thread, never in the loop. A
    write whose lock was not free or that failed (foreignhold.Busy: nothing counted) is tried again, BUSY_TRIES in
    all; then Busy goes to the caller, which keeps the post to be judged again. A cancel ends the caller once the call
    under way is through: no write lands after the path that began it is over."""
    for n in range(BUSY_TRIES):
        try:
            return await _to_its_end(asyncio.to_thread(fn, *args, **kw))
        except foreignhold.Busy as exc:
            if n + 1 >= BUSY_TRIES:
                raise
            log.info("foreign requests: the store waits (%s): tried again", exc)
            await asyncio.sleep(BUSY_RETRY_SEC)
    raise foreignhold.Busy("not tried")


async def _to_its_end(call: Coroutine[Any, Any, Any]) -> Any:
    task = asyncio.ensure_future(call)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # taken note of: the cancel goes first
        raise


async def system_reply(client: ChatPort, held: Held, text: str) -> None:
    """The server's own reply to the requester: in their thread, or for a DM (`n1:@dm:…`, no thread) a DM back."""
    stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
    props = {a2a.system_key(): True}
    try:
        if dm_seq(held.post) is not None:
            send = getattr(client, "dm", None)
            if send is None or not await send(held.who, text, props=props):
                log.info("foreign requests: no DM back to %s: not over NATS", held.who)
            return
        await client.post(text, channel_id=held.channel or None, root_id=held.root or held.post, props=props)
    except Exception as exc:  # noqa: BLE001 — the ask is out all the same
        log.info("foreign requests: no system reply for %s: %s", held.post, type(exc).__name__)


def manage_url() -> str:
    """The console's Manage page, from the console address this host follows (its join URL, else
    CB_SETTINGS_URL), never from a post; "" without one."""
    from urllib.parse import urlsplit

    from . import hostsettings  # late: it reads the settings

    got = urlsplit(hostsettings.console_address())
    return f"{got.scheme}://{got.netloc}/?view=homes" if got.scheme in ("https", "http") and got.netloc else ""


async def once_note(client: ChatPort, held: Held) -> None:
    """The owner's "Yes, and here" counted as "Once" (from Mattermost, ADR-045 point 4): said in the ask's thread,
    with the link to the console's Manage page where the record is written; without a console, the note alone."""
    url = manage_url()
    await _note(client, held.ask, ONCE_MANAGE_TEXT.format(url=url) if url else ONCE_TEXT)


async def again_note(client: ChatPort, old: str, new: str) -> None:
    """The ask `old` is closed and its post asked about anew: said in its thread once the ask `new` is out, with the
    new one's id alone, no text of the held post and no name."""
    await _note(client, old, ASKED_AGAIN_TEXT.format(ask=new))


async def _note(client: ChatPort, ask: str, text: str) -> None:
    """The server's own line in the thread of `ask`, marked as the bus's (a2a.system): for no agent, no answer."""
    stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
    try:
        await client.post(text, root_id=ask, props={a2a.system_key(): True})
    except Exception as exc:  # noqa: BLE001 — released, or asked anew, all the same
        log.info("foreign requests: no note on the ask %s: %s", ask, type(exc).__name__)


async def close_ask(client: ChatPort, held: Held) -> str:
    """The server's ask for `held` closed: no longer open for the agent, marked done for the person; also one this
    process sent and could not write yet (`foreignslot.slots`), which then no sweep writes. The closed ask, "" where there was none."""
    late = foreignslot.slots.unwritten(held.key)
    if late is not None and held.ask in ("", foreignentry.RESERVED, late.ask):
        foreignslot.slots.settled(held.key, late.ask)
        held = replace(held, ask=late.ask)
    if not held.ask or held.ask == foreignentry.RESERVED:
        return ""
    asks.resolve(held.agent, held.ask)
    try:
        await client.add_reaction(held.ask, a2a.done_reaction())
    except Exception as exc:  # noqa: BLE001 — closed here all the same
        log.info("foreign requests: the old ask %s not marked: %s", held.ask, type(exc).__name__)
    return held.ask


async def close_open(client: ChatPort, held: Held) -> str:
    """The server's ask for `held` closed where it is still open: one answered or closed already stays as it is ("")."""
    return await close_ask(client, held) if asks.is_open(held.agent, held.ask) else ""


async def lost(client: ChatPort, held: Held) -> None:
    """The held post is not there to read again (a restart, RT-6.63 step 7): its ask closed, the requester,
    where it was asked about, asked to write anew; the entry stays, its text hidden."""
    await close_ask(client, held)
    if not held.gone and held.asked_about:
        await system_reply(client, held, WRITE_AGAIN_TEXT)
    await off_loop(foreignhold.update, held.key, gone=True, pending=False, wants_ask=False)


async def original(client: ChatPort, held: Held) -> Any:
    """The held post as it is now, read again for its release: from the session's memory (a DM too, which has no
    thread), else from its thread; None when it is not there, UNREAD when the read failed."""
    known = getattr(client, "known_post", None)
    if callable(known) and (post := known(held.post)) is not None:
        return post
    if dm_seq(held.post) is not None:
        return None
    try:
        thread = await client.thread(held.root or held.post)
    except Exception as exc:  # noqa: BLE001 — not read: tried again
        log.info("foreign requests: post %s not read again: %s", held.post, type(exc).__name__)
        return UNREAD
    return next((p for p in thread.posts if p.id == held.post), None)
