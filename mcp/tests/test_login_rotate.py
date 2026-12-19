"""RT-6.34 step 10: a new host key on demand (`/choirbus:join rotate`, `POST /v1/login/rotate`,
`Login.rotate`): the host key's seed and the stored refresh token leave this machine's store."""
from test_login import ISSUER, mk
from test_login_command import api  # noqa: F401, F811 — the hook API fixture

from choirbus import keystore, login

def _host(store: keystore.KeyStore) -> login.Login:
    return login.Login(login.Settings(ISSUER, "agent-bus", "host"), store=store, human=lambda: "alice")


def test_rotate_removes_the_host_key_and_the_stored_login_and_keeps_the_live_key(tmp_path, monkeypatch):
    """RT-6.34 step 10: rotate removes the seed and the refresh token from the store and from the
    earlier store a start would take them over from; the running process keeps its key (its NATS
    name hangs on it), and the next start makes a new one."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CORRAL_SANDBOX", raising=False)
    store = keystore.HostFile(tmp_path / "login")
    lg = _host(store)
    live = lg.nkey().public_key
    store.save(lg._entry("alice"), "refresh")
    old = keystore.HostFile(login.session_file.host_state_dir() / "login")
    old.save(keystore.NKEY_SEED, store.load(keystore.NKEY_SEED) or "")
    assert lg.rotate() == login.ROTATED
    assert store.load(keystore.NKEY_SEED) is None and store.load(lg._entry("alice")) is None
    assert old.load(keystore.NKEY_SEED) is None  # not taken over again at the next start
    assert lg.nkey().public_key == live
    assert _host(store).nkey().public_key != live


def test_rotate_with_an_ephemeral_key_says_there_is_none(tmp_path):
    store = keystore.HostFile(tmp_path / "login")
    lg = mk(store)
    lg.nkey()
    store.save(lg._entry("alice"), "refresh")
    assert lg.rotate() == login.ROTATE_EPHEMERAL
    assert store.load(lg._entry("alice")) == "refresh"  # nothing removed


def test_rotate_says_so_when_the_store_refuses(monkeypatch):
    class Refusing(keystore.Ephemeral):
        def delete(self, name: str) -> None:
            raise keystore.KeyStoreError("locked")

    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    assert _host(Refusing()).rotate() == login.ROTATE_FAILED


async def test_the_rotate_route_answers_what_it_did_beside_the_state(api, monkeypatch):  # noqa: F811
    h = await api()
    r = await h.post("/v1/login/rotate", json={})
    assert r.status_code == 503 and r.json()["state"] == "none" and "rotated" not in r.json()
    lg = _host(keystore.Ephemeral())
    monkeypatch.setattr(login, "current", lambda: lg)
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    got = (await h.post("/v1/login/rotate", json={})).json()
    assert got["rotated"] == login.ROTATED and got["state"] == "starting" and "bus" in got
