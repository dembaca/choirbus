"""The console's answer to a permission prompt (#1380, RT-6.13; ADR-015 "the console's route for a
permission prompt's answer", ADR-022's amendment of 2026-12-23).

The browser posts ``{"agent","request","behavior"}``, with a ``proof`` for ``allow`` and a
``prompt_ref`` for ``deny``, to ``POST /v1/prompts/answer``; the server adds ``v`` and ``kind``,
and publishes the rest unchanged on ``<bus>.ans.<home>.<anchor>``, the home the one the agent's
attestation states and the anchor the login's own. The server never judges a proof: whether an
``allow`` counts is the asking host's check. An ``allow`` without a proof is never published.

Pure here: the request's decoder, the published body and the name of a prompt in a no.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from choirbus import natsbus, signedobj

PATH = "/v1/prompts/answer"
DENY_MAX = 512                # bytes of the browser's body for a no
ALLOW_MAX = 8192              # and for a yes, which carries the proof
BODY_MAX = 8192               # the published body (the host drops a longer one)
PROOF_CHARS_MAX = 7680
BEHAVIORS = ("allow", "deny")
PROMPT_REF_PREFIX = b"choirbus.permission.prompt_ref.v1:"
_KEYS = frozenset({"agent", "request", "behavior"})
_MORE = frozenset({"proof", "prompt_ref"})
_REQUEST = re.compile(r"[a-km-z]{5}")
_HEX64 = re.compile(r"[0-9a-f]{64}")


class BadRequest(ValueError):
    """The browser's body is not a verdict request; the text names the rule, never the body."""


class TooBig(BadRequest):
    """The body is over its bound: a 413."""


class Proof(ValueError):
    """An allow without a proof, or a deny with one: a 409, ahead of the other rules."""


@dataclass(frozen=True)
class Request:
    agent: str
    request: str           # Claude Code's five letters
    behavior: str          # allow or deny
    proof: str = ""        # allow's: base64url of the signed envelope, passed on unread
    prompt_ref: str = ""   # deny's: which prompt the page showed
    home: str = ""         # from the agent's attestation, never from the browser

    # --- what answers.Bounds tells answers apart by (one Bounds for each behavior) ---
    @property
    def ask(self) -> str:
        return f"{self.agent}/{self.request}"

    @property
    def choice(self) -> str:
        """With ``ask`` and ``signed``: the same answer is the same body."""
        return hashlib.sha256((self.proof or self.prompt_ref).encode("ascii")).hexdigest()

    @property
    def signed(self) -> str:
        """The ten seconds count for each proof, so a new gesture after a refused one goes at
        once; a no has none, and counts for the prompt."""
        return self.choice if self.proof else ""


def prompt_ref(salt: str) -> str:
    """The name of the prompt with ``salt`` (base64url) in a no: never the salt itself, which must
    not lie on the bus."""
    return hashlib.sha256(PROMPT_REF_PREFIX + signedobj.unb64u(salt)).hexdigest()


def _is_proof(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if not 0 < len(value) <= PROOF_CHARS_MAX:
        return False
    try:
        signedobj.unb64u(value)
    except signedobj.SignedObjectError:
        return False
    return True


def _is_agent(value: Any) -> bool:
    return isinstance(value, str) and natsbus.agent_ok(value)


def _is_request(value: Any) -> bool:
    return isinstance(value, str) and _REQUEST.fullmatch(value) is not None


def _is_ref(value: Any) -> bool:
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


# each key's form, and what a body that breaks it is told
_FORMS: dict[str, tuple[Callable[[Any], bool], str]] = {
    "agent": (_is_agent, "agent: an agent's name"),
    "request": (_is_request, "request: the prompt's five letters"),
    "behavior": (BEHAVIORS.__contains__, "behavior: allow or deny"),
    "proof": (_is_proof, "proof: base64url of a signed envelope, within its bound"),
    "prompt_ref": (_is_ref, "prompt_ref: 64 lower-case hex"),
}


def _object(raw: bytes) -> dict[str, Any]:
    """The body as an object, no key twice at any depth."""
    if len(raw) > ALLOW_MAX:
        raise TooBig("the body is larger than its bound")
    try:
        doc = signedobj.loads(raw, ALLOW_MAX)
    except signedobj.SignedObjectError:
        raise BadRequest("the body is no JSON object") from None
    if not isinstance(doc, dict):
        raise BadRequest("the body is no JSON object")
    return doc


def _check_proof(doc: dict[str, Any]) -> None:
    """A yes has a proof, a no has none (``null`` is a matter of form, ``_check_forms``)."""
    behavior = doc.get("behavior")
    missing = behavior == "allow" and "proof" not in doc
    surplus = behavior == "deny" and doc.get("proof") is not None
    if missing or surplus:
        raise Proof("an allow takes a proof, a deny none")


def _check_forms(doc: dict[str, Any]) -> None:
    if not _KEYS <= set(doc) <= _KEYS | _MORE:
        raise BadRequest("the body takes agent, request, behavior, and proof or prompt_ref")
    for key, value in doc.items():
        fits, why = _FORMS[key]
        if not fits(value):
            raise BadRequest(why)
    if (doc["behavior"] == "allow") == ("prompt_ref" in doc):
        raise BadRequest("prompt_ref: a deny names its prompt, an allow takes none")


def decode_request(raw: bytes) -> Request:
    """Strict: exactly the keys above in their form; Proof, or BadRequest (TooBig)."""
    doc = _object(raw)
    _check_proof(doc)
    if len(raw) > DENY_MAX and doc.get("behavior") != "allow":
        raise TooBig("the body is larger than 512 bytes")
    _check_forms(doc)
    return Request(agent=doc["agent"], request=doc["request"], behavior=doc["behavior"],
                   proof=doc.get("proof", ""), prompt_ref=doc.get("prompt_ref", ""))


def body(req: Request) -> bytes:
    """The published body. An allow without a proof is never made."""
    doc: dict[str, Any] = {"v": 1, "kind": "verdict", "agent": req.agent, "request": req.request,
                           "behavior": req.behavior}
    if req.behavior == "allow":
        if not req.proof:
            raise Proof("an allow takes a proof")
        doc["proof"] = req.proof
    elif req.prompt_ref:
        doc["prompt_ref"] = req.prompt_ref
    out = json.dumps(doc, separators=(",", ":")).encode("ascii")
    if len(out) > BODY_MAX:
        raise BadRequest("the published body is over its bound")
    return out
