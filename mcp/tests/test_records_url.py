"""Plan B gate 6, PR 1 (#244, the cutover plan (removed; ADR-032) section 3): with CB_RECORDS_URL
set, a home's signed records are read from the bridge's address, not the
registrar's: the mandate (RT-6.26 step 8) and the debug setting (RT-6.31 step 2);
the ask mode (RT-6.25 step 8) is read no more since #1867 (0.134.0). The address is parsed as the release notice
parses it (release.records_url); a setting it refuses reads nothing, as there.
Unset, every address is the registrar's, as before. Verification is unchanged:
a forged key id, another channel or an expired record is still refused."""

import base64
import json
import time

import httpx
import pytest

from choirbus import attest, debug, gate, lease, mandate, release, server
from choirbus.model import NoDebugEndpoint, NoMandateEndpoint

from fakes import WORK
from test_ask_mode_signed import _key, _sign, _x
from test_debug import record as debug_record
from test_mandate import HUMAN, NOW, NOW_MS, OTHER, _Homes
from test_mandate_signed import record as mandate_record
from records_url_rig import _adapter
import records_url_rig


@pytest.fixture(autouse=True)
def _no_key_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host of these tests pins no key of the owner's, and none ever was: the bridge's
    record counts as before (the standing's own tests live in test_mandate_person.py)."""
    async def never(now: float) -> bool:
        return False

    monkeypatch.setattr(mandate, "_person_side", never)
bridge = records_url_rig.bridge  # the fixtures, moved to records_url_rig

OTHER_CHANNEL = "d" * 26


# --- where the records are read -----------------------------------------------------------

def test_unset_no_record_is_read(monkeypatch):
    """Without CB_RECORDS_URL nothing is read and no request goes anywhere: the records come from
    the bridge only (the registrar's route went with the bot, ADR-032)."""
    monkeypatch.delenv(release.RECORDS_ENV, raising=False)
    c = _adapter()
    for url in (c.mandates_url, c.debug_url):
        with pytest.raises(ValueError, match="is not set: a home's records are read from the bridge only"):
            url(WORK)
    assert c._client is None


@pytest.mark.parametrize("setting", [
    "https://bridge.example", "https://bridge.example/", "https://bridge.example/register/v1",
    "https://bridge.example/register/v1/agents", "https://bridge.example/register/v1/release",
])
def test_with_the_setting_the_records_come_from_the_bridge(monkeypatch, setting):
    """The setting names the bridge as the release notice reads it (its base, `…/register/v1`,
    `…/agents` or the full `…/release`); the records sit beside the release record.
    """
    monkeypatch.setenv(release.RECORDS_ENV, setting)
    c = _adapter(register="https://reg.example/register/v1/agents")
    root = "https://bridge.example/register/v1"
    assert c.mandates_url(WORK) == f"{root}/mandates/{WORK}"
    assert c.debug_url(WORK) == f"{root}/debug/{WORK}"
    assert release.records_signer() == "the bridge"


@pytest.mark.parametrize("setting", [
    "http://bridge.example", "https://user:pw@bridge.example", "https://bridge.example/?x=1",
    "ftp://bridge.example",
])
async def test_a_refused_setting_reads_nothing_not_the_registrar(monkeypatch, setting):
    """As the release notice does (release.records_url): plain http to a host that is not
    loopback, credentials, a query, another scheme: no request at all, a failed read
    (the mandate goes stale, debug stays off), never the registrar."""
    monkeypatch.setenv(release.RECORDS_ENV, setting)
    c = _adapter(register="https://reg.example/register/v1/agents")
    for read in (c.mandate_record, c.debug_record):
        with pytest.raises(ValueError, match="no record is read"):
            await read(WORK)
    assert c._client is None  # no request went anywhere


# --- the fetch from the bridge, without a bot ---------------------------------------------

async def test_a_session_without_a_bot_reads_the_records_from_the_bridge(monkeypatch, bridge):
    """No Mattermost token, no Authorization header: the bridge's reads are public, as the
    registrar's were; its own 404 bodies still mean none."""
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url)
    c = _adapter(token=None)
    assert await c.mandate_record(WORK) is None
    assert await c.debug_record(WORK) is None
    bridge.records[("mandates", WORK)] = "man.da.te"
    bridge.records[("debug", WORK)] = "de.b.ug"
    assert await c.mandate_record(WORK) == "man.da.te"
    assert await c.debug_record(WORK) == "de.b.ug"
    paths = [p for p, _ in bridge.seen]
    assert paths == [f"/register/v1/{k}/{WORK}" for k in ("mandates", "debug")] * 2
    assert all("authorization" not in h for _, h in bridge.seen)
    await c.close()


