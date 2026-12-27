"""Only a signed start and a signed prompt count (ADR-034 points 5 and 6; plan part 3)."""
from __future__ import annotations

import json
import os
from typing import Any

import pytest
from acpkit import (
    ACP_SESSION,
    NOW,
    ROOT,
    TEXT,
    Clock,
    Signer,
    make_ctx,
    nonce,
    prompt_msg,
    prompt_obj,
    prompt_params,
    signed_prompt,
    start_obj,
    started,
)
from acpx.nonces import NONCES_MAX, NonceStore
from acpx.signed import SignerFileError, load_signers, verify_prompt, verify_start
from choirbus.keystore import HostFile
from choirbus.signedobj import SignedObjectError, b64u, canonical, unb64u


@pytest.fixture
def signer() -> Signer:
    return Signer()


@pytest.fixture
def logs() -> list[dict[str, Any]]:
    return []


@pytest.fixture
def ctx(tmp_path, signer, logs):
    return make_ctx(tmp_path / "state", signer, logs=logs)


def start_rule(ctx, who, **kw: Any) -> str:
    reply = verify_start(who.envelope(start_obj(who, **kw)), ctx)
    return "ok" if reply["ok"] else reply["rule"]


def prompt_rule(ctx, who, **kw: Any) -> str:
    msg, _ = signed_prompt(who, ctx, **kw)
    v = verify_prompt(msg, ctx)
    return v.rule


# --- unsigned, signature, canonical ------------------------------------------------------------

def test_unsigned_start_refused(ctx) -> None:
    for body in (None, b"", ""):
        assert verify_start(body, ctx) == {"ok": False, "error": "refused", "rule": "unsigned"}
    assert ctx.start_nonce is None


def test_unsigned_prompt_refused(ctx, signer) -> None:
    started(ctx, signer)
    for params in (prompt_params(), {**prompt_params(), "_meta": {}}, {**prompt_params(), "_meta": {"x": 1}},
                   {**prompt_params(), "_meta": {"choirbus/signed": {"v": 1}}}):
        v = verify_prompt({"jsonrpc": "2.0", "id": 5, "method": "session/prompt", "params": params}, ctx)
        assert (v.ok, v.rule) == (False, "unsigned")
        assert v.reply == {"jsonrpc": "2.0", "id": 5,
                           "error": {"code": -32010, "message": "refused", "data": {"rule": "unsigned"}}}


def _flip_iat(signer: Signer, obj: dict[str, Any]) -> str:
    """The object's bytes with one bit flipped in `iat` (still in the time window), under the old signature."""
    raw = canonical(obj)
    sig = signer.sign(raw)
    tampered = raw.replace(f'"iat":{obj["iat"]}'.encode(), f'"iat":{obj["iat"] ^ 1}'.encode())
    assert tampered != raw
    return signer.envelope(obj, raw=tampered, signature=sig)


def test_bad_signature_refused(ctx, signer) -> None:
    assert verify_start(_flip_iat(signer, start_obj(signer)), ctx)["rule"] == "signature"
    other = Signer(signer.anchor)  # another P-256 key claiming the pinned key's id
    assert verify_start(other.envelope(start_obj(signer)), ctx)["rule"] == "signature"
    assert start_rule(ctx, other, key=other.kid) == "key"  # its own id is not pinned
    assert start_rule(ctx, signer, signer="someone") == "signer"

    started(ctx, signer)
    params = prompt_params()
    obj = prompt_obj(signer, ctx.start_nonce, params)
    assert verify_prompt(prompt_msg(_flip_iat(signer, obj), params), ctx).rule == "signature"
    assert verify_prompt(prompt_msg(other.envelope(obj), params), ctx).rule == "signature"


def test_not_canonical_refused(ctx, signer) -> None:
    obj = start_obj(signer)
    raw = canonical(obj)
    sig = b64u(signer.sign(raw))
    env = {"v": 1, "kind": "envelope", "object": b64u(raw), "proofs": {"signature": sig}}
    assert verify_start(json.dumps(env), ctx)["rule"] == "not-canonical"  # spaces
    reordered = json.dumps(dict(reversed(list(env.items()))), separators=(",", ":"))
    assert verify_start(reordered, ctx)["rule"] == "not-canonical"
    spaced = json.dumps(obj).encode()
    assert verify_start(signer.envelope(obj, raw=spaced), ctx)["rule"] == "not-canonical"
    unsorted = json.dumps(dict(reversed(list(obj.items()))), separators=(",", ":")).encode()
    assert verify_start(signer.envelope(obj, raw=unsorted), ctx)["rule"] == "not-canonical"
    assert verify_start(canonical(env), ctx)["ok"]  # the same, canonical


