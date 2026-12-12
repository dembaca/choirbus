"""RT-6.24 owner attestation: the registrar's signed claim, verified against
pinned keys, checked for the own session, published on the bot's account and
used for other agents' owners (ADR-003).

Tokens are never printed: the tests compare hashes, lengths and booleans.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fakes import BOT, FakeChat

from choirbus import a2a, attest, owners, server
from choirbus.mmjson import post_of

# The interop vector shared with the registrar: a public test seed, no credential.
SEED = bytes(range(32))
VECTOR_HEADER = b'{"alg":"EdDSA","typ":"mm-agent-attestation+jwt","kid":"Vkdap1RjR0wChd9d"}'
VECTOR_PAYLOAD = (b'{"bot_id":"abcdefghijklmnopqrstuvwxyz","username":"agent-test-abc123",'
                  b'"responsible":"alice","trusted":["alice","bob"],"kind":"session",'
                  b'"via":"enrollment","iat":1798761600,"exp":1801353600}')
IAT, EXP = 1798761600, 1801353600
NOW = IAT + 3600
VBOT, VNAME = "abcdefghijklmnopqrstuvwxyz", "agent-test-abc123"


@pytest.fixture(autouse=True)
def _own_config(monkeypatch):
    """The session's own settings and the keys of its files come from each
    test, never from the shell: a Claude Code session's id or workspace
    decides which session file is read (RT-6.10, RT-6.17 step 2)."""
    for name in ("CB_RESPONSIBLE_HUMAN", "CB_TRUSTED_HUMANS", "CB_MM_TRUSTED_HUMAN_USER_IDS",
                 "CB_OWNER", "CB_MM_OWNER_USER_ID", "CB_AGENT_KIND", "MM_CHANNEL_PUSH",
                 "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CLAUDE_PROJECT_DIR", "CLAUDECODE"):
        monkeypatch.delenv(name, raising=False)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _key(seed: bytes = SEED) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(seed)


def _raw(k: Ed25519PrivateKey) -> bytes:
    return k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def _x(k: Ed25519PrivateKey) -> str:
    return _b64(_raw(k))


def _sign(header: bytes, payload: bytes, k: Ed25519PrivateKey) -> str:
    signing = f"{_b64(header)}.{_b64(payload)}"
    return f"{signing}.{_b64(k.sign(signing.encode()))}"


def token(claims: dict | None = None, *, k: Ed25519PrivateKey | None = None,
          header: dict | None = None, **over) -> str:
    k = k or _key()
    h = {"alg": "EdDSA", "typ": attest.TYP, "kid": attest.kid_of(_raw(k))} | (header or {})
    c = {"bot_id": VBOT, "username": VNAME, "responsible": "alice", "trusted": ["alice", "bob"],
         "kind": "session", "via": "enrollment", "iat": IAT, "exp": EXP} | (claims or {}) | over
    return _sign(json.dumps(h).encode(), json.dumps(c).encode(), k)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _verify(tok, keys=None, *, bot_id=VBOT, username=VNAME, now=NOW):
    keys = attest.pinned(_x(_key())) if keys is None else keys
    return attest.verify(tok, keys, bot_id=bot_id, username=username, now=now)


# --- the format and the interop vector (steps 1, 5) -----------------------------

def test_the_interop_vector_holds(monkeypatch):
    """The registrar's vector: kid of seed 0x00..0x1f, the token's sha256, and
    the verifier accepts it inside iat..exp with the key pinned."""
    k = _key()
    assert attest.kid_of(_raw(k)) == "Vkdap1RjR0wChd9d"
    tok = _sign(VECTOR_HEADER, VECTOR_PAYLOAD, k)
    digest = _digest(tok)
    assert digest[:16] == "ac363c6df26b252b"
    monkeypatch.setattr(attest.time, "time", lambda: NOW)  # the clock, mocked
    claim, why = attest.verify(tok, attest.pinned(_x(k)), bot_id=VBOT, username=VNAME)
    assert why == ""
    assert claim == attest.Claim(bot_id=VBOT, username=VNAME, responsible="alice",
                                 trusted=("alice", "bob"), trusted_cut=0, kind="session",
                                 via="enrollment", iat=IAT, exp=EXP, kid="Vkdap1RjR0wChd9d")


def test_pinned_keys_by_kid_and_bad_entries_ignored(caplog):
    good = _x(_key())
    keys = attest.pinned(f" {good} ,not-a-key,,{_b64(b'short')}")
    assert list(keys) == ["Vkdap1RjR0wChd9d"]
    assert "entry 2 is no base64url Ed25519 public key" in caplog.text
    assert attest.pinned("") == {}


def test_a_broken_setting_is_pinned_but_not_checkable():
    """RT-6.24 step 4: a non-empty CB_RECORD_SIGNERS without a valid key counts as
    pinned (`configured`), verifies nothing, and warns by name, never by value; with
    some valid entries the valid ones stay and the rest are warned about."""
    broken = f"not-a-key,{_b64(b'short')}"
    assert attest.pinned(broken) == {} and attest.configured(broken)
    assert not attest.configured("") and not attest.configured(" , ")
    warning = attest.keys_warning(broken)
    assert attest.KEYS_ENV in warning and "no valid key" in warning and "not-a-key" not in warning
    mixed = f"{_x(_key())},not-a-key"
    assert list(attest.pinned(mixed)) == ["Vkdap1RjR0wChd9d"]
    assert attest.keys_warning(mixed) == f"{attest.KEYS_ENV}: 1 entry is no key and is ignored; fix the setting"
    assert "2 entries are no key" in attest.keys_warning(f"{_x(_key())},bad1,bad2")
    assert attest.keys_warning(_x(_key())) == "" and attest.keys_warning("") == ""


@pytest.mark.parametrize("change, why", [
    ({"exp": NOW - attest.SKEW_SEC}, "expired"),
    ({"iat": NOW + attest.SKEW_SEC + 1, "exp": NOW + 9999}, "issued in the future"),
    ({"bot_id": "z" * 26}, "bot_id mismatch"),
    ({"username": "agent-other"}, "username mismatch"),
    ({"kind": "daemon"}, "bad claims"),
    ({"via": "trust-me"}, "bad claims"),
    ({"trusted": "alice"}, "bad claims"),
    ({"trusted": ["alice", "no spaces"]}, "bad claims"),
    ({"trusted_cut": -1}, "bad claims"),
    ({"exp": True}, "bad claims"),
    ({"iat": EXP, "exp": IAT}, "bad claims"),
])
def test_claims_that_do_not_hold(change, why):
    claim, reason = _verify(token(change))
    assert claim is None and reason == why


def test_skew_and_defaults():
    """Within SKEW_SEC both ways still valid; missing trusted / responsible name nobody."""
    assert _verify(token(exp=NOW - attest.SKEW_SEC + 1))[0] is not None
    assert _verify(token(iat=NOW + attest.SKEW_SEC, exp=NOW + 9999))[0] is not None
    minimal = token({"bot_id": VBOT}, responsible="")
    claim, _ = _verify(minimal)
    assert claim is not None and claim.responsible == ""
    bare = _sign(json.dumps({"alg": "EdDSA", "typ": attest.TYP, "kid": attest.kid_of(_raw(_key()))}).encode(),
                 json.dumps({"bot_id": VBOT, "username": VNAME, "kind": "autonomous", "via": "secret",
                             "iat": IAT, "exp": EXP, "trusted_cut": 3}).encode(), _key())
    claim, _ = _verify(bare)
    assert claim is not None and claim.trusted == () and claim.trusted_cut == 3


def test_a_tampered_payload_fails_the_signature():
    tok = token()
    head, _, sig = tok.split(".")
    other = _b64(json.dumps({"bot_id": VBOT, "username": VNAME, "responsible": "mallory",
                             "trusted": ["mallory"], "kind": "session", "via": "enrollment",
                             "iat": IAT, "exp": EXP}).encode())
    assert _verify(f"{head}.{other}.{sig}") == (None, "bad signature")
    flipped = sig[:-2] + ("A" if sig[-2] != "A" else "B") + sig[-1]
    assert _verify(f"{head}.{tok.split('.')[1]}.{flipped}")[1] == "bad signature"


# --- #671: CB_RECORD_SIGNERS, MM_REGISTRAR_KEYS refused since 0.114.0 --------------------------

def test_the_new_name_pins_the_keys(monkeypatch):
    """#671: the new name; the old one is no longer read since 0.114.0 (config.REMOVED_SINCE)."""
    name = "CB_RECORD_SIGNERS"
    from choirbus import config, release

    monkeypatch.setattr(config, "_warned", set())
    monkeypatch.setenv(name, _x(_key()))
    assert attest.KEYS_ENV == "CB_RECORD_SIGNERS" and attest.OLD_KEYS_ENV == "MM_REGISTRAR_KEYS"
    assert list(attest.pinned()) == ["Vkdap1RjR0wChd9d"] and attest.configured()
    # the release record reads them from its own mapping alike
    assert list(attest.pinned(attest.keys_setting({name: _x(_key())}))) == ["Vkdap1RjR0wChd9d"]
    assert release.attest is attest


