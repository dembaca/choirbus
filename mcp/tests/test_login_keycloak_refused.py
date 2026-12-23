"""#1317 against a real Keycloak (RT-6.34 step 5): a refused token is dropped, no longer revoked, so a
refused approval leaves the approver's other logins of the same signed-in browser session running.
Needs docker and MM_TEST_KEYCLOAK=1, as `test_login_keycloak.py`, whose fixture and helpers it uses."""

import asyncio

import httpx
import pytest
import test_login_keycloak
from test_login_keycloak import (
    CLIENT,
    SSO,
    Human,
    Recorder,
    _authorize_url,
    _Browser,
    _code_of,
    _exchange,
    _pkce,
    _refresh,
    _revoke_at_keycloak,
    _sid,
    _sign_in,
    make,
    stored,
)

from choirbus import keystore, login

pytestmark = pytest.mark.keycloak
issuer = test_login_keycloak.issuer  # the module's Keycloak container, a fixture of its own here


# #1317: a refused token is dropped, no longer revoked. Each approver's browser is signed in to the
# realm first (the console's sign-in, the standard flow's client): only then do the device approvals
# in it join one Keycloak session, which the revocation used to end. A second browser, signed in too,
# is the contrast.

LOOPBACK = "http://127.0.0.1:49152/callback"


async def _signed_in_browser(issuer: str, http: httpx.AsyncClient, user: str, *, keep: bool = False
                             ) -> tuple[_Browser, str]:
    """A browser signed in to the realm as `user` (the console's sign-in, as in
    `_two_stores_one_browser`), and with `keep` the refresh token of an online sign-in of the same
    client in that browser session (no offline_access asked), else ""."""
    browser = _Browser(http)
    await _sign_in(browser, _authorize_url(issuer, LOOPBACK, _pkce()[1], "console", SSO), LOOPBACK, user)
    if not keep:
        return browser, ""
    verifier, challenge = _pkce()
    url = _authorize_url(issuer, LOOPBACK, challenge, "online", SSO).replace("+offline_access", "")
    back, _ = await _sign_in(browser, url, LOOPBACK, user)
    resp = await _exchange(issuer, _code_of(back), LOOPBACK, verifier, client=SSO)
    assert resp.status_code == 200, resp.text
    return browser, resp.json()["refresh_token"]


async def _own_logins(issuer: str, browser: _Browser, user: str, client: str, n: int = 2) -> list[str]:
    """`n` good logins of `user`'s own agents, approved in `browser`: their refresh tokens."""
    tokens = []
    for _ in range(n):
        store = keystore.Ephemeral()
        await make(issuer, store, user, Human(user, browser=browser), client=client).access_token()
        token = stored(store, issuer, human=user, client=client)
        assert token
        tokens.append(token)
    return tokens


async def _codes(issuer: str, tokens: list[str], client: str) -> list[int]:
    return [(await _refresh(issuer, t, client)).status_code for t in tokens]


@pytest.mark.parametrize("client", [CLIENT, SSO])
async def test_a_wrong_human_approval_leaves_the_approvers_other_logins_of_the_browser_session(issuer, client):
    """#1317 case a: alice approves, in her signed-in browser, a login that waits for mallory
    (`WrongHuman`). Nothing is revoked, so alice's own logins of that browser session keep refreshing,
    as does that of her other browser, and so does the dropped token. The revocation sent until
    0.132.0 ends the logins of that browser session, not the other one's."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, _ = await _signed_in_browser(issuer, http, "alice")
        mine = await _own_logins(issuer, browser, "alice", client)
        other, _ = await _signed_in_browser(issuer, http, "alice")
        elsewhere = await _own_logins(issuer, other, "alice", client, 1)
        rec = Recorder()
        lg = make(issuer, keystore.Ephemeral(), "mallory", Human("alice", browser=browser), client=client,
                  http=httpx.AsyncClient(transport=rec))
        with pytest.raises(login.WrongHuman):
            await lg.access_token()
    assert rec.revoked == [] and len(rec.issued) == 1
    refused = rec.issued[0]
    assert {_sid(t) for t in mine} == {_sid(refused)} != {_sid(elsewhere[0])}
    assert await _codes(issuer, mine + elsewhere + [refused], client) == [200, 200, 200, 200]
    await _revoke_at_keycloak(issuer, refused, client)
    assert await _codes(issuer, mine + elsewhere, client) == [400, 400, 200]


async def test_an_approver_without_the_role_gets_no_token_so_nothing_is_revoked(issuer):
    """#1317 case b, a person without the realm role: Keycloak itself issues no offline token to nora
    (`not_allowed`), so the host gets nothing to refuse or revoke (`NoRole` is never reached), and her
    sign-ins of the client in that browser session and in another one keep refreshing."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, console = await _signed_in_browser(issuer, http, "nora", keep=True)
        _, other_console = await _signed_in_browser(issuer, http, "nora", keep=True)
        rec = Recorder()
        lg = make(issuer, keystore.Ephemeral(), "nora", Human("nora", browser=browser), client=SSO,
                  http=httpx.AsyncClient(transport=rec))
        with pytest.raises(login.LoginError, match="not_allowed") as refused:
            await lg.access_token()
    assert not isinstance(refused.value, login.NoRole)
    assert rec.revoked == []
    assert await _codes(issuer, [console, other_console], SSO) == [200, 200]