def test_wrong_kind_and_schema_refused(ctx, signer) -> None:
    started(ctx, signer)
    assert verify_start(signer.envelope(prompt_obj(signer, ctx.start_nonce, prompt_params())), ctx)["rule"] == "kind"
    assert start_rule(ctx, signer, use="login") == "schema"
    assert start_rule(ctx, signer, cwd="relative/dir") == "schema"
    assert start_rule(ctx, signer, cwd=ROOT + "/../etc") == "schema"
    assert start_rule(ctx, signer, extra=1) == "schema"
    obj = start_obj(signer)
    floating = canonical(obj).replace(f'"iat":{NOW}'.encode(), f'"iat":{NOW}.5'.encode())
    assert verify_start(signer.envelope(obj, raw=floating), ctx)["rule"] == "number"


# --- bindings ----------------------------------------------------------------------------------

def test_wrong_binding_refused(ctx, signer) -> None:
    assert start_rule(ctx, signer, host="other-host") == "host"
    assert start_rule(ctx, signer, session="sess-9999zzzz") == "session"
    assert start_rule(ctx, signer, template="other") == "template"
    assert start_rule(ctx, signer, cwd="/work/repo2") == "cwd"
    assert start_rule(ctx, signer, cwd="/etc") == "cwd"
    assert start_rule(ctx, signer, cwd=ROOT) == "ok"

    started(ctx, signer)
    assert prompt_rule(ctx, signer, host="other-host") == "host"
    assert prompt_rule(ctx, signer, session="sess-9999zzzz") == "session"
    assert prompt_rule(ctx, signer, acp_session="acp-other") == "acp-session"
    assert prompt_rule(ctx, signer, digest="0" * 64) == "digest"
    assert prompt_rule(ctx, signer, seq=3) == "ok"
    assert prompt_rule(ctx, signer, seq=3, msg_id=2) == "seq"
    assert prompt_rule(ctx, signer, seq=2, msg_id=3) == "seq"
    assert prompt_rule(ctx, signer, seq=4, msg_id=4) == "ok"


def test_symlink_out_of_root_refused(tmp_path, signer, logs) -> None:
    """A path under the root as signed, but a symlink there leads out of it: refused (`cwd`)."""
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside)
    (root / "real").mkdir()
    ctx = make_ctx(tmp_path / "state", signer, logs=logs)
    ctx.templates = {**ctx.templates, "t": str(root)}
    assert start_rule(ctx, signer, template="t", cwd=str(root / "link")) == "cwd"
    assert start_rule(ctx, signer, template="t", cwd=str(root / "real")) == "ok"

def test_prompt_session_id_must_match(ctx, signer) -> None:
    started(ctx, signer)
    ctx.acp_sessions.add("acp-2")
    params = {**prompt_params(), "sessionId": "acp-2"}
    obj = prompt_obj(signer, ctx.start_nonce, params)  # signed for acp-1, sent to acp-2
    assert verify_prompt(prompt_msg(signer.envelope(obj), params), ctx).rule == "acp-session"


def test_prompt_of_older_start_refused(ctx, signer) -> None:
    started(ctx, signer)
    first = ctx.start_nonce
    started(ctx, signer)
    assert ctx.start_nonce != first
    params = prompt_params()
    obj = prompt_obj(signer, first, params)
    assert verify_prompt(prompt_msg(signer.envelope(obj), params), ctx).rule == "wrong-start"
    assert prompt_rule(ctx, signer) == "ok"


def test_prompt_without_start_refused(ctx, signer) -> None:
    ctx.acp_sessions.add(ACP_SESSION)
    params = prompt_params()
    obj = prompt_obj(signer, nonce(), params)
    assert verify_prompt(prompt_msg(signer.envelope(obj), params), ctx).rule == "no-start"


