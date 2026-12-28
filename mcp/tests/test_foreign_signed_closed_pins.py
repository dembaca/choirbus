"""RT-6.63 with RT-6.16 at the real gate: whom a signed "Accept foreign requests from" holds and whom it lets through while the
host's pins are open, closed or were never there. The bus, the port, the inbox, the gate and the memory of the owner's keys
are the real ones."""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from fakes import WORK
from test_foreign_unattested import (BOB, LIFE, ME, SIBLING, STRANGER, TEXT, Process, _keys, _raw, _set, _settled,  # noqa: F401
                                     asked, start)
from test_natsbus import until
from test_pinning import DAY, OWN, _times

from choirbus import foreignarrival, foreignjudge, foreignrecord, foreignview, gate, ownerkeys, owners, trust
from choirbus.foreigngate import _event
from choirbus.model import Post
from choirbus.natsbus import encode_presence

Start = Callable[[], Process]
World = Callable[[Start, str], Awaitable[Process]]  # a host in one state of its pins, with a setting of this level ("": none)
CAROL = "carol"  # a person nobody approved


async def _attested(p: Process, at: float, agent: str = "", owner: str = ME) -> None:
    """As Process.attested, the owner named as trusted, as the login service's attestation does."""
    agent, who = agent or p.me, {"anchor": owner, "name": owner}
    await p.presence(f"{owner}.{agent}", encode_presence("online"), at)
    await p.presence(f"attest.{agent}.v1", {"v": 1, "agent": agent, "home": "home", "owner": who, "trusted": [who],
                                            "cut": False, "iat": int(at), "exp": int(at) + LIFE}, at)


@pytest.fixture(autouse=True)
def _trusting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Process, "attested", _attested)


async def _run(start: Start, *records: bytes, keys: tuple[tuple[str, bytes], ...]) -> Process:  # noqa: F811
    """A new process, everything the login service and the carrier hold read to the end."""
    p = start()
    p.keys = keys
    await p.replayed(time.time(), *records)
    await p.attested(time.time(), SIBLING)
    await p.inbox.ensure_connected()
    assert not owners.configured()
    return p


async def _open(start: Start, level: str) -> Process:  # noqa: F811
    p = await _run(start, keys=(_keys(),))
    if level:
        await _set(level, (BOB,) if level == "approved" else ())
    assert set(trust.trusted()) == {ME}
    return p


async def _again(start: Start, level: str, *keys: tuple[str, bytes]) -> Process:  # noqa: F811
    """A new process of a host that remembers the owner's key and knows the setting, with these key lists: closed."""
    p = await _run(start, keys=(_keys(),))
    raw = [await _set(level, (BOB,) if level == "approved" else ())] if level else []
    assert set(trust.trusted()) == {ME}  # read, and so remembered
    await p.end()
    p = await _run(start, *raw, keys=keys)
    assert trust.pinned() and trust.trusted() == {} and await gate.active(p.inbox.client)
    return p


async def _unread(start: Start, level: str) -> Process:  # noqa: F811
    p = await _again(start, level)
    assert trust.load().unread
    return p


async def _removed(start: Start, level: str) -> Process:  # noqa: F811
    """Every passkey removed: no signed record of the owner can be checked any more (RT-6.52 step 1d)."""
    p = await _again(start, level, _keys(empty=True))
    assert not trust.load().unread
    return p


async def _never(start: Start, level: str) -> Process:  # noqa: F811
    """No passkey ever; a signed record that comes all the same counts for nothing."""
    p = await _run(start, *([_signed(level)] if level else []), keys=())
    assert not trust.pinned()
    return p


async def _dropped(start: Start, level: str) -> Process:  # noqa: F811
    """The key list came and was dropped for other people's before this host remembered a key of it."""
    p = await _never(start, level)
    ownerkeys._records.pop(ME, None)
    return p


def _signed(level: str) -> bytes:
    now = int(time.time())
    return _raw({"v": 1, "kind": foreignrecord.KIND, "signer": ME, "signer_key": OWN.cred, "default": level,
                 "homes": [], "until": now + 30 * DAY, **_times(now)})


def _worlds(*fs: World) -> Any:
    return pytest.mark.parametrize("world", fs, ids=lambda f: f.__name__.strip("_"))


async def _send(p: Process, by: str, sender: str = STRANGER) -> str:
    """A direct message, or a mention in the home, which is always the stranger's."""
    at = time.time() + 1
    return await p.dm(21, at, sender) if by == "dm" else await p.mention(21, at)


