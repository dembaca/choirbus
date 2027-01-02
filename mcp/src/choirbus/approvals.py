"""A signed approval at the asking host (ADR-022 points 3 to 5, #1047; RT-6.11 step 8, RT-6.56), and the
check of a signed permission verdict (its amendment of 2026-12-23, #1380; RT-6.13 step 11).

A person's approval of an `effect` or `host` ask is an object they signed with a key only they hold;
the asking agent's own server checks it, by its own clock, against the keys it pinned (`trust.State`,
which `ownerkeys.overlay` makes from the login service's key list record). The console, the login
service and NATS can drop a signed answer, none can change it unseen.

The object comes in an **envelope** (`{"v":1,"kind":"envelope","object":<b64u>,"proofs":{…}}`, as the
trust objects do, `pinning.make_envelope`):

- `host`: proofs `assertion`, a passkey's WebAuthn assertion over the approval's bytes (a fresh
  gesture); the approval's `key` is the passkey's credential id;
- `effect`: proofs `session_signature` (ECDSA P-256, SHA-256, raw r||s over the approval's bytes) and
  `certificate` (an envelope of kind `session-key`, base64url, with an `assertion` of a pinned
  passkey over the certificate's bytes); the approval's `key` is base64url(SHA-256(the session key's
  SPKI)).

A signed permission verdict (`signed-verdict`) comes in the same envelope with an `assertion`, always a
fresh gesture. The kind is among the signed bytes and each check takes its own alone, so neither passes
for the other.

`verify` and `verify_verdict` check in the order of ADR-022 point 5 and raise `SignedObjectError` with a
rule word; they read no clock. `NonceStore` is the one thing that is kept: one approval approves one ask
once, so a used nonce is remembered on disk until its `exp` plus the skew, and beside it the one console
answer that spent it (`Binding`, #1653): only that answer, delivered again to the same session after its
process ended before the hand-over, passes once more.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import os
import threading
import time
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from . import keystore, signedobj, trust
from .signedobj import SignedObjectError, b64u, unb64u

log = logging.getLogger(__name__)

_ASSERTION = {"authenticator_data", "client_data_json", "signature"}
NONCES_ENTRY = "approval_nonces"
LOCK_SEC = 2.0  # how long a claim waits for the lock of the nonces
NONCES_MAX = 4096  # used nonces kept at most; a full store refuses further approvals (fail closed)
BINDINGS_ENTRY = "approval_bindings"  # an entry of its own: `approval_nonces` stays nonce -> exp for older hosts
BINDINGS_MAX = 256  # answers bound at most (each until its approval's `exp` plus the skew); past it none is kept
_BINDINGS_BYTES = 256 * 1024  # the entry as read: BINDINGS_MAX of the longest names fit
_BOUND = {"agent": str, "ask": str, "person": str, "seq": int, "at": int, "exp": int}
SESSION_LIFE_DEFAULT = signedobj.SESSION_KEY_LIFE  # the longest session key life a host accepts by default


def _refuse(rule: str, text: str) -> SignedObjectError:
    return SignedObjectError(rule, text)


@dataclass(frozen=True)
class AskFacts:
    """What the asking server knows of the ask an approval is for: its own open ask (`own`), its card's
    v3 digest and typed action. Built from the server's own record, never from the approval."""

    id: str
    agent: str
    home: str
    card: str
    cls: str
    action: str
    object: str
    scope: str
    answers: tuple[str, ...]
    open: bool = True
    own: bool = True


@dataclass(frozen=True)
class Verified:
    """An approval that passed: whose it is and what it chose, and the nonce to spend."""

    signer: str
    answer: str
    cls: str
    ask: str
    nonce: str
    exp: int
    key: str


@dataclass(frozen=True)
class OpenPrompt:
    """What this server knows of its own open permission prompt, built from its own record, never from the
    verdict: `home` and `agent` as the server names itself, Claude Code's `request` id, the `tool`, the
    `digest` it made of the text it sent (`signedobj.prompt_digest`), whether the text was whole and
    `offered` for a signature, and the anchors of the person the prompt went `to` and of the agent's
    attested `owner`."""

    home: str
    agent: str
    request: str
    tool: str
    digest: str
    offered: bool
    to: str
    owner: str


