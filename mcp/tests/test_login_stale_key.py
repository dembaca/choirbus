"""#1310: a session whose host key another session rotated meets a login fetched afterwards.
The rotate took that key out of use: no login may be bound to it again (RT-6.34 step 10)."""

import httpx
import pytest
from test_login import Script, stored
from test_login_rotate import _host

from choirbus import keystore, login


async def test_a_stale_key_does_not_take_a_login_fetched_after_the_rotate():
    store, script = keystore.Ephemeral(), Script(device_errors=())
    waiting = _host(store, httpx.MockTransport(script))
    old_key = waiting.nkey().public_key  # loaded before the rotate, as a waiting session has it
    assert await _host(store).rotate() == login.ROTATED
    fresh = _host(store, httpx.MockTransport(script))
    assert fresh.nkey().public_key != old_key
    await fresh.access_token()
    with pytest.raises(login.LoginError, match="host key was rotated"):
        await waiting.access_token()
    assert script.refreshed == [] and script.device_requests == 1
    assert stored(store) == "refresh-secret-1" and waiting.nkey().public_key == old_key