def test_unsigned_param_refused(ctx, signer) -> None:
    started(ctx, signer)
    msg, _ = signed_prompt(signer, ctx)
    msg["params"]["extra"] = "added after signing"
    assert verify_prompt(msg, ctx).rule == "digest"
    msg, _ = signed_prompt(signer, ctx, msg_id=2)
    msg["params"]["prompt"][0]["text"] = "changed"
    assert verify_prompt(msg, ctx).rule == "digest"
    msg, _ = signed_prompt(signer, ctx, msg_id=3)
    msg["params"]["_meta"]["added"] = True
    assert verify_prompt(msg, ctx).rule == "digest"
    params = {**prompt_params(), "prompt": [{"type": "text", "text": "x", "annotations": {"priority": 0.5}}]}
    msg = prompt_msg("x", params)  # a float has no canonical form: refused, never rounded
    obj = prompt_obj(signer, ctx.start_nonce, prompt_params())
    msg["params"]["_meta"]["choirbus/signed"] = signer.envelope(obj)
    assert verify_prompt(msg, ctx).rule == "number"


# --- times -------------------------------------------------------------------------------------

def test_expired_refused(ctx, signer) -> None:
    assert start_rule(ctx, signer, iat=NOW - 300, exp=NOW) == "expired"
    started(ctx, signer)
    assert prompt_rule(ctx, signer, iat=NOW - 300, exp=NOW) == "expired"


def test_iat_future_refused(ctx, signer) -> None:
    assert start_rule(ctx, signer, iat=NOW + 61, exp=NOW + 300) == "iat-future"
    assert start_rule(ctx, signer, iat=NOW + 60, exp=NOW + 300) == "ok"


def test_life_too_long_refused(ctx, signer) -> None:
    assert start_rule(ctx, signer, iat=NOW, exp=NOW + 601) == "life"
    assert start_rule(ctx, signer, iat=NOW, exp=NOW + 600) == "ok"
    started(ctx, signer)
    assert prompt_rule(ctx, signer, iat=NOW, exp=NOW + 601) == "life"


# --- nonces ------------------------------------------------------------------------------------

def test_valid_accepted_once(ctx, signer) -> None:
    env = signer.envelope(start_obj(signer))
    assert verify_start(env, ctx)["ok"]
    assert verify_start(env, ctx) == {"ok": False, "error": "refused", "rule": "nonce-spent"}
    ctx.acp_sessions.add(ACP_SESSION)
    msg, _ = signed_prompt(signer, ctx)
    assert verify_prompt(msg, ctx).ok
    msg["id"] = 2
    assert verify_prompt(msg, ctx).rule == "seq"  # seq first, the nonce last
    ctx.last_seq = 0
    v = verify_prompt(msg, ctx)
    assert v.rule == "nonce-spent" and v.reply["error"]["code"] == -32010


def test_refused_word_spends_no_nonce(ctx, signer) -> None:
    n = nonce()
    assert start_rule(ctx, signer, nonce=n, exp=NOW + 601) == "life"
    assert start_rule(ctx, signer, nonce=n, host="x") == "host"
    assert start_rule(ctx, signer, nonce=n) == "ok"


def test_replay_refused_after_restart(tmp_path, signer) -> None:
    ctx = make_ctx(tmp_path / "state", signer)
    env = signer.envelope(start_obj(signer))
    assert verify_start(env, ctx)["ok"]
    del ctx  # the host ends
    ctx2 = make_ctx(tmp_path / "state", signer)
    assert verify_start(env, ctx2)["rule"] == "nonce-spent"


def test_crash_before_answer_reported_unfinished(tmp_path, signer) -> None:
    ctx = make_ctx(tmp_path / "state", signer)
    started(ctx, signer)
    msg, obj = signed_prompt(signer, ctx)
    assert verify_prompt(msg, ctx).ok  # spent `open`, forwarded, the host dies before the agent answers
    start_nonce = ctx.start_nonce

    ctx2 = make_ctx(tmp_path / "state", signer)
    assert ctx2.nonces.unfinished() == [obj["nonce"][:8]]
    reply = verify_start(signer.envelope(start_obj(signer)), ctx2)
    assert reply == {"ok": True, "unfinished": [obj["nonce"][:8]]}
    # The retried word. Under the new start it is `wrong-start`; under its own epoch (as a host that
    # kept it would have) it is refused for its nonce, with its own code.
    assert verify_prompt(msg, ctx2).rule == "wrong-start"
    ctx2.start_nonce, ctx2.last_seq = start_nonce, 0
    ctx2.acp_sessions.add(ACP_SESSION)
    v = verify_prompt(msg, ctx2)
    assert v.rule == "nonce-unfinished"
    assert v.reply["error"] == {"code": -32011, "message": "refused", "data": {"rule": "nonce-unfinished"}}


