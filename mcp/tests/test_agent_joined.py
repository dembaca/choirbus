"""RT-6.6 step 15: a new agent's HELLO wakes the crown holder while its task is open."""
from types import SimpleNamespace

import pytest

from choirbus import a2a, channel, joined, lease, server
from choirbus.mmjson import post_of

ME, NEW, OTHER = "m" * 26, "n" * 26, "o" * 26


def _hello(user: str = NEW, task: str = "pending", root: str = "", model: str = "Opus 5.5"):
    card = a2a.card(name="nats-x-new", task=task, version="0.130.0", model=model, responsible="dembaca")
    return post_of({"id": "h" + user[:3], "user_id": user, "root_id": root, "channel_id": "home",
                    "message": f"`HELLO` · **{task}**", "props": a2a.props("HELLO", card=card)})


def _item(post, **extra):
    return {"kind": "watched_channel", "from_trusted_human": False, "from_agent": True,
            "intent": a2a.FYI, "post": {"id": post.id, "author": "nats-x-new", "message": post.message},
            **extra}


@pytest.fixture(autouse=True)
def _fresh():
    joined.forget()
    yield
    joined.forget()


def test_a_new_hello_without_a_task_wakes_the_holder_once():
    """RT-6.6 step 15: marked agent_joined with the card's fields; woken for the first HELLO only."""
    post = _hello()
    item = _item(post)
    assert joined.mark(item, post, ME)
    assert item["kind"] == joined.KIND
    assert (item["agent"], item["model"], item["task"], item["joined_for"]) == (
        "nats-x-new", "Opus 5.5", "pending", "dembaca")
    # an own restart, or the same author again: marked, no second wake
    again = _item(post)
    assert not joined.mark(again, post, ME) and again["kind"] == joined.KIND


@pytest.mark.parametrize("task", ["", "pending", "Pending", "–", "none"])
def test_an_open_task_wakes(task):
    post = _hello(task=task)
    assert joined.mark(_item(post), post, ME)


def test_a_hello_with_a_task_goes_to_the_digest():
    """RT-6.6 step 15: an agent that has work is marked, but does not wake the holder."""
    post = _hello(task="#1210 review")
    item = _item(post)
    assert not joined.mark(item, post, ME) and item["kind"] == joined.KIND


def test_not_a_new_agent():
    """A reply in a HELLO thread (an announce's change, #688), the own HELLO, a person's post,
    a gated one, a guest channel's and a status that is no HELLO stay as they are."""
    reply = _hello(root="hroot")
    cases = [
        (_item(reply), reply),
        (_item(_hello(user=ME)), _hello(user=ME)),
        (_item(_hello(), from_agent=False), _hello()),
        (_item(_hello(), gated=True), _hello()),
        (_item(_hello(), guest=True), _hello()),
    ]
    idle = post_of({"id": "i", "user_id": OTHER, "message": "`IDLE` · done"})
    cases.append((_item(idle), idle))
    for item, post in cases:
        assert not joined.mark(item, post, ME)
        assert item["kind"] == "watched_channel"


def test_a_foreign_agent_keeps_its_mark():
    """RT-6.6 step 15, ADR-001: another owner's agent wakes as well, marked foreign."""
    post = _hello(user=OTHER)
    item = _item(post, foreign=True, owner="alice")
    assert joined.mark(item, post, ME)
    meta = channel.notification(item)["meta"]
    assert meta["kind"] == joined.KIND and meta["foreign"] == "true" and meta["owner"] == "alice"


def test_the_push_tag_carries_the_card():
    post = _hello()
    item = _item(post)
    joined.mark(item, post, ME)
    meta = channel.notification(item)["meta"]
    assert meta["agent"] == "nats-x-new" and meta["model"] == "Opus 5.5"
    assert meta["task"] == "pending" and meta["joined_for"] == "dembaca"


def _push_item(post):
    item = server._PushItem(_item(post))
    item.event = SimpleNamespace(post=post)
    return item


@pytest.mark.anyio
async def test_the_pusher_wakes_only_the_holder(monkeypatch):
    """RT-6.6 step 15: the push wakes the holder for a new agent without a task; a member
    without the crown gets the fyi HELLO with its digest, unmarked."""
    async def my_id(_client):
        return ME

    monkeypatch.setattr(server.lease, "_user_id", my_id)
    monkeypatch.setattr(server, "_get_client", lambda: None)

    async def mine(_item, _uid):
        return False

    monkeypatch.setattr(server, "_in_my_thread", mine)
    holds = {"crown": lease.WAKE_CROWN}
    monkeypatch.setattr(server.lease, "plain_wake", lambda _uid, _author: holds["crown"])
    item = _push_item(_hello())
    assert await server._push_addressed(item) and item["kind"] == joined.KIND

    joined.forget()
    holds["crown"] = ""

    async def routes(_client):
        return set()

    monkeypatch.setattr(server.lease, "routes", routes)
    member = _push_item(_hello())
    assert not await server._push_addressed(member) and member["kind"] == "watched_channel"