# A client whose tokens carry no realm roles (no `roles` scope): every token of it is refused with
# `NoRole`, so a person has no good login of it; what its revocation can reach is their logins of
# other clients in the same browser session.
NOROLES = "agent-bus-noroles"


async def test_a_no_role_approval_is_dropped_and_leaves_the_approvers_logins_of_the_browser_session(issuer):
    """#1317 case b, a token without the realm role: alice approves, in her signed-in browser, a login
    of a client without the `roles` scope (`NoRole`). Nothing is revoked; her own logins of
    `agent-bus-sso` in the same Keycloak session keep refreshing, as does that of her other browser.
    The revocation sent until 0.132.0 ended only its own client there."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, _ = await _signed_in_browser(issuer, http, "alice")
        mine = await _own_logins(issuer, browser, "alice", SSO)
        other, _ = await _signed_in_browser(issuer, http, "alice")
        elsewhere = await _own_logins(issuer, other, "alice", SSO, 1)
        rec = Recorder()
        lg = make(issuer, keystore.Ephemeral(), "alice", Human("alice", browser=browser), client=NOROLES,
                  http=httpx.AsyncClient(transport=rec))
        with pytest.raises(login.NoRole):
            await lg.access_token()
    assert rec.revoked == [] and len(rec.issued) == 1
    refused = rec.issued[0]
    assert {_sid(t) for t in mine} == {_sid(refused)} != {_sid(elsewhere[0])}
    assert await _codes(issuer, mine + elsewhere, SSO) == [200, 200, 200]
    assert (await _refresh(issuer, refused, NOROLES)).status_code == 200
    await _revoke_at_keycloak(issuer, refused, NOROLES)
    assert await _codes(issuer, mine + elsewhere, SSO) == [200, 200, 200]
    assert (await _refresh(issuer, refused, NOROLES)).status_code == 400


@pytest.mark.parametrize("after", ["held", "rotated"])
async def test_a_dialog_code_while_a_login_is_held_is_refused_and_revokes_nothing(issuer, tmp_path, monkeypatch,
                                                                                  after):
    """#1317 case c: the dialog's sign-in (`take_code`), in the same signed-in browser, while the
    login holds a token or after a rotate: refused, and nothing is revoked, so alice's other logins
    of that browser session, and of another one, keep refreshing."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, _ = await _signed_in_browser(issuer, http, "alice")
        rec = Recorder()
        first = make(issuer, keystore.HostFile(tmp_path / "one"), "alice", Human("alice", browser=browser),
                     nkey="host", client=SSO, http=httpx.AsyncClient(transport=rec))
        await first.access_token()
        mine = await _own_logins(issuer, browser, "alice", SSO)
        other, _ = await _signed_in_browser(issuer, http, "alice")
        elsewhere = await _own_logins(issuer, other, "alice", SSO, 1)
        if after == "rotated":
            assert await first.rotate() == login.ROTATED
            while first._rotate_tasks:
                await asyncio.gather(*first._rotate_tasks, return_exceptions=True)
        verifier, challenge = _pkce()
        back, _ = await _sign_in(browser, _authorize_url(issuer, LOOPBACK, challenge, "dialog", SSO), LOOPBACK,
                                 "alice")
        with pytest.raises(login.LoginError) as refused:
            await first.take_code(_code_of(back), LOOPBACK, verifier)
    assert str(refused.value) == (login.ROTATED_RESTART if after == "rotated" else "already signed in")
    assert rec.revoked == []
    assert len({_sid(t) for t in mine}) == 1
    assert await _codes(issuer, mine + elsewhere, SSO) == [200, 200, 200]


async def test_the_lifetimes_a_dropped_refused_token_has(issuer):
    """#1317: a refused refresh token is an offline one with no `exp`, so it lasts as long as its
    offline session: the realm's idle timeout (30 days here, no maximum); its access token 300 s."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, _ = await _signed_in_browser(issuer, http, "alice")
        rec = Recorder()
        lg = make(issuer, keystore.Ephemeral(), "mallory", Human("alice", browser=browser), client=SSO,
                  http=httpx.AsyncClient(transport=rec))
        with pytest.raises(login.WrongHuman):
            await lg.access_token()
        base = issuer.rsplit("/realms/", 1)[0]
        admin = (await http.post(f"{base}/realms/master/protocol/openid-connect/token", data={
            "grant_type": "password", "client_id": "admin-cli", "username": "admin",
            "password": "admin-test-only"})).json()["access_token"]
        realm = (await http.get(f"{base}/admin/realms/bus", headers={"Authorization": f"Bearer {admin}"})).json()
    assert rec.revoked == []
    claims = login.payload_of(rec.issued[0])
    print(f"#1317 lifetimes: refresh typ={claims.get('typ')} exp={claims.get('exp')} "
          f"offlineSessionIdleTimeout={realm.get('offlineSessionIdleTimeout')} "
          f"offlineSessionMaxLifespanEnabled={realm.get('offlineSessionMaxLifespanEnabled')} "
          f"offlineSessionMaxLifespan={realm.get('offlineSessionMaxLifespan')} "
          f"accessTokenLifespan={realm.get('accessTokenLifespan')}", flush=True)
    assert claims.get("typ") == "Offline" and "exp" not in claims
    assert realm["offlineSessionIdleTimeout"] == 30 * 24 * 3600
    assert realm["offlineSessionMaxLifespanEnabled"] is False
    assert realm["accessTokenLifespan"] == 300