@pytest.mark.parametrize("given", [_x(_key()), ""])
def test_the_old_name_alone_fails_closed(monkeypatch, given):
    """#671: refused since 0.114.0 (the start too, config.check): it pins no key and counts as
    configured, so no signed-record path loosens."""
    monkeypatch.delenv("CB_RECORD_SIGNERS", raising=False)
    monkeypatch.setenv("MM_REGISTRAR_KEYS", given)
    assert attest.pinned() == {} and attest.configured()
    assert attest.pinned(attest.keys_setting({"MM_REGISTRAR_KEYS": given})) == {}


def test_two_different_names_fail_closed(monkeypatch):
    """#671: names that differ pin no key yet count as configured, so every signed-record path
    verifies nothing and none loosens to "no keys pinned"; the warning names the names, never
    a value. (The start is refused for them too, config.check.)"""
    monkeypatch.setenv("CB_RECORD_SIGNERS", _x(_key()))
    monkeypatch.setenv("MM_REGISTRAR_KEYS", _x(_key(b"\x01" * 32)))
    assert attest.pinned() == {} and attest.configured()
    assert attest.keys_warning() == ("CB_RECORD_SIGNERS and MM_REGISTRAR_KEYS are set to different values:"
                                     " no signed record is verified; set only CB_RECORD_SIGNERS")
    assert attest.pinned(attest.keys_setting({"CB_RECORD_SIGNERS": "a", "MM_REGISTRAR_KEYS": "b"})) == {}