@dataclass(frozen=True)
class VerifiedVerdict:
    """A verdict that passed, its nonce spent: `signer` allows the one call that `request` asks for."""

    signer: str
    request: str
    key: str


@dataclass(frozen=True)
class Envelope:
    obj: Mapping[str, Any]
    raw: bytes
    proofs: Mapping[str, Any]


def _assertion(proof: Any) -> dict[str, bytes]:
    if not isinstance(proof, dict) or set(proof) != _ASSERTION:
        raise _refuse("proof", "an assertion has authenticator_data, client_data_json and signature")
    return {k: unb64u(v) for k, v in proof.items()}


def parse_envelope(raw: bytes, kind: str) -> Envelope:
    """The envelope of a `signed-approval`, a `session-key` or a `signed-verdict`, strictly (canonical bytes, exactly the
    proofs its class needs, each well formed). No signature is checked here."""
    env = signedobj.loads(raw, signedobj.MAX_OBJECT_BYTES)
    if not isinstance(env, dict) or set(env) != {"v", "kind", "object", "proofs"} \
            or env["v"] != signedobj.V or isinstance(env["v"], bool) or env["kind"] != "envelope":
        raise _refuse("envelope", "not an envelope of v 1")
    if signedobj.canonical(env) != raw:
        raise _refuse("not-canonical", "the envelope is not in canonical bytes")
    obj_raw = unb64u(env["object"])
    got, obj = signedobj.parse_approval(obj_raw)
    if got != kind:
        raise _refuse("kind", f"a {kind} is needed")
    proofs = env["proofs"]
    if not isinstance(proofs, dict):
        raise _refuse("proof", "the proofs are no object")
    want = _proofs(kind, obj)
    if set(proofs) != want:
        raise _refuse("proof", f"this {kind} carries exactly {sorted(want)}")
    if "assertion" in proofs:
        _assertion(proofs["assertion"])
    for name in ("session_signature", "certificate"):
        if name in proofs:
            unb64u(proofs[name])
    return Envelope(obj, obj_raw, proofs)


def _proofs(kind: str, obj: Mapping[str, Any]) -> set[str]:
    if kind in ("session-key", "signed-verdict") or obj["class"] == "host":
        return {"assertion"}
    return {"session_signature", "certificate"}


def make_envelope(obj: Mapping[str, Any], proofs: Mapping[str, Any]) -> bytes:
    """The canonical bytes of an envelope (the console and the tests make them)."""
    return signedobj.canonical({"v": signedobj.V, "kind": "envelope",
                                "object": b64u(signedobj.canonical(obj)), "proofs": dict(proofs)})


def key_id(spki: bytes) -> str:
    """The id of a session key: base64url(SHA-256(its SPKI))."""
    return b64u(hashlib.sha256(spki).digest())


# --- the checks, in ADR-022 point 5's order ----------------------------------------------------

def _check_ask(obj: Mapping[str, Any], ask: AskFacts) -> None:
    if not ask.open or not ask.own:
        raise _refuse("ask", "the ask is not open or not this session's own")
    if obj["ask"] != ask.id or obj["agent"] != ask.agent:
        raise _refuse("other-ask", "the approval is for another ask")  # #1881: told to nobody, as before
    same = (obj["class"] == ask.cls
            and obj["action"] == ask.action and obj["object"] == ask.object and obj["scope"] == ask.scope
            and hmac.compare_digest(obj["card"], ask.card))
    if not same:
        raise _refuse("card", "the approval is not for this ask's card and typed action")
    if obj["answer"] not in ask.answers:
        raise _refuse("answer", "the answer is none of the ask's")


def _check_times(obj: Mapping[str, Any], now: int, *, life: int, skew: int) -> None:
    if obj["iat"] > now + skew:
        raise SignedObjectError("iat-future", "signed in the future")
    if obj["exp"] <= now:
        raise SignedObjectError("expired", "expired")
    if obj["exp"] > now + life + skew:
        raise SignedObjectError("life", "valid longer than this kind may be")


def _pin(state: trust.State, anchor: str, now: int) -> trust.Pin:
    if not state.pinned or state.problem or not state.rp or not state.origin:
        raise _refuse("not-pinned", "this host has no usable pins")
    pin = next((p for p in state.pins if p.anchor == anchor), None)
    if pin is None or not pin.live(now):
        raise _refuse("signer", "the signer is no pinned person with a live pin")
    return pin


