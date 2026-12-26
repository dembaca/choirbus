"""bus_info off the bus says so instead of failing (RT-6.1, step 3); while the no-bot decision
is open it names the login it waits for, and once the decision needs a bot it gives the reason
(#427)."""

import asyncio
import json

from choirbus import compose, identity, login, server


class _NoBotClient:
    """A client without a Mattermost bot: get_me raises, as client.py does without a token."""

    work_channel_name = "ai-agent-bus-dev"
    guest_channel_names: tuple[str, ...] = ()
    channel_name = ""

    async def get_me(self):
        raise RuntimeError("bot token required (outside a corral sandbox: session_start or "
                           "CB_MM_BOT_TOKEN)")


def test_off_the_bus(monkeypatch):
    for var in ("CB_MM_CHAT_URL", "CB_MM_CHAT_URL", "CB_MM_BOT_TOKEN", "CB_MM_BOT_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(server, "_client", None)
    out = json.loads(asyncio.run(server.bus_info()))
    assert out["on_bus"] is False and out["version"] == server.VERSION
    assert "the session has no home" in out["reason"]  # #1326: no lobby is assumed
    assert server._client is None


def test_while_the_no_bot_decision_is_open_it_says_the_login_is_awaited(monkeypatch):
    """#427 point 4: while the NATS bus is not up (no name yet) there is a login in flight, so bus_info
    says that instead of a generic text that sent the smoke test looking for a missing token."""
    identity.reset()
    monkeypatch.setattr(server, "_client", _NoBotClient())
    monkeypatch.setattr(compose, "has_nats_side", lambda client: True)
    running = login.Login(login.Settings("https://kc.example/realms/r", "agent-bus"), store=None)
    monkeypatch.setattr(login, "current", lambda: running)  # a login runs (#1275: only then)
    try:
        out = json.loads(asyncio.run(server.bus_info()))
    finally:
        identity.reset()
    assert out["on_bus"] is False
    assert out["reason"].startswith("waiting for the NATS login")