def test_wrong_kid_unpinned_key_and_wrong_alg():
    other = _key(bytes(range(1, 33)))
    # A kid that is not pinned, signed by the pinned key.
    assert _verify(token(header={"kid": "AAAAAAAAAAAAAAAA"})) == (None, "key not pinned")
    # Another key, its own kid: not pinned.
    assert _verify(token(k=other)) == (None, "key not pinned")
    # Another key under the pinned key's kid: the signature fails.
    assert _verify(token(k=other, header={"kid": "Vkdap1RjR0wChd9d"})) == (None, "bad signature")
    assert _verify(token(header={"alg": "HS256"})) == (None, "wrong alg")
    assert _verify(token(header={"alg": "none"})) == (None, "wrong alg")
    assert _verify(token(header={"typ": "JWT"})) == (None, "wrong typ")
    assert _verify(token(header={"crit": ["exp"]})) == (None, "unknown critical header")
    assert _verify(token(), keys={}) == (None, "no pinned key")


@pytest.mark.parametrize("garbage", [
    None, 42, b"x.y.z", "", "a", "a.b", "a.b.c.d", "a..c", "a.b.c", "é.b.c", "a+b.c.d",
    "x" * (attest.MAX_LEN + 1), "e30.e30.AAAA", "W10.W10.AAAA",
])
def test_garbage_is_invalid_never_an_error(garbage):
    claim, why = _verify(garbage)
    assert claim is None and why


def test_a_payload_that_is_no_object_or_has_duplicate_keys():
    k = _key()
    h = json.dumps({"alg": "EdDSA", "typ": attest.TYP, "kid": attest.kid_of(_raw(k))}).encode()
    assert _verify(_sign(h, b"[1, 2]", k)) == (None, "bad claims")
    dup = (b'{"bot_id":"' + VBOT.encode() + b'","bot_id":"' + VBOT.encode() + b'","username":"'
           + VNAME.encode() + b'","kind":"session","via":"enrollment","iat":1,"exp":2}')
    assert _verify(_sign(h, dup, k)) == (None, "bad claims")
    assert _verify(_sign(b'{"alg":"EdDSA","alg":"EdDSA"}', VECTOR_PAYLOAD, k)) == (None, "malformed")