async def test_a_bot_token_never_goes_to_the_bridge_either(monkeypatch, bridge):
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url + "/register/v1")
    c = _adapter(token="bot-token")
    bridge.records[("mandates", WORK)] = "man.da.te"
    assert await c.mandate_record(WORK) == "man.da.te"
    assert "authorization" not in bridge.seen[0][1]
    await c.close()


# --- verification is as strong as before ----------------------------------------------------

def _b64d(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def _keys():
    return attest.pinned(_x(_key()))


@pytest.mark.parametrize("kind", ["mandates", "debug"])
async def test_the_bridges_record_verifies_against_the_pinned_keys(monkeypatch, bridge, kind):
    """A record signed by a pinned key, for this home, fresh: verified (RT-6.26, RT-6.31); a forged kid, another channel's record or an expired one: refused."""
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url)
    c = _adapter(token=None)
    make, read, verify = {
        "mandates": (mandate_record, c.mandate_record, attest.verify_mandate),
        "debug": (debug_record, c.debug_record, attest.verify_debug),
    }[kind]

    async def verified(token, channel=WORK):
        bridge.records[(kind, WORK)] = token
        return verify(await read(WORK), _keys(), channel_id=channel)

    got, why = await verified(make())
    assert got is not None and why == "" and got.channel_id == WORK
    # A forged key id: the header names a kid that is not pinned.
    good = make()
    head, payload, _sig = good.split(".")
    forged_head = json.dumps({"alg": "EdDSA", "typ": json.loads(
        _b64d(head))["typ"], "kid": "forgedkid0000000"}).encode()
    forged = _sign(forged_head, _b64d(payload))
    got, why = await verified(forged)
    assert got is None and why
    # Another home's record served for this one.
    got, why = await verified(make(), channel=OTHER_CHANNEL)
    assert got is None and why
    # An expired record.
    old = int(time.time()) - 3 * 3600
    got, why = await verified(make(iat=old))
    assert got is None and why
    await c.close()


# --- the wire: what the bridge may answer ------------------------------------------------

async def test_a_redirect_from_the_bridge_is_not_followed(monkeypatch, bridge):
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url)
    bridge.records[("mandates", "e" * 26)] = "man.da.te"
    bridge.raw[f"/register/v1/mandates/{WORK}"] = (
        302, {"Location": f"{bridge.url}/register/v1/mandates/{'e' * 26}"}, b"")
    c = _adapter()
    with pytest.raises(httpx.HTTPStatusError):
        await c.mandate_record(WORK)
    assert [p for p, _ in bridge.seen] == [f"/register/v1/mandates/{WORK}"]
    await c.close()


async def test_a_body_over_the_cap_and_a_foreign_404_are_refused(monkeypatch, bridge):
    """At most 8192 bytes, a 200 and a 404 alike; a 404 without the bridge's own body is
    no `none` (a proxy, a bridge without the route) and names the bridge."""
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url)
    c = _adapter()
    big = json.dumps({"record": "x" * 9000}).encode()
    bridge.raw[f"/register/v1/debug/{WORK}"] = (200, {"Content-Type": "application/json"}, big)
    with pytest.raises(ValueError, match="over 8192 bytes"):
        await c.debug_record(WORK)
    bridge.raw[f"/register/v1/mandates/{WORK}"] = (404, {}, b'{"error":"' + b"x" * 9000 + b'"}')
    with pytest.raises(NoMandateEndpoint, match="too long"):
        await c.mandate_record(WORK)
    bridge.raw[f"/register/v1/mandates/{WORK}"] = (404, {}, b"404 page not found")
    with pytest.raises(NoMandateEndpoint, match="^bridge has no mandate endpoint"):
        await c.mandate_record(WORK)
    bridge.raw[f"/register/v1/debug/{WORK}"] = (404, {}, b'{"error":"no debug set","x":1}')
    with pytest.raises(NoDebugEndpoint, match="^bridge has no debug endpoint"):
        await c.debug_record(WORK)
    await c.close()