def test_answered_not_reported(tmp_path, signer) -> None:
    ctx = make_ctx(tmp_path / "state", signer)
    started(ctx, signer)
    msg, obj = signed_prompt(signer, ctx)
    assert verify_prompt(msg, ctx).ok
    assert ctx.nonces.answered(obj["nonce"], NOW)
    start_nonce = ctx.start_nonce

    ctx2 = make_ctx(tmp_path / "state", signer)
    assert ctx2.nonces.unfinished() == []
    ctx2.start_nonce = start_nonce
    ctx2.acp_sessions.add(ACP_SESSION)
    assert verify_prompt(msg, ctx2).rule == "nonce-spent"


def test_in_flight_prompt_of_this_process_is_spent_not_unfinished(ctx, signer) -> None:
    started(ctx, signer)
    msg, _ = signed_prompt(signer, ctx)
    assert verify_prompt(msg, ctx).ok
    ctx.last_seq = 0
    assert verify_prompt(msg, ctx).rule == "nonce-spent"
    assert ctx.nonces.unfinished() == []


def _state_file(state) -> None:
    state.mkdir(mode=0o700)


def test_corrupt_store_fails_closed(tmp_path, signer) -> None:
    state = tmp_path / "state"
    _state_file(state)
    HostFile(state).save("acp_nonces", "garbage{")
    ctx = make_ctx(state, signer)
    assert ctx.nonces.broken
    assert start_rule(ctx, signer) == "nonce-store"
    HostFile(state).save("acp_nonces", json.dumps({"n": [1, "maybe"]}))
    assert make_ctx(state, signer).nonces.broken
    (state / "acp_nonces").unlink()
    assert start_rule(ctx, signer) == "nonce-store"  # until the host restarts after the removal


def test_a_store_file_removed_while_the_host_runs_is_corrupt(tmp_path) -> None:
    """Review finding 6: `_current` read a missing file as empty and the next spend rewrote it without
    the nonces of earlier runs, so a still-valid word from an earlier run would pass."""
    state = tmp_path / "state"
    store = NonceStore(state, boot=NOW - 10_000)
    store.spend("n1", iat=NOW, exp=NOW + 300, now=NOW)
    (state / "acp_nonces").unlink()
    assert _rule(store, "n2", iat=NOW, exp=NOW + 300, now=NOW) == "nonce-store"
    assert store.broken and not (state / "acp_nonces").exists()   # not written again
    assert store.answered("n1", NOW) is False and not (state / "acp_nonces").exists()
    assert _rule(store, "n3", iat=NOW, exp=NOW + 300, now=NOW) == "nonce-store"


def test_unreadable_store_fails_closed(tmp_path, signer) -> None:
    state = tmp_path / "state"
    _state_file(state)
    HostFile(state).save("acp_nonces", "{}")
    os.chmod(state / "acp_nonces", 0o644)  # open to the world: HostFile refuses to read it
    ctx = make_ctx(state, signer)
    assert start_rule(ctx, signer) == "nonce-store"


def test_lost_store_boot_fence(tmp_path, signer) -> None:
    clock = Clock(NOW + 5)
    ctx = make_ctx(tmp_path / "state", signer, clock=clock, boot=NOW)
    assert ctx.nonces.fenced(NOW + 5)
    assert start_rule(ctx, signer, iat=NOW - 10, exp=NOW + 300) == "boot-fence"
    assert start_rule(ctx, signer, iat=NOW + 59, exp=NOW + 300) == "boot-fence"
    clock.now = NOW + 61
    assert start_rule(ctx, signer, iat=NOW + 60, exp=NOW + 300) == "ok"
    clock.now = NOW + 661
    assert start_rule(ctx, signer, iat=NOW + 100, exp=NOW + 700) == "ok"
    assert start_rule(ctx, signer, iat=NOW + 120, exp=NOW + 700) == "ok"
    clock.now = NOW + 661
    ctx2 = make_ctx(tmp_path / "state", signer, clock=clock, boot=NOW + 600)  # the file's fence is over
    assert not ctx2.nonces.fenced(NOW + 661) and ctx2.nonces.fence_until == NOW + 660
    assert start_rule(ctx2, signer, iat=NOW + 200, exp=NOW + 700) == "ok"