def _approving_keys(pin: trust.Pin) -> list[Mapping[str, str]]:
    ok = pin.approves
    return [k for k in pin.keys if ok is None or k["cred"] in ok]


def can_sign(state: trust.State, anchor: str, now: int) -> bool:
    """Whether `anchor` is a pinned person with a live pin and a key that approves: only of such a one can
    `verify_verdict` take a verdict, so only such a one is offered a signature."""
    try:
        return bool(_approving_keys(_pin(state, anchor, now)))
    except SignedObjectError:
        return False


def _check_passkey(proof: Any, key: Mapping[str, str], raw: bytes, state: trust.State) -> None:
    a = _assertion(proof)
    signedobj.verify_assertion(
        public=unb64u(key["pub"]), alg=key["alg"], authenticator_data=a["authenticator_data"],
        client_data_json=a["client_data_json"], signature=a["signature"], challenge_bytes=raw,
        rp_id=state.rp, origin=state.origin)


def _check_gesture(env: Envelope, pin: trust.Pin, state: trust.State) -> None:
    """The passkey's assertion over the object itself, by the pinned key it names, which must approve."""
    key = next((k for k in _approving_keys(pin) if k["cred"] == env.obj["key"]), None)
    if key is None:
        raise _refuse("signer", "the object's key is none of the person's pinned keys that approve")
    _check_passkey(env.proofs["assertion"], key, env.raw, state)


