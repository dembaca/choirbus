"""#1310: sessions still running with the old host key when another one rotated it meet a login
fetched afterwards. The login service accepts it (no token is bound to a host key, and a copied
key is only reported), so one approval still serves them all, until they restart with the new key
(RT-6.34 step 10). The session that rotated keeps its login in memory and takes none."""

import httpx
from test_login import Script, stored
from test_login_rotate import _host

from choirbus import keystore, login, natsbus


async def test_running_sessions_with_the_old_key_share_one_new_approval():
    store, script, clock = keystore.Ephemeral(), Script(device_errors=()), [1000.0]
    rotator, one, two = (_host(store, httpx.MockTransport(script), clock) for _ in range(3))
    for lg in (rotator, one, two):
        await lg.access_token()
    old_keys = one.nkey().public_key, two.nkey().public_key
    assert await rotator.rotate() == login.ROTATED
    fresh = _host(store, httpx.MockTransport(script), clock)  # restarted: the new key
    clock[0] += natsbus.RENEW_SEC
    await fresh.access_token()
    await one.access_token()
    await two.access_token()
    assert script.device_requests == 2 and script.revoked == []  # one approval after the rotate
    assert (one.nkey().public_key, two.nkey().public_key) == old_keys
    assert fresh.nkey().public_key not in old_keys


async def test_the_session_that_rotated_picks_up_no_stored_login():
    store, script = keystore.Ephemeral(), Script(device_errors=())
    rotator = _host(store, httpx.MockTransport(script))
    await rotator.access_token()
    await rotator.rotate()
    await _host(store, httpx.MockTransport(script)).access_token()
    kept = stored(store)
    rotator._ok = False  # as after a failed refresh: the watch would read the store
    await rotator.pick_up()
    assert stored(store) == kept and script.refreshed == []
