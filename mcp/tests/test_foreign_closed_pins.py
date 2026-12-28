"""RT-6.64 step 6 at the real gate: an unsigned "Accept foreign requests from" (#1494) holds a stranger's request also while
the host's pins are closed (RT-6.16 step 2, #1579), and holds nothing that is no stranger's or that the setting lets
through. The bus, the port, the inbox, the gate and the memory of the owner's keys are the real ones."""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from fakes import WORK
from test_foreign_unattested import (BOB, LIFE, ME, SIBLING, STRANGER, TEXT, Process, _drop, _keys, _settled, asked,  # noqa: F401  # fixtures
                                     start)
from test_natsbus import until
from test_pinning import DAY, _times

from choirbus import everpinned, foreignarrival, foreignjudge, foreignrecord, foreignview, natsbus, owners, pinning, trust
from choirbus.foreigngate import _event
from choirbus.model import Post
from choirbus.natsbus import encode_presence

Start = Callable[[], Process]
World = Callable[[Start, bytes], Awaitable[Process]]


class _Attested(Process):
    """Its attestations name the owner as trusted, as the login service's do."""

    async def attested(self, at: float, agent: str = "", owner: str = ME) -> None:
        agent, who = agent or self.me, {"anchor": owner, "name": owner}
        await self.presence(f"{owner}.{agent}", encode_presence("online"), at)
        await self.presence(f"attest.{agent}.v1", {"v": 1, "agent": agent, "home": "home", "owner": who, "trusted": [who],
                                                   "cut": False, "iat": int(at), "exp": int(at) + LIFE}, at)


def _bare(level: str) -> bytes:
    """The person's setting without a signature; bob is approved in it."""
    now = int(time.time())
    return pinning.make_envelope({
        "v": 1, "kind": foreignrecord.KIND, "signer": ME, "signer_key": "", "default": level,
        "homes": [{"home": "home", "level": level, "people": [BOB] if level == "approved" else []}],
        "until": now + 30 * DAY, **_times(now)}, {})


async def _run(start: Start, raw: bytes, said: str, *keys: tuple[str, bytes]) -> Process:  # noqa: F811
    """A new process: attested, `keys` and the trust carrier with `raw` read to the end."""
    p = start()
    p.__class__ = _Attested
    p.keys = keys
    if keys:
        everpinned.seen(ME)  # as natsbus._on_keys_msg
    everpinned.bind(lambda _now: (ME, said))
    await p.replayed(time.time())
    await p.attested(time.time(), SIBLING)
    if raw:
        natsbus._take_trust_object(raw, ME)
    await p.inbox.ensure_connected()
    assert not owners.configured()
    await foreignrecord.current()  # judged, and an unsigned one noted while "never"
    return p


async def _never(start: Start, raw: bytes) -> Process:  # noqa: F811
    return await _run(start, raw, "never")


async def _pinned(start: Start, raw: bytes) -> Process:  # noqa: F811
    await (await _never(start, raw)).end()
    p = await _run(start, raw, "listed", _keys())
    assert set(trust.trusted()) == {ME}
    return p


async def _removed(start: Start, raw: bytes) -> Process:  # noqa: F811
    """Every passkey removed again: the noted record holds on."""
    await (await _pinned(start, raw)).end()
    p = await _run(start, raw, "listed", _keys(empty=True))
    assert trust.pinned() and trust.trusted() == {} and not trust.load().unread
    return p


async def _dropped(start: Start, raw: bytes) -> Process:  # noqa: F811
    """The owner's key list dropped before the host knew its owner, and no memory of their keys: a doubt."""
    p = await _never(start, raw)
    _drop()
    assert trust.pinned() and trust.trusted() == {} and "dropped" in trust.load().problem
    return p


def _params(*fs: Any) -> Any:
    return pytest.mark.parametrize("world", fs, ids=lambda f: f.__name__.strip("_"))


async def _send(p: Process, by: str, sender: str = STRANGER) -> str:
    """A direct message, or a mention in the home, which is always the stranger's."""
    at = time.time() + 1
    return await p.dm(21, at, sender) if by == "dm" else await p.mention(21, at)