# --- the own session (steps 1-3) --------------------------------------------------

ENV = {"CB_RESPONSIBLE_HUMAN": "alice", "CB_TRUSTED_HUMANS": "alice,bob"}


def _own(tok, environ=None, keys=None, **kw):
    keys = attest.pinned(_x(_key())) if keys is None else keys
    return attest.check_own(tok, bot_id=VBOT, username=VNAME, keys=keys,
                            environ=ENV if environ is None else environ, now=NOW, **kw)


def test_own_status_words():
    assert _own("").label == "none"
    valid = _own(token())
    assert valid.label == "valid" and valid.warnings == () and valid.publish
    assert _own(token(), keys={}).label == "unverified (no pinned key)"
    assert _own(token(), keys={}).publish
    assert not _own(token(bot_id="z" * 26), keys={}).publish  # not this bot's: kept off its account
    bad = _own(token(exp=IAT + 1))
    assert bad.label == "invalid (expired)" and not bad.publish
    assert "invalid (expired)" in bad.warnings[0]


def test_own_with_a_broken_setting_is_invalid_not_unverified(monkeypatch):
    """RT-6.24 step 2: keys set but none valid verify nothing: `invalid`, not published."""
    monkeypatch.setenv(attest.KEYS_ENV, "not-a-key")
    own = attest.check_own(token(), bot_id=VBOT, username=VNAME, environ=ENV, now=NOW)
    assert own.label == "invalid (no pinned key)" and not own.publish


def test_own_mismatch_warns_and_the_env_stays():
    """Step 2: responsible, trusted and kind against the configuration; only
    warnings, nothing changes the session's own settings."""
    env = {"CB_RESPONSIBLE_HUMAN": "carol", "CB_TRUSTED_HUMANS": "carol,alice,dave",
           "CB_AGENT_KIND": "autonomous"}
    w = " | ".join(_own(token(), environ=env).warnings)
    assert "names @alice as responsible, this session @carol" in w
    assert "trusts @bob, whom this session does not trust" in w
    assert "lacks 2 of 3 trusted names (carol, dave)" in w
    assert "says kind session, this session autonomous" in w
    cut = " | ".join(_own(token(trusted=["alice"], trusted_cut=1)).warnings)
    assert "(+1 cut): other owners' agents treat @agent-test-abc123 as foreign" in cut
    secret = " | ".join(_own(token(via="secret")).warnings)
    assert "registered with the shared secret (attestation via secret)" in secret
    assert "only where Mattermost's native owner agrees" in secret
    placeholder = {"CB_TRUSTED_HUMANS": "${MM_TRUSTED_HUMANS}", "CB_RESPONSIBLE_HUMAN": "alice"}
    assert attest.own_config(placeholder) == ("alice", [], "session")


SELF = "u" * 26  # FakeChat's bot


def _mine(**over) -> str:
    return token(**({"bot_id": SELF, "username": "agent-me"} | over))


















# --- registration, session file, host process (step 1) ----------------------------







# --- bus_info and the HELLO card (steps 2, 4) --------------------------------------

class _Chat(FakeChat):
    trusted_source = "CB_TRUSTED_HUMANS"


async def test_bus_info_names_the_attestation(monkeypatch):
    chat = _Chat(trusted={"a" * 26: "alice"}, descriptions={SELF: "unbound · claims @alice"})
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setattr(attest.time, "time", lambda: NOW)
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "alice,bob")
    out = json.loads(await server.bus_info())
    assert out["attestation"] == "none" and "unbound" in out["warning"]
    monkeypatch.setenv(attest.ENV, _mine())
    out = json.loads(await server.bus_info())
    assert out["attestation"] == "unverified (no pinned key)"
    monkeypatch.setenv("CB_RECORD_SIGNERS", _x(_key()))
    out = json.loads(await server.bus_info())
    assert out["attestation"] == "valid" and "warning" not in out  # replaces the profile's unbound
    monkeypatch.setenv(attest.ENV, _mine(exp=IAT + 5))
    out = json.loads(await server.bus_info())
    assert out["attestation"] == "invalid (expired)" and "invalid (expired)" in out["warning"]


