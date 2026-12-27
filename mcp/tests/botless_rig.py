"""The bot-less world of plan B piece 14c-2b: the hook API, status and heartbeat without a token (RT-6.17, RT-6.18 step 13)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from test_crown_nats import HOME, NAME_ME, World, claimant
from test_nats_port import FakeNats

from choirbus import hookapi, identity, lease, natsbus


HOME_ID = "h" * 26

# What the Mattermost adapter would read or write: none of it for a session without a bot.
MATTERMOST = ("get_me", "account_created", "member_channels", "set_presence", "set_custom_status",
              "clear_custom_status", "channel_users", "presences", "direct_channel_with_bot",
              "dm_partner", "get_channel", "channel_posts", "list_recent", "post", "post_sync",
              "get_channel_id", "work_channel_id", "guest_channel_ids", "lobby_channel_id",
              "reactions", "upload_file", "post_channel_id", "channel_header", "set_channel_header",
              "get_thread", "add_reaction", "view_channel")


def forbid(inner: Any) -> list[str]:
    """Every Mattermost call of `inner` fails and is logged; returns the log."""
    calls: list[str] = []

    def failing(name: str) -> Any:
        async def call(*_a: Any, **_kw: Any) -> Any:
            calls.append(name)
            raise RuntimeError(f"a Mattermost call without a bot: {name}")
        return call

    for name in MATTERMOST:
        setattr(inner, name, failing(name))
    return calls


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    identity.reset()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("CB_MM_BOT_USER_ID", raising=False)
    monkeypatch.delenv("CB_MM_BOT_USER_ID", raising=False)
    monkeypatch.setattr(lease, "_beat_off", "")
    monkeypatch.setattr(lease, "_beat_warned", False)
    yield
    identity.reset()


class BotLess:
    """test_crown_nats's world with every plan B piece on, decided without a bot: no token, no
    registrar session, every Mattermost call failing (`calls`)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world = World()
        self.port, self.inner, f = self.world.port, self.world.inner, self.world.fake
        self.fake: FakeNats = f

        async def channel_ids(_timeout: float) -> dict[str, str]:
            return {HOME: HOME_ID}

        monkeypatch.setattr(f, "member_names", lambda ch: sorted(n for c, n in f.members if c == ch),
                            raising=False)
        monkeypatch.setattr(f, "card_of", lambda n: natsbus.PresenceCard(), raising=False)
        monkeypatch.setattr(f, "bot_record", lambda n: None, raising=False)
        monkeypatch.setattr(f, "wait_channel_ids", channel_ids, raising=False)

    async def ready(self) -> BotLess:
        await self.world.prime()
        claimant(self.fake, NAME_ME, 5)  # no bot id: the name alone
        self.inner.registrar.session = None
        self.inner.token = None
        self.calls = forbid(self.inner)
        identity.settle(self.port)  # the key and the open login asks, as the server's start does
        assert identity.key_now(self.port) == NAME_ME
        return self


@pytest.fixture
async def bl(monkeypatch: pytest.MonkeyPatch) -> BotLess:
    return await BotLess(monkeypatch).ready()


@pytest.fixture
async def serve() -> Any:
    """serve(client) -> (HookAPI, httpx client with its key); closed afterwards."""
    made: list[tuple[hookapi.HookAPI, httpx.AsyncClient]] = []

    async def start(client: Any) -> tuple[hookapi.HookAPI, httpx.AsyncClient]:
        async def get() -> Any:
            return client

        a = hookapi.HookAPI(get)
        await a.start(write_file=False)
        h = httpx.AsyncClient(base_url=a.endpoint, headers={"Authorization": f"Bearer {a.key}"})
        made.append((a, h))
        return a, h

    yield start
    for a, h in made:
        await h.aclose()
        await a.close()
