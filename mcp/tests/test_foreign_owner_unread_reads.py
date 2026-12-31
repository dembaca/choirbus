"""RT-6.63 steps 4 and 5 while the attestation is read and the owner's key list is not, on a host that names no trusted
humans: what the agent reads (`foreignview.hidden` and what counts by it) is what the push holds, and the owner's own
messages wait on neither way."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import pytest
from fakes import WORK
import test_foreign_unattested as unattested
from test_foreigngate import proven
from test_foreign_unattested import BOB, ME, SIBLING, STRANGER, TEXT, Process, _keys, _settled, _with_keys
from test_natsbus import until
from test_people_over_nats import _hu_reply

from choirbus import a2a, foreignarrival, foreignask, foreignentry, foreignhold, foreignrecord, foreignview, ownerkeys, unread
from choirbus.model import Post
from choirbus.natsbus import DM_SINCE
from choirbus.websocket_inbox import ClassifiedEvent

start, asked = unattested.start, unattested.asked  # the fixtures
BRIDGE = "b" * 26
MM = "m" * 23


async def _unread(start: Callable[[], Process], monkeypatch: pytest.MonkeyPatch) -> Process:
    """A process that knows a setting, its attestation read, the key list not; no read may fail its judgement."""
    p, _raw = await _with_keys(start, time.time(), ())
    p.inbox.in_my_thread = _mine
    real = foreignview._hidden

    async def judged(*a: Any) -> dict[str, str]:
        try:
            return await real(*a)
        except Exception as exc:
            raise SystemError("the judgement failed") from exc
    monkeypatch.setattr(foreignview, "_hidden", judged)
    monkeypatch.setattr(foreignview, "_in_doubt", lambda *_a: pytest.fail("the judgement failed"))
    return p


async def _mine(_item: Any, _uid: str, **_kw: Any) -> bool:
    return True


def _post(n: int, uid: str, message: str = TEXT, **kw: Any) -> Post:
    return Post(id=kw.pop("id", f"n1:home:{n}"), channel_id=WORK, user_id=uid, message=message,
                create_at=int(time.time() * 1000) + n, **kw)


def _page(p: Process, uid: str) -> list[Post]:
    """A mention, a direct message, a reply in the agent's own thread and a system reply by `uid`; the root last."""
    return [_post(11, uid, f"@{p.me} {TEXT}"), _post(12, uid, id=f"n1:{DM_SINCE}:12"), _post(13, uid, root_id="n1:home:10"),
            _post(14, uid, f"@{p.me} {TEXT}", props={a2a.system_key(): True}), _post(10, p.me, "my question")]


def _copy(p: Process, n: int, of: str) -> Post:
    return _post(n, BRIDGE, f"@{p.me} {TEXT}", id=f"{MM}{n:03d}", props={f"{a2a.user_prefix()}nats_id": of})


async def _hidden(p: Process, posts: list[Post]) -> list[str]:
    return list(await foreignview.hidden(p.inbox.client, posts, p.me))


@pytest.mark.parametrize("who", [STRANGER, "hu:bob"], ids=["agent", "person"])
async def test_every_read_hides_what_the_push_holds(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch, who: str) -> None:
    p = await _unread(start, monkeypatch)
    page = _page(p, who)
    assert sorted(await _hidden(p, page)) == sorted(q.id for q in page[:4])
    shown = await foreignview.shown(p.inbox.client, page, p.me)
    assert [TEXT in q.message for q in shown] == [False] * 5 and shown[4].message == "my question"
    assert [q.id for q in await unread._not_held(p.inbox.client, page, p.me)] == [page[4].id]  # what waits for the agent
    thread = [page[4], page[2]]                                                               # get_thread
    assert list(await foreignview.hidden(p.inbox.client, thread, p.me, whole=True)) == [page[2].id]