@pytest.mark.parametrize("setting,ok", [
    ("https://bridge.example/#x", False), ("https://bridge.example#x", False),
    ("http://127.0.0.1:8080", True), ("http://localhost:8080/register/v1", True),
    ("http://[::1]:8080", True), ("http://10.0.0.1:8080", False),
])
def test_a_fragment_is_refused_and_loopback_http_allowed(monkeypatch, setting, ok):
    monkeypatch.setenv(release.RECORDS_ENV, setting)
    c = _adapter()
    if ok:
        assert c.mandates_url(WORK).endswith(f"/register/v1/mandates/{WORK}")
        assert c.mandates_url(WORK).startswith(setting.split("/register")[0])
    else:
        with pytest.raises(ValueError, match="no record is read"):
            c.mandates_url(WORK)


class _BridgeChat(_Homes):
    """The session's port: the home's records read by a real adapter without a
    token (from the bridge when CB_RECORDS_URL is set), the rest as the fake."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.adapter = _adapter()

    async def mandate_record(self, channel_id):
        return await self.adapter.mandate_record(channel_id)

    async def debug_record(self, channel_id):
        return await self.adapter.debug_record(channel_id)


@pytest.fixture
def e2e(monkeypatch, bridge):
    monkeypatch.setenv(attest.KEYS_ENV, _x(_key()))
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url)
    for kept in (mandate._reads, mandate._fetched, debug._states):
        kept.clear()
    c = _BridgeChat()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(gate, "_coord", None)
    monkeypatch.setattr(lease, "crown_held", lambda uid: False)
    return c


async def test_the_mandate_end_to_end_from_the_bridge(e2e, bridge, monkeypatch):
    """RT-6.26 step 8 with the bridge: the record mandates and bus_info says `from: bridge`;
    an older record is a replay; a refused setting keeps the last good read and reads no
    pinned post; an untrusted setter mandates nothing."""
    bridge.records[("mandates", WORK)] = mandate_record()
    assert await mandate.refresh(e2e, NOW) is True
    got = await mandate.info(e2e, NOW)
    assert got["source"] == "registrar" and got["from"] == "bridge"
    bridge.records[("mandates", WORK)] = mandate_record(set_at=NOW_MS - 120_000, note="old")
    assert await mandate.refresh(e2e, NOW + 200) is False
    assert (await mandate.current(e2e, NOW + 200))[0].at_ms == NOW_MS - 60_000
    monkeypatch.setenv(release.RECORDS_ENV, "http://bridge.example")
    assert await mandate.refresh(e2e, NOW + 400) is False
    m, _ = await mandate.current(e2e, NOW + 400)
    assert m is not None and m.source == mandate.SIGNED and m.origin == "bridge"
    assert e2e.pinned_reads == 0
    monkeypatch.setenv(release.RECORDS_ENV, bridge.url)
    bridge.records[("mandates", WORK)] = mandate_record(set_at=NOW_MS - 30_000, by=OTHER,
                                                        name="visitor")
    assert await mandate.refresh(e2e, NOW + 600) is True
    assert (await mandate.current(e2e, NOW + 600))[0] is None


async def test_the_debug_setting_end_to_end_from_the_bridge(e2e, bridge, monkeypatch):
    """RT-6.31 step 2 with the bridge: on, with `from: bridge`; an untrusted setter and a
    refused setting are off (debug keeps no last good record)."""
    bridge.records[("debug", WORK)] = debug_record(by=HUMAN)
    state = await debug._read(e2e, WORK, time.time())
    assert state.categories and state.origin == "bridge"
    info = await debug.info(e2e)
    assert info["categories"] and info["from"] == "bridge"
    bridge.records[("debug", WORK)] = debug_record(by=OTHER, name="visitor")
    state = await debug._read(e2e, WORK, time.time())
    assert not state.categories and "not a trusted human" in state.why
    monkeypatch.setenv(release.RECORDS_ENV, "http://bridge.example")
    state = await debug._read(e2e, WORK, time.time())
    assert not state.categories and state.why.startswith("the bridge's record not read")