def test_full_store_refuses(tmp_path, signer) -> None:
    state = tmp_path / "state"
    _state_file(state)
    entries = {b64u(i.to_bytes(16, "big")): [NOW + 300, "answered"] for i in range(NONCES_MAX)}
    entries[b64u(b"\xff" * 16)] = [NOW - 61, "answered"]  # past exp + 60: not counted
    HostFile(state).save("acp_nonces", json.dumps({"v": 1, "fence_until": 0, "nonces": entries}))
    ctx = make_ctx(state, signer)
    assert start_rule(ctx, signer) == "nonce-full"
    assert len(unb64u(next(iter(entries)))) == 16


def test_store_file_is_private(tmp_path, signer) -> None:
    ctx = make_ctx(tmp_path / "state", signer)
    started(ctx, signer)
    assert (tmp_path / "state" / "acp_nonces").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "state").stat().st_mode & 0o777 == 0o700


def test_spend_store_level(tmp_path) -> None:
    store = NonceStore(tmp_path / "state", boot=NOW - 10_000)
    store.spend("n1", iat=NOW, exp=NOW + 10, now=NOW)
    with pytest.raises(Exception, match="nonce-spent"):
        store.spend("n1", iat=NOW, exp=NOW + 10, now=NOW)
    store.spend("n1", iat=NOW + 100, exp=NOW + 110, now=NOW + 71)  # forgotten after exp + 60


def _rule(store: NonceStore, nonce: str, *, iat: int, exp: int, now: int) -> str:
    try:
        store.spend(nonce, iat=iat, exp=exp, now=now)
    except SignedObjectError as exc:
        return exc.rule
    return "ok"


def test_fence_survives_a_restart_inside_its_window(tmp_path) -> None:
    """Review finding 1: the first spend wrote the file, and a host restarted at T+70 was no longer
    fenced, so a word signed at T-100 (valid until T+500) passed."""
    state, t = tmp_path / "state", NOW
    a = NonceStore(state, boot=t)                                            # store lost: A fences itself
    assert _rule(a, "old-0", iat=t - 100, exp=t + 500, now=t) == "boot-fence"
    assert _rule(a, "fresh-1", iat=t + 61, exp=t + 300, now=t + 61) == "ok"  # signed after boot + 60
    b = NonceStore(state, boot=t + 70)                                       # restarted: the file exists
    assert _rule(b, "old-0", iat=t - 100, exp=t + 500, now=t + 70) == "boot-fence"
    assert b.fence_until == t + 660 and b.fenced(t + 70)
    assert _rule(b, "fresh-1", iat=t + 61, exp=t + 300, now=t + 70) == "nonce-unfinished"  # A kept it
    assert _rule(b, "edge-2", iat=t + 59, exp=t + 900, now=t + 659) == "boot-fence"
    c = NonceStore(state, boot=t + 660)                                      # the window is over
    assert not c.fenced(t + 660)
    assert _rule(c, "edge-2", iat=t + 59, exp=t + 900, now=t + 660) == "ok"
    assert json.loads((state / "acp_nonces").read_text())["fence_until"] == t + 660  # never moved
    # the fence's end is on disk before the first word: a crash before any spend keeps it too
    NonceStore(tmp_path / "other", boot=t)
    assert json.loads((tmp_path / "other" / "acp_nonces").read_text()) == {"v": 1, "fence_until": t + 660,
                                                                          "nonces": {}}


def _store_with(state, text: str) -> NonceStore:
    path = state / "acp_nonces"
    path.write_text(text)
    os.chmod(path, 0o600)
    return NonceStore(state, boot=NOW)


@pytest.mark.parametrize("text", [
    "",                                    # empty: was read as lost, and the first spend lifted the fence
    "{}",                                  # a bare object: lifted the fence at once
    json.dumps({"n": [NOW, "answered"]}),  # the old flat form
])
def test_empty_bare_or_flat_store_is_corrupt(tmp_path, signer, text) -> None:
    state = tmp_path / "state"
    _state_file(state)
    path = state / "acp_nonces"
    path.write_text(text)
    os.chmod(path, 0o600)
    ctx = make_ctx(state, signer, boot=NOW)
    assert ctx.nonces.broken
    assert start_rule(ctx, signer) == "nonce-store"
    assert path.read_text() == text                          # left for a person to remove