async def test_a_bridge_s_copy_reads_as_its_post(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    p = await _unread(start, monkeypatch)
    known, strange = _post(20, STRANGER, f"@{p.me} {TEXT}"), _copy(p, 31, "n1:home:99")
    copy = _copy(p, 30, known.id)
    proven(p.inbox.client, copy, of=(known,))
    got = await foreignview.hidden(p.inbox.client, [known, copy, strange], p.me)
    assert got[known.id] == got[copy.id] == STRANGER and got[strange.id] == foreignview.COPY_WHO
    mine = _post(21, f"hu:{ME}", f"@{p.me} {TEXT}")
    own = _copy(p, 32, mine.id)
    proven(p.inbox.client, own, of=(mine,))
    assert await _hidden(p, [mine, own]) == []


# --- the owner's own messages -------------------------------------------------------------------------------------

async def _says(p: Process, n: int, anchor: str, how: str) -> str:
    """A person's post, and its id: a mention as the bridge publishes it, the others (a direct message, a reply in the
    agent's own thread) as the inbox classifies them."""
    post, at = f"{MM}{n:03d}", time.time()
    if how == "mention":
        body = {"v": 1, "kind": "post", "mm": post, "name": "someone", "text": f"@{p.me} {TEXT}"}
        await p.bus._on_person_deliver("home", f"bus.hu.home.{anchor}", _hu_reply(p.me, "home", n, n, at),
                                       json.dumps(body).encode())
        return post
    event = ClassifiedEvent(kind="dm" if how == "dm" else "channel",
                            post=_post(n, f"hu:{anchor}", id=post, root_id="" if how == "dm" else "n1:home:10"))
    await p.inbox._classified(event, "D" if how == "dm" else None)
    return post


HOWS = ["mention", "dm", "reply"]


@pytest.mark.parametrize("how", HOWS)
async def test_the_owner_s_own_message_goes_on_as_today(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """The bridge names the person by the anchor the host's own login has. It is passed as today: no request ok, no
    trusted human, nothing kept."""
    p = await _unread(start, monkeypatch)
    post = await _says(p, 2, ME, how)
    await until(lambda: p.reached() == [post], what="the owner's own message")
    [event] = [e for e in p.inbox._waiting() if e.post.id == post]
    assert not event.request_ok and await p.port.trusted_humans() == {}
    assert foreignhold.held_for(p.me) == {} and not asked
    assert await _hidden(p, [event.post]) == []


WAITS = {"another person": ("bob", ME), "bound to nobody": ("-", ME), "own login not known": (ME, ""),
         "both nobody": ("-", "-")}  # who writes, and the own login


@pytest.mark.parametrize("case", [(*who, how) for who in WAITS.values() for how in HOWS],
                         ids=[f"{name}-{how}" for name in WAITS for how in HOWS])
async def test_another_person_s_message_waits(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch, case: tuple[str, str, str]) -> None:
    who, login, how = case
    p = await _unread(start, monkeypatch)
    assert (await foreignarrival.in_force()).wait
    monkeypatch.setattr(ownerkeys, "own_login", lambda: login)
    monkeypatch.setattr(foreignrecord, "_known", lambda *_a: True)  # the note was found by the login
    post = await _says(p, 2, who, how)
    await _settled()
    assert p.reached() == [] and not asked
    assert await _hidden(p, [_post(3, f"hu:{who}", f"@{p.me} {TEXT}")]) == ["n1:home:3"]
    assert post in foreignhold.held_for(p.me) or p.inbox._foreign._unkept


async def test_an_agent_of_the_owner_and_an_author_nobody_can_name_wait_on_the_read_paths(
        start: Callable[[], Process], monkeypatch: pytest.MonkeyPatch) -> None:
    p = await _unread(start, monkeypatch)
    await p.attested(time.time() + 1, SIBLING)
    page = _page(p, SIBLING)
    assert sorted(await _hidden(p, page)) == sorted(q.id for q in page[:4])
    odd = [_post(1, ""), _post(2, ME), _post(3, f"hu:{ME}", from_webhook=True), _post(4, f"hu:{ME}")]
    assert await foreignask.strangers(p.inbox.client, odd) == [True, True, True, False]


async def test_the_dotted_and_the_token_spelling_of_the_own_login_are_one(
        start: Callable[[], Process], monkeypatch: pytest.MonkeyPatch) -> None:
    p = await _unread(start, monkeypatch)
    monkeypatch.setattr(ownerkeys, "own_login", lambda: "a.lice")
    monkeypatch.setattr(foreignrecord, "_known", lambda *_a: True)
    assert await _hidden(p, [_post(3, "hu:a~lice", f"@{p.me} {TEXT}"), _post(4, "hu:a.lice", f"@{p.me} {TEXT}")]) == []


async def test_a_held_post_of_the_own_login_is_not_freed_by_it(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry kept before (held, with its ask) stays: that the own login wrote it frees nothing."""
    p = await _unread(start, monkeypatch)
    post = _post(5, f"hu:{ME}", f"@{p.me} {TEXT}", id=f"{MM}005")
    held = foreignentry.Held(post=post.id, root="", channel=WORK, kind="mention", source="person", who=ME, anchor=ME,
                             home="home", agent=p.me, at=int(time.time()), post_at=post.create_at, ask="n1:home:800",
                             **foreignentry.as_read(post))
    assert foreignhold.hold(held)
    assert await p.inbox._foreign._held_again(held, post, False) == foreignarrival.LATER
    kept = foreignhold.held_for(p.me)[post.id]
    assert not kept.released and kept.ask == "n1:home:800" and p.reached() == [] and not asked
    assert await _hidden(p, [post]) == [post.id]


async def test_once_the_key_list_is_read_the_owner_is_the_trusted_human_again(
        start: Callable[[], Process], asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    p = await _unread(start, monkeypatch)
    ownerkeys.offer(_keys()[1], ME, 99)
    assert list(await p.port.trusted_humans()) == [f"hu:{ME}"]
    page = _page(p, f"hu:{ME}")
    assert await _hidden(p, page) == [] and len(await _hidden(p, _page(p, f"hu:{BOB}"))) == 4
