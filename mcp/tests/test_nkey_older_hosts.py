"""One device key per installation (#1266, RT-6.34 steps 4 and 10, RT-6.57 step 3) beside a host
before 0.131.0 on the same store.

Until 0.130.0 every installation on a store read and wrote one seed entry, `nkey_seed`. Today's
host takes it over once into its installation's own entry and never writes or deletes it again,
so an older host on the same store keeps the key it was approved with, also after today's host
rotated. The older host is 0.130.0's own `login` module, loaded from its release tag
(older_hosts.py). Without the tag PROVEN (the digest of today's seed code) stands in: the older
host's code never changes, so the proof holds while today's writers do, and CI fails once they
changed until the row runs again with the tag (`git fetch origin tag v0.130.0`).
"""

from __future__ import annotations

from types import ModuleType

import nkeys
import pytest
from older_hosts import SRC, check_proven, older, reader_digest
from test_login import ISSUER

from choirbus import keystore, login

TEST = "mcp/tests/test_nkey_older_hosts.py"
HOST = "v0.130.0"  # the last release with the one shared seed entry
WRITERS = ("device_seed", "rotate_device_seed", "nkey_seed_entry")
# #1334 (0.131.0): the shared seed goes to one installation at most and never after a rotate
# (NKEY_SEED_TAKEN, `_claim_shared`); the older host on the same store runs on: the tag passes again
PROVEN = {"keystore": "8a62c5bf2924f8de106b5917e9647171aa5a9f2e0a50e703b8485f53859a657d"}


def _digests() -> dict[str, str]:
    return {"keystore": reader_digest(SRC, "keystore", WRITERS)}


def _public(seed: str) -> str:
    return nkeys.from_seed(seed.encode()).public_key.decode()


def _today(store: keystore.KeyStore, issuer: str = ISSUER) -> login.Login:
    return login.Login(login.Settings(issuer, "agent-bus", "host"), store=keystore.Ephemeral(),
                       nkey_store=store, human=lambda: "alice")


def test_an_older_host_keeps_its_key_beside_todays(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORRAL_SANDBOX", "1")  # no earlier store in the host's state directory
    mods, from_tag = older(HOST, {"login": login}, PROVEN, _digests, monkeypatch, TEST)
    if not from_tag:  # proven with the tag while today's seed code is as it was
        return
    old: ModuleType = mods["login"]
    store = keystore.HostFile(tmp_path / "login")

    def older_host() -> str:
        lg = old.Login(old.Settings(ISSUER, "agent-bus", "host"), store=keystore.Ephemeral(), nkey_store=store,
                       human=lambda: "alice")
        return str(lg.nkey().public_key)

    approved = older_host()  # 0.130.0 made the shared seed
    shared = store.load(keystore.NKEY_SEED)
    assert shared and _public(shared) == approved
    today = _today(store)
    assert today.nkey().public_key == approved  # taken over: no new approval
    assert today._remove_login("") == 0  # today's rotate
    assert store.load(keystore.NKEY_SEED) == shared
    assert older_host() == approved  # the older host runs on
    assert _today(store).nkey().public_key != approved  # today's installation has a new key
    assert older_host() == approved
    check_proven(from_tag, _digests, PROVEN)
