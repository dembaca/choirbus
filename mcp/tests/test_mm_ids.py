"""Ids and names an agent or a hook passes are checked before they reach a path or a record's URL
(#81): a bad one is refused."""

from __future__ import annotations


import json
import os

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


class _Spy(FakeChat):
    """Every call on the port is recorded: a refused id must reach none."""

    def __getattribute__(self, name):
        attr = super().__getattribute__(name)
        if callable(attr) and not name.startswith("_") and name not in ("agents",):
            seen = super().__getattribute__("seen")

            def spied(*a, **k):
                seen.append(name)
                return attr(*a, **k)

            return spied
        return attr


def _spy() -> _Spy:
    chat = _Spy()
    chat.seen = []  # type: ignore[attr-defined]
    return chat


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [b for b in BAD[:4] if b != "abc"])  # "abc" is a name (RT-6.22)
async def test_the_tools_refuse_a_bad_id(bad, monkeypatch):
    """The refusal sits in the tools (server.py), before any call on the port."""
    chat = _spy()
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    chat.seen.clear()
    for out in (await server.get_thread(bad), await server.reply_in_thread(bad, "ACK · ok"),
                await server.list_recent(channel_id=bad), await server.resolve_ask(bad),
                await server.post_message("hi", channel_id=bad),
                await server.post_message("hi", root_id=bad),
                await server.post_message("hi", to="../agent-x"),
                await server.ask_human("ok?", human="dembaca", root_id=bad)):
        assert json.loads(out)["refused"].startswith("invalid ")
    # only the name check of a DM partner reaches the port (it refuses there, as the port does)
    assert set(chat.seen) <= {"direct_channel_with_bot"} and chat.posted == []


class _BadHome(_Spy):
    """A host that passed a bad home id: the port's work channel is the id the way the old
    adapter read it (mm_id on CB_MM_PROJECT_CHANNEL_ID)."""

    async def work_channel_id(self) -> str:
        return mm_id(os.environ["CB_MM_PROJECT_CHANNEL_ID"], "channel")


@pytest.mark.asyncio
async def test_the_hook_api_answers_400_before_any_request(monkeypatch):
    """InvalidId from the port is a 400 on both routes, and a bad channel name the key sends is
    refused before the port is asked at all."""
    chat = _BadHome()
    chat.seen = []  # type: ignore[attr-defined]
    monkeypatch.setenv("CB_MM_PROJECT_CHANNEL_ID", "../users/me")

    async def get():
        return chat

    api = hookapi.HookAPI(get)
    await api.start(write_file=False)
    try:
        async with httpx.AsyncClient(base_url=api.endpoint,
                                     headers={"Authorization": f"Bearer {api.key}"}) as h:
            for route in ("/v1/posts", "/v1/last-post"):
                r = await h.get(route)
                assert (r.status_code, r.json()) == (400, {"error": "invalid channel id"})
            chat.seen.clear()
            r = await h.get("/v1/posts", params={"channel": "../users/me"})
            assert (r.status_code, r.json()) == (400, {"error": "invalid channel name"})
            assert [n for n in chat.seen if n not in ("work_channel_id",)] == []
    finally:
        await api.close()
    assert chat.posted == []