async def test_the_hello_card_carries_it_and_the_text_stays(monkeypatch):
    chat = FakeChat(trusted={"a" * 26: "alice"}, post_id="p1")
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    await server.announce(project="bus", task="t", model="m")
    plain = chat.posted[0]
    assert "attestation" not in plain["props"]["agent_card"]
    tok = _mine()
    monkeypatch.setenv(attest.ENV, tok)
    await server.announce(project="bus", task="t", model="m")
    signed = chat.posted[1]
    carried = _digest(signed["props"]["agent_card"]["attestation"])
    assert carried == _digest(tok)
    assert signed["message"] == plain["message"]
    assert "attestation" not in (a2a.card_of(post_of({"message": signed["message"]}), "agent-me") or {})


# --- other agents' owners (step 5, ADR-003) ------------------------------------------

ALICE, BOB, CAROL = "a" * 26, "b" * 26, "c" * 26
AGENT = "p" * 26
NAMES = {ALICE: "alice", BOB: "bob", CAROL: "carol", AGENT: "agent-p", BOT: "agent-me"}
MINE = "for @alice · trusts @alice, @bob · via agent-registrar"
CAROLS = "for @carol · trusts @carol · via agent-registrar"


def _theirs(**over) -> str:
    return token(**({"bot_id": AGENT, "username": "agent-p"} | over))


def _chat(attestation: str | None = None, *, description: str = CAROLS, native: str | None = None):
    return FakeChat(names=NAMES, agents={AGENT}, trusted={ALICE: "alice", BOB: "bob"},
                    descriptions={BOT: MINE, AGENT: description},
                    native_owners={AGENT: native} if native else {},
                    attestations={AGENT: attestation} if attestation else {})


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setenv("CB_RECORD_SIGNERS", _x(_key()))
    monkeypatch.setattr(attest.time, "time", lambda: NOW)


async def test_a_valid_attestation_wins_over_the_description(pinned, caplog):
    caplog.set_level(logging.WARNING)
    chat = _chat(_theirs())
    agent = await owners.read(chat, AGENT)
    assert agent == owners.Owner("alice", frozenset({"alice", "bob"}), False, attested=True)
    assert await owners.foreign(chat, {AGENT}) == {}
    assert "its description disagree: the attestation counts" in caplog.text
    # Without it, Carol's agent is foreign by its description.
    assert await owners.foreign(_chat(), {AGENT}) == {AGENT: "carol"}


async def test_enrollment_stands_against_the_native_owner(pinned):
    """`via: enrollment` is signed and checked: a reassigned owner_id does not change it."""
    assert (await owners.read(_chat(_theirs(), native="carol"), AGENT)).owner == "alice"
    assert await owners.foreign(_chat(_theirs(), native="carol"), {AGENT}) == {}


@pytest.mark.parametrize("native", [None, "agent-registrar", "carol"])
async def test_a_secret_claim_is_foreign_without_an_agreeing_native_owner(pinned, native):
    """`via: secret` never makes an agent more trusted than without it: no
    native owner, or one that disagrees, gives no owner (foreign, as unbound);
    its trusted list is still read for display."""
    for description in ("unbound · claims @alice", CAROLS):
        chat = _chat(_theirs(via="secret"), description=description, native=native)
        agent = await owners.read(chat, AGENT)
        assert agent.owner == "" and agent.attested and agent.trusts == {"alice", "bob"}
        assert not owners.is_peer(agent, {"alice", "bob"})
        assert await owners.foreign(chat, {AGENT}) == {AGENT: ""}


async def test_a_secret_claim_is_a_peer_only_when_the_native_owner_agrees(pinned):
    chat = _chat(_theirs(via="secret"), description="unbound · claims @alice", native="alice")
    assert (await owners.read(chat, AGENT)).owner == "alice"
    assert await owners.foreign(chat, {AGENT}) == {}