def _verify_session_signature(spki: bytes, raw: bytes, signature: bytes) -> None:
    """ECDSA P-256 with SHA-256 over `raw`, the value raw r||s (IEEE P1363) as WebCrypto gives it."""
    try:
        key = serialization.load_der_public_key(spki)
    except (ValueError, TypeError):
        raise _refuse("session-key", "the session key is not SPKI") from None
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise _refuse("session-key", "the session key is not a P-256 key")
    if len(signature) != 64:
        raise _refuse("session-signature", "the session key's signature is not a raw r||s of 64 bytes")
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    try:
        key.verify(encode_dss_signature(r, s), raw, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise _refuse("session-signature", "the session key's signature does not verify") from None


def _check_certificate(cert_raw: bytes, approval: Mapping[str, Any], ask: AskFacts, pin: trust.Pin,
                       state: trust.State, now: int, life: int, skew: int) -> bytes:
    """The certificate of an `effect` approval's session key: returns the session key's SPKI."""
    env = parse_envelope(cert_raw, "session-key")
    cert = env.obj
    if cert["signer"] != approval["signer"]:
        raise _refuse("certificate", "the certificate is another person's")
    _check_times(cert, now, life=life, skew=skew)
    if "effect" not in cert["classes"] or ask.home not in cert["homes"]:
        raise _refuse("certificate", "the certificate does not cover this class and home")
    spki = unb64u(cert["pub"])
    if key_id(spki) != approval["key"]:
        raise _refuse("certificate", "the approval's key is not the certificate's")
    last: SignedObjectError | None = None
    for key in _approving_keys(pin):
        try:
            _check_passkey(env.proofs["assertion"], key, env.raw, state)
            return spki
        except SignedObjectError as exc:
            last = exc
    raise last or _refuse("signer", "no pinned key of the person counts for approvals")


def verify(raw: bytes, ask: AskFacts, state: trust.State, now: int, *,
           session_life: int = SESSION_LIFE_DEFAULT, skew: int = signedobj.SKEW_SEC,
           valid_at: int | None = None) -> Verified:
    """The signed approval in `raw` (an envelope) for `ask`, or a SignedObjectError whose `rule` says
    why not: format, ask and card, time, signer, the passkey's assertion (`host`) or the certificate
    and the session key's signature (`effect`). The nonce is not spent here (`NonceStore.claim`).

    `valid_at` (#1653) is the time the approval's and its certificate's `iat` and `exp` are held
    against instead of `now`: the server time of the one answer that spent the nonce, when that
    answer comes again (`NonceStore.bound`). The pin, its keys and every signature are checked
    against `state` and `now` all the same."""
    env = parse_envelope(raw, "signed-approval")
    obj = env.obj
    at = now if valid_at is None else valid_at
    _check_ask(obj, ask)
    _check_times(obj, at, life=signedobj.APPROVAL_LIFE, skew=skew)
    pin = _pin(state, obj["signer"], now)
    if obj["class"] == "host":
        _check_gesture(env, pin, state)
    else:
        spki = _check_certificate(unb64u(env.proofs["certificate"]), obj, ask, pin, state, at,
                                  session_life, skew)
        _verify_session_signature(spki, env.raw, unb64u(env.proofs["session_signature"]))
    return Verified(obj["signer"], obj["answer"], obj["class"], obj["ask"], obj["nonce"], obj["exp"], obj["key"])


def nonce_of(raw: bytes) -> str:
    """The nonce of the signed approval in `raw`, parsed strictly; nothing is checked here."""
    return str(parse_envelope(raw, "signed-approval").obj["nonce"])


def names(raw: bytes, ask: str, card: str, answer: str) -> bool:
    """Whether `raw` parses as a signed approval for the ask `ask`, the card `card` and the `answer` — its own
    fields read, no signature checked (#1881). This is as far as a notice for the `card` rule can rest: verify
    checks the ask and the card before any signature (`_check_ask`), so a proof that does not parse, or that names
    another ask, card or answer, is no evidence that the person's signature failed on the card, and stays a log
    line."""
    try:
        obj = parse_envelope(raw, "signed-approval").obj
        return (obj["ask"] == ask and obj["answer"] == answer and isinstance(obj["card"], str)
                and hmac.compare_digest(obj["card"], card))
    except (SignedObjectError, ValueError, UnicodeError, KeyError, TypeError):
        return False


def signer_of(raw: bytes) -> str:
    """The person `raw` names as its signer, "" where it does not parse as a signed approval — its own field read,
    no signature checked (#1881). A refusal is a person's own only where this is the person who answers: an approval
    that names someone else says nothing about the answering person's signature, whatever rule refuses it."""
    try:
        signer = parse_envelope(raw, "signed-approval").obj["signer"]
    except (SignedObjectError, ValueError, UnicodeError, KeyError, TypeError):
        return ""
    return signer if isinstance(signer, str) else ""


# --- one approval approves one ask once --------------------------------------------------------

@dataclass(frozen=True)
class Binding:
    """The one console answer that spends an approval's nonce (#1653, RT-6.56 step 5): the asking
    session's NATS name, its ask's id, the person's anchor, the answer's stream sequence and its
    server time in milliseconds. The sequence alone is not enough: a new stream gives it out again."""

    agent: str
    ask: str
    person: str
    seq: int
    at: int

    def whole(self) -> bool:
        return all((self.agent, self.ask, self.person, self.seq > 0, self.at > 0))

    def record(self, exp: int) -> dict[str, Any]:
        return {"agent": self.agent, "ask": self.ask, "person": self.person, "seq": self.seq, "at": self.at,
                "exp": exp}


def _field_ok(got: Any, kind: type) -> bool:
    """A field of a binding's record: of exactly its type (no bool for a number), a text not empty, a number above 0."""
    if type(got) is not kind:
        return False
    return got > 0 if isinstance(got, int) else bool(got)


def _bound_record(value: Any) -> dict[str, Any]:
    """One record of `approval_bindings`, strictly: exactly the six fields, each of its type, none empty."""
    if not isinstance(value, dict) or set(value) != set(_BOUND):
        raise ValueError("approval_bindings does not decode")
    if not all(_field_ok(value[name], kind) for name, kind in _BOUND.items()):
        raise ValueError("approval_bindings does not decode")
    return value


class NonceStore:
    """The used nonces, kept on disk (the login store's `approval_nonces`) until their `exp` plus the
    skew, across restarts. `claim` is the one place a nonce is spent: True the first time, False for
    a nonce already used or when the store is full or cannot be written (fail closed), and for an
    approval whose `exp` plus the skew is over (its nonce would be forgotten at once).

    A console answer's claim names its `Binding`, kept in the entry `approval_bindings` once the
    nonce is spent, under the same lock and for the same time (#1653). A used nonce then passes
    once more per process, and only for a claim whose binding is the kept one in every field: the
    answer the first process took and did not hand over. Any other session, ask, person, sequence
    or server time and a nonce spent without a binding (a permission verdict's, an older host's)
    stay refused.

    `approval_nonces` alone says that an approval was used, and it keeps its form, nonce to `exp`:
    an older host that shares the store refuses every approval when it reads anything else there.
    The binding only ever lets one more answer pass, so it never refuses a new approval: where
    `approval_bindings` cannot be read, does not decode (a later version's field among the reasons),
    is full or cannot be written, the nonce is spent without one, as before #1653, the entry is
    left as it is, and a repeat stays "used before"."""

    def __init__(self, store: keystore.HostFile | None = None) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._passed: dict[str, int] = {}  # nonce -> exp: what this process let pass, each once

    def _host(self) -> keystore.HostFile:
        return self._store or keystore.HostFile(keystore.store_directory())

    def _load(self) -> dict[str, int]:
        text = self._host().load(NONCES_ENTRY)
        if text is None:
            return {}
        data = json.loads(text)
        if not isinstance(data, dict) or not all(isinstance(v, int) for v in data.values()):
            raise ValueError("approval_nonces does not decode")
        return {str(k): int(v) for k, v in data.items()}

    @contextlib.contextmanager
    def _file_lock(self) -> Iterator[None]:
        """An exclusive lock over load and save, so that the sessions of one host (one login store) never
        both spend the same nonce: tried again for LOCK_SEC, a lock that cannot be had fails closed."""
        directory = self._host().directory
        fd = -1
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            fd = os.open(directory / (NONCES_ENTRY + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            end = time.monotonic() + LOCK_SEC
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise OSError("the lock of the used nonces is held") from None
                    time.sleep(0.02)
        except OSError:
            if fd >= 0:
                os.close(fd)
            raise
        try:
            yield
        finally:
            os.close(fd)

    def _load_bound(self) -> dict[str, dict[str, Any]]:
        text = self._host().load(BINDINGS_ENTRY, _BINDINGS_BYTES)
        if text is None:
            return {}
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("approval_bindings does not decode")
        return {str(n): _bound_record(v) for n, v in data.items()}

    def claim(self, nonce: str, exp: int, now: int, *, skew: int = signedobj.SKEW_SEC,
              binding: Binding | None = None) -> bool:
        if binding is not None and not binding.whole():
            binding = None  # an answer that names no session: spent as without one, never again
        with self._lock:
            try:
                with self._file_lock():
                    return self._claim(nonce, exp, now, skew, binding)
            except (OSError, ValueError, keystore.KeyStoreError):
                return False

    def bound(self, nonce: str, binding: Binding, now: int, *, skew: int = signedobj.SKEW_SEC) -> bool:
        """Whether `nonce` is spent and `binding` is the answer that spent it, in every field: asked
        before an approval that has expired since is held against that answer's own time (`verify`'s
        `valid_at`). Nothing is written; `claim` decides again. Fail closed as `claim`."""
        with self._lock:
            try:
                with self._file_lock():
                    return nonce in self._used(now, skew) and self._same(nonce, binding, self._kept(now, skew))
            except (OSError, ValueError, keystore.KeyStoreError):
                return False

    def _used(self, now: int, skew: int) -> dict[str, int]:
        return {n: e for n, e in self._load().items() if e + skew > now}

    def _kept(self, now: int, skew: int) -> dict[str, dict[str, Any]] | None:
        """The bindings still kept; None when the entry cannot be read or does not decode."""
        try:
            return {n: r for n, r in self._load_bound().items() if r["exp"] + skew > now}
        except (OSError, ValueError, keystore.KeyStoreError) as exc:
            log.warning("approvals: approval_bindings is not read (%s)", type(exc).__name__)
            return None

    @staticmethod
    def _same(nonce: str, binding: Binding, bound: Mapping[str, Mapping[str, Any]] | None) -> bool:
        kept = bound.get(nonce) if bound is not None else None
        if kept is None or not binding.whole():
            return False
        return bool(kept == binding.record(kept["exp"]))

    def _claim(self, nonce: str, exp: int, now: int, skew: int, binding: Binding | None) -> bool:
        if exp + skew <= now:
            return False  # forgotten at once: never taken as new (it ran out between `bound` and here)
        used = self._used(now, skew)
        self._passed = {n: e for n, e in self._passed.items() if e + skew > now}
        if nonce in used:
            return binding is not None and self._again(nonce, exp, binding, self._kept(now, skew))
        if len(used) >= NONCES_MAX:
            return False
        used[nonce] = exp
        self._host().save(NONCES_ENTRY, json.dumps(used, sort_keys=True))
        self._passed[nonce] = exp
        if binding is not None:
            self._bind(nonce, exp, binding, self._kept(now, skew))
        return True

    def _bind(self, nonce: str, exp: int, binding: Binding, bound: dict[str, dict[str, Any]] | None) -> None:
        """Keeps the answer that just spent `nonce`, when it can: after the nonce, so a binding is
        only ever that of the claim that spent its nonce. One that is not kept refuses nothing now;
        the answer then comes no second time."""
        if bound is None or len(bound) >= BINDINGS_MAX:
            return
        bound[nonce] = binding.record(exp)
        try:
            self._host().save(BINDINGS_ENTRY, json.dumps(bound, sort_keys=True))
        except (OSError, keystore.KeyStoreError) as exc:
            log.warning("approvals: approval_bindings is not written (%s)", type(exc).__name__)

    def _again(self, nonce: str, exp: int, binding: Binding,
               bound: Mapping[str, Mapping[str, Any]] | None) -> bool:
        """A used nonce passes once more only for the answer that spent it, and once per process."""
        if nonce in self._passed or bound is None:
            return False
        if not self._same(nonce, binding, bound) or bound[nonce]["exp"] != exp:
            return False
        self._passed[nonce] = exp
        return True


# --- a signed permission verdict (ADR-022's amendment of 2026-12-23, #1380) --------------------

def _names_prompt(obj: Mapping[str, Any], prompt: OpenPrompt) -> bool:
    """Whether the verdict is for this very prompt and its text."""
    same = all(obj[name] == getattr(prompt, name) for name in ("home", "agent", "request", "tool"))
    return same and hmac.compare_digest(obj["digest"].encode(), prompt.digest.encode())


def _check_prompt(obj: Mapping[str, Any], prompt: OpenPrompt | None) -> OpenPrompt:
    if prompt is None:
        raise _refuse("prompt", "the prompt is not open in this process")
    if not _names_prompt(obj, prompt):
        raise _refuse("prompt", "the verdict is not for this prompt and its text")
    if prompt.offered is not True:
        raise _refuse("not-offered", "the prompt was not whole or not offered for a signature")
    return prompt


def still_pinned(verdict: VerifiedVerdict, state: trust.State, now: int) -> bool:
    """Whether the key that signed `verdict` is a key of its signer's live pin that approves, in this `state`:
    asked again when the check has taken a while, just before the call is allowed."""
    try:
        keys = _approving_keys(_pin(state, verdict.signer, now))
    except signedobj.SignedObjectError:
        return False
    return any(k["cred"] == verdict.key for k in keys)


def verify_verdict(raw: bytes, prompt: OpenPrompt | None, sender: str, state: trust.State, now: int,
                   nonces: NonceStore, *, skew: int = signedobj.SKEW_SEC) -> VerifiedVerdict:
    """The signed permission verdict in `raw` (an envelope) for `prompt`, this server's own open prompt with
    the verdict's request id (None: it has none), or a SignedObjectError whose `rule` says why not. `sender`
    is the anchor of the subject it came on. In the order of the amendment's point 8: the format, the prompt,
    the time, the signer (the sender, the agent's attested owner and the person the prompt went to, all one,
    pinned with a live pin), the passkey's assertion, the nonce.

    The nonce is spent here, last, so a refused verdict spends none and a passed one never passes again; a
    store that is full or cannot be written refuses. It may wait for the store's lock: not on the event
    loop. The caller then takes the prompt out of its open ones, and allows the call only if it still was
    there."""
    env = parse_envelope(raw, "signed-verdict")
    obj = env.obj
    prompt = _check_prompt(obj, prompt)
    _check_times(obj, now, life=signedobj.APPROVAL_LIFE, skew=skew)
    if not obj["signer"] == sender == prompt.owner == prompt.to:
        raise _refuse("signer", "the signer is not the sender, the agent's owner and the person asked in one")
    _check_gesture(env, _pin(state, obj["signer"], now), state)
    if not nonces.claim(obj["nonce"], obj["exp"], now, skew=skew):
        raise _refuse("nonce", "used before, or the used nonces cannot be kept")
    return VerifiedVerdict(obj["signer"], obj["request"], obj["key"])