def test_store_is_exactly_the_v1_form(tmp_path) -> None:
    state = tmp_path / "state"
    _state_file(state)
    assert not _store_with(state, json.dumps({"v": 1, "fence_until": 0, "nonces": {}})).broken
    for data in ({"v": 1, "nonces": {}}, {"v": 1, "fence_until": 0}, {"fence_until": 0, "nonces": {}},
                 {"v": 2, "fence_until": 0, "nonces": {}}, {"v": True, "fence_until": 0, "nonces": {}},
                 {"v": 1, "fence_until": 1.5, "nonces": {}}, {"v": 1, "fence_until": "0", "nonces": {}},
                 {"v": 1, "fence_until": 0, "nonces": []}, {"v": 1, "fence_until": 0, "nonces": {}, "x": 1},
                 {"v": 1, "fence_until": 0, "nonces": {"n": [NOW, "maybe"]}}, [1]):
        assert _store_with(state, json.dumps(data)).broken, data


def test_store_file_v1_round_trips(tmp_path) -> None:
    state = tmp_path / "state"
    _state_file(state)
    a = _store_with(state, json.dumps(
        {"v": 1, "fence_until": NOW + 30, "nonces": {"n-old": [NOW + 100, "answered"]}}))
    assert not a.broken and a.fence_until == NOW + 30 and a.fenced(NOW)
    a.spend("n-open", iat=NOW + 60, exp=NOW + 300, now=NOW + 30)
    a.spend("n-done", iat=NOW + 60, exp=NOW + 300, now=NOW + 30, wait=False)
    assert json.loads((state / "acp_nonces").read_text()) == {
        "v": 1, "fence_until": NOW + 30, "nonces": {"n-old": [NOW + 100, "answered"],
                                                    "n-done": [NOW + 300, "answered"], "n-open": [NOW + 300, "open"]}}
    b = NonceStore(state, boot=NOW + 31)
    assert not b.broken and b.fence_until == NOW + 30 and b.unfinished(NOW + 31) == ["n-open"]
    assert _rule(b, "n-done", iat=NOW + 60, exp=NOW + 300, now=NOW + 31) == "nonce-spent"
    # the tests' helper: a fresh store with no fence, never over one that exists
    NonceStore.create_empty(tmp_path / "fresh")
    assert json.loads((tmp_path / "fresh" / "acp_nonces").read_text()) == {"v": 1, "fence_until": 0, "nonces": {}}
    assert NonceStore(tmp_path / "fresh", boot=NOW).fence_until == 0
    with pytest.raises(FileExistsError):
        NonceStore.create_empty(state)


# --- logs --------------------------------------------------------------------------------------

def test_signed_log_has_no_content(ctx, signer, logs) -> None:
    started(ctx, signer)
    msg, obj = signed_prompt(signer, ctx, digest="0" * 64)
    verify_prompt(msg, ctx)
    assert logs == [{"kind": "acp-prompt", "rule": "digest", "session": ctx.session, "key": signer.kid,
                     "nonce": obj["nonce"][:8]}]
    assert TEXT not in json.dumps(logs)


# --- the signer file ---------------------------------------------------------------------------

def test_signer_file_writable_refused(tmp_path, signer) -> None:
    path = tmp_path / "signers"
    path.write_text(f"# pins\n\n{signer.anchor} {b64u(signer.spki)}\n")
    for mode in (0o666, 0o620, 0o602):
        os.chmod(path, mode)
        with pytest.raises(SignerFileError, match="writable"):
            load_signers(path)
    os.chmod(path, 0o644)
    assert load_signers(path) == {signer.anchor: (signer.spki,)}
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(SignerFileError):
        load_signers(link)


def test_signer_file_malformed_refused(tmp_path, signer) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519
    ed = ed25519.Ed25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    path = tmp_path / "signers"
    for text in ("", "# only a comment\n", f"{signer.anchor}\n", f"a b {b64u(signer.spki)}\n",
                 f"owner {b64u(signer.spki)}=\n", f"owner {b64u(ed)}\n", "owner AAAA\n"):
        path.write_text(text)
        os.chmod(path, 0o600)
        with pytest.raises(SignerFileError):
            load_signers(path)