async def test_a_cut_trusted_list_is_foreign(pinned):
    chat = _chat(_theirs(trusted=["alice"], trusted_cut=2))
    agent = await owners.read(chat, AGENT)
    assert agent.cut and agent.attested
    assert await owners.foreign(chat, {AGENT}) == {AGENT: "alice"}


@pytest.mark.parametrize("bad", ["expired", "unpinned", "garbage", "other bot"])
async def test_an_invalid_attestation_falls_back_logged_once(pinned, caplog, bad):
    tok = {"expired": _theirs(exp=IAT + 1), "unpinned": token(k=_key(bytes(range(1, 33))),
                                                                   bot_id=AGENT, username="agent-p"),
           "garbage": "x.y.z", "other bot": _theirs(bot_id=CAROL)}[bad]
    caplog.set_level(logging.WARNING)
    chat = _chat(tok)
    assert await owners.read(chat, AGENT) == owners.parse(CAROLS)
    await owners.read(chat, AGENT)
    assert caplog.text.count("its profile decides") == 1


async def test_no_pinned_keys_change_nothing(monkeypatch):
    """Exactly as before: the description decides, nothing is verified or logged."""
    chat = _chat(_theirs())
    assert await owners.read(chat, AGENT) == owners.parse(CAROLS)
    assert await owners.foreign(chat, {AGENT}) == {AGENT: "carol"}
    assert owners._noted == set()


async def test_a_broken_setting_judges_by_the_profile_as_a_key_that_verifies_nothing(
        monkeypatch, caplog):
    """RT-6.24 step 5: with CB_RECORD_SIGNERS set but no valid key the attestation is
    read and verifies against no key, so even a good one makes no owner: the profile
    decides, as for a pinned key that verifies nothing, logged once."""
    monkeypatch.setenv(attest.KEYS_ENV, "not-a-key")
    monkeypatch.setattr(attest.time, "time", lambda: NOW)
    caplog.set_level(logging.WARNING)
    chat = _chat(_theirs())
    agent = await owners.read(chat, AGENT)
    assert agent == owners.parse(CAROLS) and not agent.attested
    assert await owners.foreign(chat, {AGENT}) == {AGENT: "carol"}
    assert caplog.text.count("no pinned key: its profile decides") == 1


async def test_bus_info_warns_about_a_broken_setting(monkeypatch):
    """RT-6.24 step 4: bus_info names the setting, never its value."""
    chat = _Chat(trusted={"a" * 26: "alice"}, descriptions={SELF: "for @alice · trusts @alice"})
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setenv(attest.KEYS_ENV, "not-a-key")
    out = json.loads(await server.bus_info())
    assert f"{attest.KEYS_ENV} holds no valid key" in out["warning"] and "not-a-key" not in out["warning"]
    monkeypatch.setenv(attest.KEYS_ENV, _x(_key()))
    out = json.loads(await server.bus_info())
    assert attest.KEYS_ENV not in out.get("warning", "")


async def test_the_roster_marks_attested_agents(pinned):
    chat = _chat(_theirs())
    rows = [type("Row", (), {"user_id": AGENT, "username": "agent-p"})()]
    out = await server._owners_of(chat, rows)
    assert out["agent-p"] == {"owner": "alice", "trusts": ["alice", "bob"], "foreign": None,
                              "attested": True}


def test_the_reason_texts_say_no_valid_key_not_not_pinned():
    """RT-6.24: under a broken CB_RECORD_SIGNERS the reasons name the setting as holding no
    valid key, never as unpinned."""
    from choirbus import debug, mandate
    for text in (debug.NO_KEYS, mandate.NO_KEYS, mandate.OTHER_HOME):
        assert "no valid" in text and "not pinned" not in text and "pinned (" not in text


def test_the_keys_warning_names_the_old_name_alone_as_refused(monkeypatch):
    """#671's end (0.114.0): the old name set alone is refused, not "set to different values"."""
    monkeypatch.delenv("CB_RECORD_SIGNERS", raising=False)
    monkeypatch.setenv("MM_REGISTRAR_KEYS", "kid1:" + "A" * 43)
    text = attest.keys_warning()
    assert text.startswith("MM_REGISTRAR_KEYS is no longer read since 0.114.0") and "different" not in text
