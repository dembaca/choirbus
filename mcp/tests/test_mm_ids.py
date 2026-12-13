"""Ids and names an agent or a hook passes are checked before they reach a path or a record's URL
(#81): a bad one is refused."""

from __future__ import annotations


import json

import httpx
import pytest
from fakes import FakeChat

from choirbus import hookapi, server
from choirbus.ids import InvalidId, mm_id, mm_name

ME = "m" * 26
BAD = ["../users/me", "abc", "%2e%2e", "a" * 12 + "/" + "b" * 13, "A" * 26, "a" * 25 + "\n", ""]


def test_ids_and_names():
    assert mm_id("a1" * 13, "post") == "a1" * 13
    for bad in BAD:
        with pytest.raises(InvalidId, match="invalid post id"):
            mm_id(bad, "post")
    for good in ("ai-agents", "agents-stats", "agent.x_1", f"{ME}__{'n' * 26}", "Town-Square"):
        assert mm_name(good, "channel") == good
    for bad in ("..", "a/b", "a..b", "a?b", "a#b", "a%2f", "a b", "-x", "", "x" * 65):
        with pytest.raises(InvalidId, match="invalid channel name"):
            mm_name(bad, "channel")


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [b for b in BAD[:4] if b != "abc"])  # "abc" is a name (RT-6.22)
async def test_the_tools_refuse_a_bad_id(bad, monkeypatch):
    """The refusal sits in the tools (server.py), before any call on the port."""
    chat = FakeChat()
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    for out in (await server.get_thread(bad), await server.reply_in_thread(bad, "ACK · ok"),
                await server.list_recent(channel_id=bad), await server.resolve_ask(bad),
                await server.post_message("hi", channel_id=bad),
                await server.post_message("hi", root_id=bad),
                await server.post_message("hi", to="../agent-x"),
                await server.ask_human("ok?", human="dembaca", root_id=bad)):
        assert json.loads(out)["refused"].startswith("invalid ")
    assert chat.posted == [] and chat.calls == []


@pytest.mark.asyncio
async def test_the_hook_api_answers_400_before_any_request():
    """A channel name the key sends is checked before the port is asked (the 400 is the hook API's)."""
    chat = FakeChat()

    async def get():
        return chat

    api = hookapi.HookAPI(get)
    await api.start(write_file=False)
    try:
        async with httpx.AsyncClient(base_url=api.endpoint,
                                     headers={"Authorization": f"Bearer {api.key}"}) as h:
            for route in ("/v1/posts",):
                r = await h.get(route, params={"channel": "../users/me"})
                assert (r.status_code, r.json()) == (400, {"error": "invalid channel name"})
    finally:
        await api.close()
    assert chat.posted == [] and chat.calls == []
