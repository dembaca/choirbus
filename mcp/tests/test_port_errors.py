"""Errors of the chat port, typed (arc42 §5, NATS phase 2): a channel that is
not there or not the bot's comes over `ChatPort` as `model.NotFound` or
`model.NotAllowed`, never as an HTTP status. The hook API keys its 400 and 403
on those, so a later adapter without httpx keeps them."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from fakes import FakeChat

from choirbus import hookapi
from choirbus.model import NotFound

Handler = Callable[[httpx.Request], httpx.Response]
TEAM = "t" * 26
HOME = "h" * 26
CHAN = "c" * 26


async def test_the_hook_api_answers_a_missing_channel_by_its_type():
    """(3) `_channel` turns the port's NotFound into the same 400 as before,
    with no look at an HTTP status, and lets any other failure through."""
    class Missing:
        async def get_channel_id(self, name=None, team_name=None):
            raise NotFound(f"no channel {name}")

    class Broken(Missing):
        async def get_channel_id(self, name=None, team_name=None):
            raise RuntimeError("down")

    with pytest.raises(hookapi.BadRequest, match="no channel guest-x in the team") as caught:
        await hookapi._channel(Missing(), "guest-x")
    assert isinstance(caught.value.__cause__, NotFound)
    with pytest.raises(RuntimeError):
        await hookapi._channel(Broken(), "guest-x")


async def test_the_hook_api_refuses_a_channel_not_the_bots_by_its_type(monkeypatch):
    """(3) `upload_channel` refuses any channel that is not watched with a 403 and asks the chat
    nothing (a DM of the bot is Mattermost's, and no session has a bot, ADR-032)."""
    async def watched(client):
        return set()

    monkeypatch.setattr(hookapi, "watched", watched)
    c = FakeChat()
    c.missing_channels.add(CHAN)
    with pytest.raises(hookapi.Forbidden, match="not the home, a guest channel or the lobby"):
        await hookapi.upload_channel(c, CHAN)