@pytest.mark.parametrize("by", ["dm", "mention"])
@_params(_never, _pinned, _removed, _dropped)
async def test_nobody_holds_a_stranger_s_request(start: Start, asked: list[str], world: World, by: str) -> None:  # noqa: F811
    p = await world(start, _bare("nobody"))
    post = await _send(p, by)
    await until(lambda: p.kept(post) is not None, what="the held post's entry")
    await _settled()
    assert p.reached() == [] and not asked


@pytest.mark.parametrize("by", ["dm", "mention"])
@_params(_never, _pinned, _removed, _dropped)
async def test_people_i_approve_holds_whom_it_does_not_name(start: Start, asked: list[str], world: World,  # noqa: F811
                                                           by: str) -> None:
    p = await world(start, _bare("approved"))
    await p.attested(time.time(), STRANGER, "carol")
    post = await _send(p, by)
    await until(lambda: p.kept(post) is not None, what="the held post's entry")
    await _settled()
    assert p.reached() == []


async def test_what_the_host_states_while_the_pins_are_closed(start: Start) -> None:  # noqa: F811
    await _removed(start, _bare("nobody"))
    got = await foreignrecord.info()
    assert (got["level"], got.get("wait")) == ("nobody", None) and "before the first passkey" in got["unsigned"]
    assert await foreignrecord.stated() == {"iat": (await foreignrecord.current()).iat}


async def test_what_the_host_states_in_doubt(start: Start) -> None:  # noqa: F811
    await _dropped(start, _bare("approved"))
    got = await foreignrecord.info()
    assert (got["level"], got["wait"]) == ("as-today", True) and "dropped" in got["why"]
    assert await foreignrecord.stated() is None


@pytest.mark.parametrize("by", ["dm", "mention"])
@_params(_never, _pinned, _removed)
async def test_an_approved_person_s_agent_comes_through(start: Start, asked: list[str], world: World,  # noqa: F811
                                                        by: str) -> None:
    p = await world(start, _bare("approved"))
    post = await _send(p, by)
    await until(lambda: p.reached() == [post], what="the approved request")
    assert not asked


@pytest.mark.parametrize("level", ["", "nobody"])
@_params(_never, _pinned, _removed, _dropped)
async def test_the_owner_s_own_agent_comes_through(start: Start, asked: list[str], world: World,  # noqa: F811
                                                   level: str) -> None:
    p = await world(start, _bare(level) if level else b"")
    post = await _send(p, "dm", SIBLING)
    await until(lambda: p.reached() == [post], what="the own agent's message")
    assert not asked


@pytest.mark.parametrize("by", ["dm", "mention"])
@_params(_never, _pinned, _removed, _dropped)
async def test_without_any_record_nothing_is_held(start: Start, asked: list[str], world: World, by: str) -> None:  # noqa: F811
    p = await world(start, b"")
    post = await _send(p, by)
    await until(lambda: p.reached() == [post], what="the request, as today")
    assert not asked and p.kept(post) is None


@_params(_never, _pinned, _removed, _dropped)
async def test_the_owner_s_own_message_is_no_request(start: Start, world: World) -> None:  # noqa: F811
    """A person's post is judged by the anchor the bridge publishes it under; a stranger's beside it is held."""
    p = await world(start, _bare("nobody"))
    posts = [Post(id=f"n1:home:{n}", user_id=f"hu:{who}", channel_id=WORK, message=f"@{p.me} {TEXT}",
                  create_at=int(time.time() * 1000)) for n, who in enumerate((ME, "carol"), 31)]
    assert list(await foreignview.hidden(p.inbox.client, posts, p.me)) == [posts[1].id]
    for post, passes in zip(posts, (True, False), strict=True):
        a = foreignarrival._Arrival(p.inbox._foreign, _event(kind="mention", post=post), False, "O")
        assert foreignarrival._passes(await foreignjudge.verdict(a)) is passes