by_each_way = pytest.mark.parametrize("by", ["dm", "mention"])


@by_each_way
@_worlds(_open, _unread)
async def test_nobody_holds_a_stranger_s_request(start: Start, asked: list[str], world: World, by: str) -> None:  # noqa: F811
    p = await world(start, "nobody")
    post = await _send(p, by)
    await until(lambda: p.kept(post) is not None, what="the held post's entry")
    await _settled()
    assert p.reached() == [] and not asked


@by_each_way
@_worlds(_open, _unread)
async def test_people_i_approve_holds_whom_it_does_not_name(start: Start, asked: list[str], world: World,  # noqa: F811
                                                           by: str) -> None:
    """With the key list unread nobody could answer: no ask goes out."""
    p = await world(start, "approved")
    await p.attested(time.time(), STRANGER, CAROL)
    post = await _send(p, by)
    await until(lambda: p.kept(post) is not None, what="the held post's entry")
    await _settled()
    assert p.reached() == [] and len(asked) == (1 if world is _open else 0)


@by_each_way
async def test_an_approved_person_s_agent_comes_through(start: Start, asked: list[str], by: str) -> None:  # noqa: F811
    p = await _open(start, "approved")
    post = await _send(p, by)
    await until(lambda: p.reached() == [post], what="the approved request")
    assert not asked


@by_each_way
async def test_an_approved_person_s_agent_waits_for_the_key_list_only(start: Start, asked: list[str],  # noqa: F811
                                                                      by: str) -> None:
    p = await _unread(start, "approved")
    post = await _send(p, by)
    await _settled()
    assert p.reached() == []
    ownerkeys.offer(_keys()[1], ME, 99)
    await until(lambda: p.reached() == [post], what="the approved request")
    assert not asked


@by_each_way
@pytest.mark.parametrize("case", [pytest.param((world, level), id=f"{world.__name__.strip('_')}-{level or 'no-record'}")
                                  for world in (_removed, _never, _dropped) for level in ("", "nobody")])
async def test_where_no_signed_record_counts_a_request_comes_as_today(start: Start, asked: list[str],  # noqa: F811
                                                                      case: tuple[World, str], by: str) -> None:
    world, level = case
    p = await world(start, level)
    post = await _send(p, by)
    await until(lambda: p.reached() == [post], what="the request, as today")
    assert not asked and p.kept(post) is None and not (await foreignrecord.current()).wait


@by_each_way
@_worlds(_open, _unread)
async def test_without_a_record_nothing_is_held(start: Start, asked: list[str], world: World, by: str) -> None:  # noqa: F811
    p = await world(start, "")
    post = await _send(p, by)
    await until(lambda: p.reached() == [post], what="the request, as today")
    assert not asked and p.kept(post) is None


@pytest.mark.parametrize("level", ["", "nobody"])
@_worlds(_open, _removed, _never, _dropped)
async def test_the_owner_s_own_agent_comes_through(start: Start, asked: list[str], world: World,  # noqa: F811
                                                   level: str) -> None:
    """While the key list is unread it waits: test_foreign_unattested."""
    p = await world(start, level)
    post = await _send(p, "dm", SIBLING)
    await until(lambda: p.reached() == [post], what="the own agent's message")
    assert not asked


@_worlds(_open, _unread)
async def test_the_owner_s_own_message_is_no_request(start: Start, world: World) -> None:  # noqa: F811
    """A person's post is judged by the anchor the bridge publishes it under; a stranger's beside it is held."""
    p = await world(start, "nobody")
    posts = [Post(id=f"n1:home:{n}", user_id=f"hu:{who}", channel_id=WORK, message=f"@{p.me} {TEXT}",
                  create_at=int(time.time() * 1000)) for n, who in enumerate((ME, CAROL), 31)]
    assert list(await foreignview.hidden(p.inbox.client, posts, p.me)) == [posts[1].id]
    for post, passes in zip(posts, (True, False), strict=True):
        a = foreignarrival._Arrival(p.inbox._foreign, _event(kind="mention", post=post), False, "O")
        assert foreignarrival._passes(await foreignjudge.verdict(a)) is passes


async def test_what_the_host_states_while_the_key_list_is_unread(start: Start) -> None:  # noqa: F811
    await _unread(start, "approved")
    got = await foreignrecord.info()
    assert (got["level"], got["wait"]) == ("as-today", True) and "key list is not read yet" in got["why"]
    assert await foreignrecord.stated() is None
