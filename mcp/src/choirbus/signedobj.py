"""Signed objects of ADR-024 and ADR-022: the canonical bytes, the strict reader and the checks
of the signatures a host makes on them (RT-6.52).

The foundation of the pin store (`trust.py`), the checks at the host (`pinning.py`) and the
console's twin of the encoding (`console/web/src/trust/`; #817). It holds

- the **encoding** (ADR-022 point 3): canonical JSON by the ask card v2's rules
  (`natsbus.ask_card_bytes_v2`: sorted keys, no spaces, UTF-8 not escaped, no NaN) plus four
  rules: integers only, bytes as base64url without padding, nothing but the keys a kind names,
  and a reader that fails closed. `parse` takes the bytes a signature covers and refuses
  everything that does not re-encode to exactly them;
- the **kinds** of ADR-024 a host takes (`owner-key`, `key-added`, `key-removed`): their keys
  and types. What a host does with them (who may sign which, the pins) is `pinning.py`'s. The
  kinds for inviting other persons (`invitation`, `acceptance`, `renewal`, `removal`,
  `withdrawal`) left with 0.123.0: an object of one of them is of an unknown kind and refused.
  Beside them the person's own settings: `follow` (ADR-030, RT-6.54), `chat-approvals`, which
  approvals need a signature (ADR-025's amendment of 2026-12-23, #1379), checked and remembered by
  `approvallevel.py`, by which an unsigned approval of an ask counts (`waiver.py`), and
  `foreign-requests`, whose requests the person's agents answer without an ask (ADR-045, #1495),
  judged by `foreignrecord.py`; and `pattern`, a home owner's organisation pattern for that home (ADR-026
  point 3, #807), judged and kept by `pattern.py` and shown in `bus_info.pattern`; in `ad-hoc` the home has no crown;
- the **checks of a signature** (ADR-022 point 5): a passkey's WebAuthn assertion (ES256,
  EdDSA, RS256) against a public key the host pinned, the owner-key's MAC, the time window by
  the host's own clock.

`tests/vectors/signed-approval.json` is the file the Python, Go and TypeScript implementations
share (ADR-022 point 3); `mcp/tests/test_signedobj.py` runs it.

The module reads no clock and no file and holds no key: the host passes in what it pinned.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

V = 1
INT_MAX = 2**53 - 1  # JavaScript's safe integers: the TypeScript twin reads no more
SKEW_SEC = 60  # ADR-022 point 5: the host's clock against the signer's
MAX_OBJECT_BYTES = 8 * 1024  # ADR-022 point 4's limit of a signed answer, an object is far less

ALGS = ("ES256", "EdDSA", "RS256")
CLASSES = ("approach", "effect", "host")  # ADR-021
KINDS = ("owner-key", "key-added", "key-removed", "follow", "chat-approvals", "foreign-requests", "pattern", "mandate")

# Longest lives, in seconds (ADR-024 points 3, 5 and 6).
OWNER_KEY_LIFE = 10 * 60
KEY_ADDED_LIFE = 7 * 24 * 3600
TERM_MAX = 90 * 24 * 3600
# A mandate's longest term (ADR-025's amendment of 2026-12-30, #1383): 30 days, as the console's
# date field allows today (mandate.MAX_DAYS); a note at most as the bridge's record takes one.
MANDATE_TERM = 30 * 24 * 3600
MANDATE_NOTE_MAX = 200
APPROVAL_LIFE = 10 * 60  # ADR-022 point 3, for the kinds ADR-022 adds

# A permission prompt as a person signs it (ADR-022's amendment of 2026-12-23, points 1 and 2).
PROMPT_SALT_BYTES = 16  # exactly
PROMPT_MAX_BYTES = 4096  # the call and the description together, in UTF-8
_PROMPT_REF = b"choirbus.permission.prompt_ref.v1:"

OWNER_CODE_LEN = 16  # characters of base32: 80 bits (ADR-024 point 3)


class SignedObjectError(ValueError):
    """An object or a signature the host refuses. `rule` is a short word for the vectors and
    the logs; the text says what was wrong. Never carries the object's secrets."""

    def __init__(self, rule: str, text: str = "") -> None:
        super().__init__(f"{rule}: {text}" if text else rule)
        self.rule = rule


# --- base64url and canonical bytes -------------------------------------------------------

_B64U = re.compile(r"[A-Za-z0-9_-]*\Z")


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    """The bytes of a base64url text without padding. Strict: no padding, no other
    character, no length a whole number of bytes cannot have, no trailing bits that are not
    zero (so one text per byte string, as a signature's challenge needs)."""
    if not isinstance(text, str) or not _B64U.match(text) or len(text) % 4 == 1:
        raise SignedObjectError("base64url", "not base64url without padding")
    try:
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as e:
        raise SignedObjectError("base64url", str(e)) from None
    if b64u(data) != text:
        raise SignedObjectError("base64url", "trailing bits are not zero")
    return data


def canonical(obj: Any) -> bytes:
    """The canonical bytes of a JSON value: sorted keys, no spaces, UTF-8 not escaped, no NaN
    (the card v2's rules), and only what a signed object may hold: objects (any mapping), arrays,
    strings, booleans, null and integers of at most 2^53 - 1 in size. A float is refused, not
    rounded."""
    return _dump(_plain(obj))


def _dump(plain: Any) -> bytes:
    """The canonical bytes of values `_plain` made."""
    try:
        return json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (UnicodeEncodeError, ValueError) as e:  # a lone surrogate, a NaN
        raise SignedObjectError("encoding", str(e)) from None


def _plain(v: Any) -> Any:
    """`v` as plain JSON values (dict, list, str, bool, None, int), or a SignedObjectError."""
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        if abs(v) > INT_MAX:
            raise SignedObjectError("number", "an integer above 2^53 - 1")
        return v
    if isinstance(v, float):
        raise SignedObjectError("number", "a float: integers only")
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, Mapping):
        items = list(v.items())  # one read of the mapping: the keys are checked from the same pairs
        if not all(isinstance(k, str) for k, _ in items):
            raise SignedObjectError("encoding", "a key that is not a string")
        return {k: _plain(x) for k, x in items}
    raise SignedObjectError("encoding", f"a {type(v).__name__} has no JSON form")


def digest(raw: bytes) -> str:
    """The digest of an object's canonical bytes: SHA-256, 64 lower-case hex characters."""
    return hashlib.sha256(raw).hexdigest()


def prompt_digest(salt: bytes, call: str, description: str) -> str:
    """The digest of a permission prompt, which a `signed-verdict` names (ADR-022's amendment of
    2026-12-23, point 2): SHA-256, 64 lower-case hex characters, over the salt, the length of the call
    in bytes (4 bytes, big-endian), the call and the description. The length fixes where the call ends,
    so that no text moves over the border between the two unseen; the salt has exactly 16 bytes, so that
    no start of the call hides in it. Refused: another salt, a text without a UTF-8 form, more than
    4096 bytes together (what no page shows whole is not signed)."""
    if not isinstance(salt, bytes) or len(salt) != PROMPT_SALT_BYTES:
        raise SignedObjectError("salt", f"exactly {PROMPT_SALT_BYTES} bytes are needed")
    try:
        first, second = call.encode("utf-8"), description.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate
        raise SignedObjectError("encoding", "the prompt has no UTF-8 form") from None
    if len(first) + len(second) > PROMPT_MAX_BYTES:
        raise SignedObjectError("size", f"more than {PROMPT_MAX_BYTES} bytes")
    return digest(salt + len(first).to_bytes(4, "big") + first + second)


def prompt_ref(salt: bytes) -> str:
    """The name of a permission prompt, by which a `deny` says which one it means (the same amendment,
    "A no names its prompt"): SHA-256, 64 lower-case hex characters, of a fixed text and the salt."""
    if not isinstance(salt, bytes) or len(salt) != PROMPT_SALT_BYTES:
        raise SignedObjectError("salt", f"exactly {PROMPT_SALT_BYTES} bytes are needed")
    return digest(_PROMPT_REF + salt)


def _is_border(size: object, end: int) -> bool:
    return isinstance(size, int) and not isinstance(size, bool) and 0 <= size <= end


def split_prompt(data: bytes, call_size: int) -> tuple[str, str]:
    """(call, description) of a prompt's bytes as they travel, one after the other: the call is the
    first `call_size` bytes (the same amendment, point 4). Refused: a border outside the bytes, and
    one that leaves either part no valid UTF-8, as one inside a character does."""
    if not _is_border(call_size, len(data)):
        raise SignedObjectError("call-size", "the call's size does not fit the bytes")
    try:
        return data[:call_size].decode("utf-8"), data[call_size:].decode("utf-8")
    except UnicodeDecodeError:
        raise SignedObjectError("encoding", "the call or the description is not UTF-8") from None


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise SignedObjectError("duplicate-key", k)
        out[k] = v
    return out


def _refuse_constant(name: str) -> Any:
    raise SignedObjectError("number", f"{name} is no JSON")


def _refuse_float(text: str) -> Any:
    raise SignedObjectError("number", f"{text}: integers only")


def loads(raw: bytes, limit: int = MAX_OBJECT_BYTES) -> Any:
    """The JSON value of bytes, strictly: UTF-8 without a BOM, no duplicate key, no float, no
    NaN or Infinity, no integer above 2^53 - 1. It does not check the bytes are canonical:
    `parse` does."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > limit:
        raise SignedObjectError("size", f"more than {limit} bytes")
    try:
        text = bytes(raw).decode("utf-8")
        value = json.loads(text, object_pairs_hook=_pairs, parse_float=_refuse_float,
                           parse_constant=_refuse_constant)
    except SignedObjectError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise SignedObjectError("json", str(e)) from None
    if text.startswith("﻿"):
        raise SignedObjectError("json", "a byte order mark")
    _plain(value)
    return value


# --- the kinds ---------------------------------------------------------------------------

Check = Callable[[Any], None]


# What no text of an object may hold: controls (C0, DEL, C1), format characters (the bidi
# controls U+202A-202E and U+2066-2069, zero-width ones), the line and paragraph separators
# U+2028/2029 (a JavaScript and a Go encoder differ on them) and unpaired surrogates. They
# could make what a host shows the owner differ from what is signed (ADR-024 point 4.4).
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs"})


def _bad(text: str) -> SignedObjectError:
    return SignedObjectError("schema", text)


def _int(lo: int = 0, hi: int = INT_MAX) -> Check:
    def check(v: Any) -> None:
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise _bad(f"an integer from {lo} to {hi} is needed")
    return check


def _str(maxlen: int, minlen: int = 1) -> Check:
    def check(v: Any) -> None:
        if not isinstance(v, str) or not minlen <= len(v) <= maxlen:
            raise _bad(f"a text of {minlen} to {maxlen} characters is needed")
        if any(unicodedata.category(c) in _REFUSED_CATEGORIES for c in v):
            raise _bad("a control, format, line-separator or unpaired surrogate character")
    return check


def _bytes(n: int | None = None, maxlen: int = 1024, minlen: int = 1) -> Check:
    def check(v: Any) -> None:
        data = unb64u(v)
        if (n is not None and len(data) != n) or not minlen <= len(data) <= maxlen:
            raise _bad("a byte string of the wrong length")
    return check


def _hex64(v: Any) -> None:
    if not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v):
        raise _bad("a SHA-256 digest in 64 lower-case hex characters is needed")


def _enum(*values: str) -> Check:
    def check(v: Any) -> None:
        if v not in values or not isinstance(v, str):
            raise _bad(f"one of {', '.join(values)} is needed")
    return check


def _list(item: Check, lo: int, hi: int, *, unique: bool = True) -> Check:
    def check(v: Any) -> None:
        if not isinstance(v, list) or not lo <= len(v) <= hi:
            raise _bad(f"a list of {lo} to {hi} entries is needed")
        for x in v:
            item(x)
        if unique and len({json.dumps(x, sort_keys=True) for x in v}) != len(v):
            raise _bad("an entry twice")
    return check


def _obj(schema: Mapping[str, Check]) -> Check:
    def check(v: Any) -> None:
        _fit(v, schema)
    return check


def _fit(v: Any, schema: Mapping[str, Check]) -> None:
    if not isinstance(v, dict):
        raise _bad("an object is needed")
    if (extra := set(v) - set(schema)):
        raise _bad(f"a key the kind does not have: {sorted(extra)[0]}")
    if (missing := set(schema) - set(v)):
        raise _bad(f"a key is missing: {sorted(missing)[0]}")
    for k, check in schema.items():
        check(v[k])


_ANCHOR = _str(128)
_NAME = _str(128)
FOLLOW_MAX = 16       # persons and hosts a follow record names at most
FOLLOW_REPO_MAX = 256
_HOME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_REPO_RE = re.compile(r"[a-z0-9._~/*-]{0,%d}" % FOLLOW_REPO_MAX)


def _REPO(v: Any) -> None:  # noqa: N802 — a check like _HOME
    """A follow record's repo pattern: a git remote as `host/path` in lower case, `*` for any run
    of signs, '' for none. No regular expression (follow.repo_match says why)."""
    if not isinstance(v, str) or not _REPO_RE.fullmatch(v):
        raise _bad("a repo pattern is needed: lower case letters, digits and ._~/-, with * for any run")


def _HOME(v: Any) -> None:  # noqa: N802 — a check like _ANCHOR and _NAME
    """A home's name by the directory's channel rule (RT-6.39 step 1)."""
    if not isinstance(v, str) or not _HOME_RE.fullmatch(v):
        raise _bad("a home's name is needed")


# Which approvals need a signature (ADR-025's amendment of 2026-12-23, points 1 and 2; #1379): all,
# all but routine, those for the host only, none. The strictest comes first and is the default.
APPROVAL_LEVELS = ("all", "most", "host", "none")
APPROVAL_HOMES_MAX = 16  # homes with a level of their own in one record
_LEVEL_RE = re.compile(r"[a-z]{1,16}")


# Whose requests a person's agents answer without an ask (ADR-045 points 1 and 2; #1495): nobody's, the
# persons the person approved, the home's members. Without a record, "as today" (foreignrecord.AS_TODAY).
FOREIGN_LEVELS = ("nobody", "approved", "members")
FOREIGN_HOMES_MAX = APPROVAL_HOMES_MAX  # homes with an entry of their own in one record
FOREIGN_PEOPLE_MAX = 32  # approved persons in all homes of one record together
FOREIGN_OBJECT_MAX = 5 * 1024  # its canonical bytes: base64url and a passkey's proof stay under the carrier's 8 KiB
_PERSON_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")  # an anchor as the bus names it (natsbus.OWNER_RE)


def _PERSON(v: Any) -> None:  # noqa: N802 — a check like _HOME
    """An approved person's anchor, in the form the bridge's subject names it (natsbus.owner_of_token)."""
    if not isinstance(v, str) or not _PERSON_RE.fullmatch(v):
        raise _bad("an anchor is needed: lower case letters, digits and ._-, at most 64")


def _COORDINATOR(v: Any) -> None:  # noqa: N802 — a check like _HOME
    """A mandate record's `coordinator` (#1383): the name of the home whose crown gives the
    tasks, or '' to end the mandate — "this home's coordinator" — as a follow that names nobody
    ends the follow. Never a person: the crown resolves whoever holds it then."""
    if v != "":
        _HOME(v)


def _LEVEL(v: Any) -> None:  # noqa: N802 — a check like _HOME
    """A level by its shape only: a later release may add one, and a host that does not know it reads
    `all` (`chat_approval_level`) instead of refusing the whole record."""
    if not isinstance(v, str) or not _LEVEL_RE.fullmatch(v):
        raise _bad("a level is needed: one word of 1 to 16 lower case letters")


# A home's organisation pattern (ADR-026 points 1 and 3; #807): today's crown, or none. Read by value, not by shape:
# a record with a pattern this release does not know is refused whole, and the home stays `coordinator`.
PATTERNS = ("coordinator", "ad-hoc")
PARTNERS = ("allowed", "none")  # whether the home allows the owner's conversation partner (ADR-026 point 6)


# A key as a pin holds it (ADR-024 point 1): the credential's id, its public key as SPKI (what
# `getPublicKey()` gives, so the host parses no CBOR), the algorithm and the device label.
KEY = _obj({"cred": _bytes(maxlen=1024), "pub": _bytes(maxlen=1024), "alg": _enum(*ALGS),
            "label": _str(64)})
_TIMES = {"iat": _int(), "exp": _int(), "nonce": _bytes(n=16)}

SCHEMAS: dict[str, dict[str, Check]] = {
    # point 3: the owner's first key, at the host. Its MAC (HMAC-SHA-256 keyed by the code) and
    # the assertion travel beside it, in the envelope.
    "owner-key": {"anchor": _ANCHOR, "host": _NAME, "key": KEY, "rp": _str(253),
                  "origin": _str(256), **_TIMES},
    # point 5: a pinned key of the owner adds another device's; the new key signs the same
    # bytes as its proof of possession.
    "key-added": {"signer": _ANCHOR, "signer_key": _bytes(maxlen=1024), "key": KEY, **_TIMES},
    "key-removed": {"signer": _ANCHOR, "signer_key": _bytes(maxlen=1024),
                    "target": _bytes(maxlen=1024), **_TIMES},
    # ADR-030 point 3 (RT-6.54): the person's agents in `home`, a home of another person, follow
    # its crown. `persons`: whose crown (anchors); `owner` "any": the home's owner, whoever it is,
    # only with `sandboxed` "yes"; `repo`: a pattern the agent's git remote must match as a whole
    # (`host/path`, `*` for any run of signs), "" none; `hosts`: the host names it counts on, none: all. One that names nobody ends the follow.
    "follow": {"signer": _ANCHOR, "signer_key": _bytes(maxlen=1024), "home": _HOME,
               "persons": _list(_ANCHOR, 0, FOLLOW_MAX), "owner": _enum("named", "any"),
               "sandboxed": _enum("yes", "no"), "repo": _REPO,
               "hosts": _list(_NAME, 0, FOLLOW_MAX), "until": _int(), **_TIMES},
    # ADR-025's amendment of 2026-12-23, point 2 (#1379): which approvals of the person's agents need a
    # signature. `default`: the level of every home `homes` does not name. A newer record replaces the
    # whole one before. Hosts act on it for asks (`waiver.py`), never for a permission prompt.
    "chat-approvals": {"signer": _ANCHOR, "signer_key": _bytes(maxlen=1024), "default": _LEVEL,
                       "homes": _list(_obj({"home": _HOME, "level": _LEVEL}), 0, APPROVAL_HOMES_MAX),
                       "until": _int(), **_TIMES},
    # ADR-045 point 2 (#1495): whose foreign requests the person's agents answer without an ask. `default`:
    # the level of every home `homes` does not name; each home's `people`: the anchors approved there. A newer
    # record replaces the whole one before.
    "foreign-requests": {"signer": _ANCHOR, "signer_key": _bytes(maxlen=1024), "default": _LEVEL,
                         "homes": _list(_obj({"home": _HOME, "level": _LEVEL,
                                              "people": _list(_PERSON, 0, FOREIGN_PEOPLE_MAX)}),
                                        0, FOREIGN_HOMES_MAX),
                         "until": _int(), **_TIMES},
    # ADR-026 point 3 (#807): the organisation pattern the home's owner sets for `home`, and whether it allows the
    # owner's conversation partner; `until` at most 90 days after `iat`. Nothing beyond these keys: a record with
    # any other is refused whole (point 2). A newer record replaces the one before.
    "pattern": {"signer": _ANCHOR, "signer_key": _bytes(maxlen=1024), "home": _HOME, "pattern": _enum(*PATTERNS),
                "partners": _enum(*PARTNERS), "until": _int(), **_TIMES},
    # ADR-025's amendment of 2026-12-30 (#1383): whose crown's tasks the home's agents accept. `home`:
    # the home itself, as the carrier's subject names it (follow._suspend's rule); `coordinator`:
    # the name of the home whose crown gives the tasks, '' ending the mandate ("this home's
    # coordinator"); `until` at most 30 days after `iat`; `note` at most 200 characters, '' at the end.
    "mandate": {"signer": _ANCHOR, "signer_key": _bytes(maxlen=1024), "home": _HOME,
                "coordinator": _COORDINATOR, "until": _int(), "note": _str(MANDATE_NOTE_MAX, 0), **_TIMES},
}
# Exactly these kinds `parse` takes: a test holds the two lists together.
assert set(SCHEMAS) == set(KINDS)

# ADR-022 point 3 (#1047): what a person signs to approve an ask, and the certificate by which a passkey
# lets a session key sign `effect` approvals for a day; and `signed-verdict`, by which a passkey allows one
# tool call a permission prompt asked for (the amendment of 2026-12-23, #1380). Kept apart from ADR-024's
# kinds: the trust inbox and `pinning` never take them.
SESSION_KEY_LIFE = 8 * 3600
_REQUEST_RE = re.compile(r"[a-km-z]{5}")  # Claude Code's ids: five letters a-z without l
_TOOL_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")  # ASCII alone: no look-alike letter in a signed tool


def tool_ok(name: str) -> bool:
    """Whether a tool's name has the form a `signed-verdict` can name."""
    return _TOOL_RE.fullmatch(name) is not None


def _matching(pattern: re.Pattern[str], what: str) -> Check:
    def check(v: Any) -> None:
        if not isinstance(v, str) or not pattern.fullmatch(v):
            raise _bad(f"{what} is needed")
    return check


APPROVAL_SCHEMAS: dict[str, dict[str, Check]] = {
    "signed-approval": {"ask": _str(80), "agent": _NAME, "card": _hex64, "class": _enum("effect", "host"),
                        "action": _str(32), "object": _str(200, 0), "scope": _str(200, 0),
                        "answer": _str(120), "signer": _ANCHOR, "key": _bytes(maxlen=1024), **_TIMES},
    "session-key": {"pub": _bytes(maxlen=1024), "signer": _ANCHOR, "classes": _list(_enum("effect"), 1, 1),
                    "homes": _list(_HOME, 1, 16), **_TIMES},
    # `digest`: `prompt_digest` of what the page showed. One class and one behavior: every permission
    # prompt is a `host` ask, and an `allow` means this one call.
    "signed-verdict": {"home": _HOME, "agent": _NAME, "request": _matching(_REQUEST_RE, "a request id"),
                       "tool": _matching(_TOOL_RE, "a tool's name"), "digest": _hex64, "class": _enum("host"),
                       "behavior": _enum("allow"), "signer": _ANCHOR, "key": _bytes(maxlen=1024), **_TIMES},
}
APPROVAL_KIND_LIFE: dict[str, int] = {"signed-approval": APPROVAL_LIFE, "session-key": SESSION_KEY_LIFE,
                                      "signed-verdict": APPROVAL_LIFE}


def check_approval_object(obj: Any) -> str:
    """The kind of an object of ADR-022 point 3 (`signed-approval`, `session-key`, `signed-verdict`): `v` 1, the kind's
    keys and types, `exp` after `iat` within the kind's life, and for an approval an action on its
    class's list (ADR-021 point 3). Fails closed on anything else."""
    from . import askclass

    if not isinstance(obj, dict):
        raise _bad("an object is needed")
    if obj.get("v") != V or isinstance(obj.get("v"), bool):
        raise SignedObjectError("version", "an unknown v")
    kind = obj.get("kind")
    if not isinstance(kind, str) or kind not in APPROVAL_SCHEMAS:
        raise SignedObjectError("kind", "an unknown kind")
    _fit({k: v for k, v in obj.items() if k not in ("v", "kind")}, APPROVAL_SCHEMAS[kind])
    if obj["exp"] <= obj["iat"] or obj["exp"] - obj["iat"] > APPROVAL_KIND_LIFE[kind]:
        raise SignedObjectError("life", "exp must be after iat and within the kind's longest life")
    if kind == "signed-approval":
        try:
            askclass.check(obj["class"], obj["action"])
        except askclass.ClassError:
            raise SignedObjectError("action", "the action is not on the class's list") from None
    return kind


def parse_approval(raw: bytes) -> tuple[str, dict[str, Any]]:
    """(kind, object) of the bytes of an approval, a certificate or a verdict, canonical and checked as
    `parse` checks the kinds of ADR-024."""
    obj = loads(raw)
    kind = check_approval_object(obj)
    if canonical(obj) != bytes(raw):
        raise SignedObjectError("not-canonical", "the bytes are not the canonical ones")
    return kind, obj


# The longest life of each kind's `exp` after its `iat` (points 3 and 5).
LIFE: dict[str, int] = {
    "owner-key": OWNER_KEY_LIFE, "key-added": KEY_ADDED_LIFE, "key-removed": KEY_ADDED_LIFE,
    "follow": KEY_ADDED_LIFE, "chat-approvals": KEY_ADDED_LIFE, "foreign-requests": KEY_ADDED_LIFE,
    "pattern": KEY_ADDED_LIFE, "mandate": KEY_ADDED_LIFE,
}


def check_object(obj: Any) -> str:
    """The kind of an object that has the shape of one of `KINDS`: `v` 1, a known `kind` and
    exactly its keys with their types. Fails closed on anything else."""
    if not isinstance(obj, dict):
        raise _bad("an object is needed")
    if obj.get("v") != V or isinstance(obj.get("v"), bool):
        raise SignedObjectError("version", "an unknown v")
    kind = obj.get("kind")
    if not isinstance(kind, str) or kind not in SCHEMAS:
        raise SignedObjectError("kind", "an unknown kind")
    _fit({k: v for k, v in obj.items() if k not in ("v", "kind")}, SCHEMAS[kind])
    # What holds whatever the clock says: a life that ends after it begins and within the kind's
    # longest (ADR-024 points 3 and 5).
    if obj["exp"] <= obj["iat"] or obj["exp"] - obj["iat"] > LIFE[kind]:
        raise SignedObjectError("life", "exp must be after iat and within the kind's longest life")
    if kind in _KIND_RULES:
        _KIND_RULES[kind](obj)
    return kind


def _check_term(obj: Mapping[str, Any]) -> None:
    if not obj["iat"] < obj["until"] <= obj["iat"] + TERM_MAX:
        raise SignedObjectError("term", "until must be after iat and at most 90 days after it")


def _check_follow(obj: Mapping[str, Any]) -> None:
    """What a follow record holds whatever the clock says: a term of at most 90 days, "the home's
    owner, whoever it is" only for sandboxed agents and with no person named beside it. The
    rules are the same for the host and the browser."""
    _check_term(obj)
    if obj["owner"] == "any" and (obj["sandboxed"] != "yes" or obj["persons"]):
        raise _bad("the home's owner, whoever it is, is followed by sandboxed agents only, and names no person")


def _check_chat_approvals(obj: Mapping[str, Any]) -> None:
    """What a `chat-approvals` record holds whatever the clock says: a term of at most 90 days and no
    home twice, with whatever level."""
    _check_term(obj)
    homes = [e["home"] for e in obj["homes"]]
    if len(set(homes)) != len(homes):
        raise _bad("a home twice")


def _check_foreign_requests(obj: Mapping[str, Any]) -> None:
    """What a `foreign-requests` record holds whatever the clock says: a term of at most 90 days, no home
    twice, at most FOREIGN_PEOPLE_MAX approved persons in all its homes together and at most FOREIGN_OBJECT_MAX
    canonical bytes."""
    _check_chat_approvals(obj)
    if sum(len(e["people"]) for e in obj["homes"]) > FOREIGN_PEOPLE_MAX:
        raise _bad(f"more than {FOREIGN_PEOPLE_MAX} approved persons")
    if len(_dump(dict(obj))) > FOREIGN_OBJECT_MAX:
        raise _bad(f"a record over {FOREIGN_OBJECT_MAX} bytes")


def _check_mandate(obj: Mapping[str, Any]) -> None:
    """What a `mandate` record holds whatever the clock says (#1383): a term of at most 30 days,
    never the home's own coordinator (that is the end: `coordinator` empty), and an end with
    no note."""
    if not obj["iat"] < obj["until"] <= obj["iat"] + MANDATE_TERM:
        raise SignedObjectError("term", "until must be after iat and at most 30 days after it")
    if obj["coordinator"] == obj["home"]:
        raise _bad("a mandate of the home's own coordinator is the end: leave coordinator empty")
    if not obj["coordinator"] and obj["note"]:
        raise _bad("an end carries no note")


# What a kind holds beyond its keys, their types and its life.
_KIND_RULES: dict[str, Check] = {"follow": _check_follow, "chat-approvals": _check_chat_approvals,
                                 "foreign-requests": _check_foreign_requests, "pattern": _check_term,
                                 "mandate": _check_mandate}


def chat_approval_level(record: Mapping[str, Any], home: str) -> str:
    """The level a parsed `chat-approvals` record gives `home`: the home's own entry, else `default`;
    `all`, the strictest, for a value that is none of APPROVAL_LEVELS (never the default instead). It
    judges neither the time, nor who signed, nor whether a newer record exists: the caller must."""
    level = next((e["level"] for e in record["homes"] if e["home"] == home), record["default"])
    return level if level in APPROVAL_LEVELS else "all"


def foreign_request_level(record: Mapping[str, Any], home: str) -> tuple[str, tuple[str, ...]]:
    """(level, people) a parsed `foreign-requests` record gives `home`: the home's own entry, else `default`
    with nobody approved. The level as written: one that is none of FOREIGN_LEVELS is the caller's to read
    (foreignrequests reads it as "as today"). It judges neither the time, nor who signed, nor whether a newer
    record exists: the caller must."""
    entry = next((e for e in record["homes"] if e["home"] == home), None)
    if entry is None:
        return record["default"], ()
    return entry["level"], tuple(entry["people"])


def encode(obj: Mapping[str, Any]) -> bytes:
    """The canonical bytes of an object of a known kind, checked as `parse` checks. The mapping
    is read once (`_plain` takes each value a single time): what is checked is what is written,
    even for a mapping whose values change between two reads (the console's `encode` does the
    same, #1008)."""
    snapshot = _plain(obj)
    check_object(snapshot)
    return _dump(snapshot)


def parse(raw: bytes) -> tuple[str, dict[str, Any]]:
    """(kind, object) of the bytes a signature covers, or a SignedObjectError. The bytes must
    be the object's canonical bytes: a reader that accepted another spelling of the same value
    would let a signature cover bytes it did not check."""
    obj = loads(raw)
    kind = check_object(obj)
    if canonical(obj) != bytes(raw):
        raise SignedObjectError("not-canonical", "the bytes are not the canonical ones")
    return kind, obj


def check_signed_times(obj: Mapping[str, Any], now: int, *, skew: int = SKEW_SEC) -> None:
    """The times of an object that may reach a host late (a `key-added` and above all a
    `key-removed`; ADR-024 points 5 and 8): `iat` no later than now plus the skew, by the host's
    own clock. It does not refuse an `exp` in the past: a key removal that reaches a host that
    was offline for more than its life must still apply. What a late object may still do (a
    waiting key's life) is the host's rule for its kind. The bounds of `exp` after `iat` are `check_object`'s."""
    if obj["iat"] > now + skew:
        raise SignedObjectError("iat-future", "signed in the future")


def check_window(obj: Mapping[str, Any], now: int, *, skew: int = SKEW_SEC) -> None:
    """The live window of an object a host takes only while it is fresh (an `owner-key`, whose
    code lives 10 minutes; ADR-022 point 5 step 3, by the host's own clock): `check_signed_times`,
    `exp` after now, and no later than now plus the kind's life plus the skew (so a future `iat`
    stretches nothing)."""
    check_signed_times(obj, now, skew=skew)
    if obj["exp"] <= now:
        raise SignedObjectError("expired", "expired")
    if obj["exp"] > now + LIFE[obj["kind"]] + skew:
        raise SignedObjectError("life", "valid longer than this kind may be")


# --- the code and the owner-key's MAC ----------------------------------------------------

_BASE32 = re.compile(r"[A-Z2-7]+\Z")


def normalise_code(code: str, length: int) -> str:
    """A code as the person typed it: spaces and hyphens dropped, upper case. A SignedObjectError
    for another length or character."""
    text = re.sub(r"[\s-]", "", code).upper()
    if len(text) != length or not _BASE32.match(text):
        raise SignedObjectError("code", f"{length} characters of A-Z and 2-7 are needed")
    return text


def owner_key_mac(code: str, message: bytes) -> bytes:
    """HMAC-SHA-256 over the canonical bytes of an `owner-key`, keyed by the one-time code
    (ADR-024 point 3.2): it proves the code was known without carrying it."""
    return hmac.new(normalise_code(code, OWNER_CODE_LEN).encode("ascii"), message,
                    hashlib.sha256).digest()


def verify_owner_key_mac(code: str, message: bytes, mac: bytes) -> None:
    if not hmac.compare_digest(owner_key_mac(code, message), mac):
        raise SignedObjectError("mac", "the MAC does not match the code")


# --- a passkey's assertion ---------------------------------------------------------------

_FLAG_UP = 0x01
_FLAG_UV = 0x04


def _public_key(spki: bytes, alg: str) -> Any:
    try:
        key = serialization.load_der_public_key(spki)
    except (ValueError, TypeError, binascii.Error):
        raise SignedObjectError("key", "the public key is not SPKI") from None
    ok = {"ES256": lambda k: isinstance(k, ec.EllipticCurvePublicKey)
                    and isinstance(k.curve, ec.SECP256R1),
          "EdDSA": lambda k: isinstance(k, ed25519.Ed25519PublicKey),
          "RS256": lambda k: isinstance(k, rsa.RSAPublicKey) and k.key_size >= 2048}
    if alg not in ok or not ok[alg](key):
        raise SignedObjectError("key", f"the key is not one for {alg}")
    return key


def verify_assertion(*, public: bytes, alg: str, authenticator_data: bytes,
                     client_data_json: bytes, signature: bytes, challenge_bytes: bytes,
                     rp_id: str, origin: str) -> None:
    """A WebAuthn assertion over `challenge_bytes` (the canonical bytes of an object), against
    the key a host pinned (ADR-022 point 5, step 5). `alg` is the pin's, never the assertion's.

    - `clientDataJSON.type` is `webauthn.get` and `crossOrigin` is false or missing;
    - the origin is the pinned one and the challenge equals base64url(SHA-256(bytes));
    - the authenticator data starts with SHA-256 of the pinned relying party id, with the
      flags for presence and for user verification (always: ADR-022 point 5, ADR-024);
    - the signature verifies over authenticator data || SHA-256(clientDataJSON): ES256 as the
      DER form WebAuthn gives (a raw r||s is refused), EdDSA, RS256 (PKCS#1 v1.5).

    The signature counter is not relied on: synced passkeys report none."""
    key = _public_key(public, alg)
    try:
        client = json.loads(client_data_json.decode("utf-8"), object_pairs_hook=_pairs)
    except (UnicodeDecodeError, ValueError, SignedObjectError):
        raise SignedObjectError("client-data", "clientDataJSON does not decode") from None
    if not isinstance(client, dict):
        raise SignedObjectError("client-data", "clientDataJSON is no object")
    if client.get("type") != "webauthn.get":
        raise SignedObjectError("client-type", "the type is not webauthn.get")
    if client.get("crossOrigin") not in (None, False):
        raise SignedObjectError("cross-origin", "signed in a cross-origin frame")
    if client.get("origin") != origin:
        raise SignedObjectError("origin", "not the pinned origin")
    if client.get("challenge") != b64u(hashlib.sha256(challenge_bytes).digest()):
        raise SignedObjectError("challenge", "another wording was signed")
    if len(authenticator_data) < 37:
        raise SignedObjectError("auth-data", "the authenticator data is too short")
    if not hmac.compare_digest(authenticator_data[:32],
                               hashlib.sha256(rp_id.encode("utf-8")).digest()):
        raise SignedObjectError("rp-id", "signed for another relying party")
    flags = authenticator_data[32]
    if not flags & _FLAG_UP:
        raise SignedObjectError("presence", "no presence of the person")
    if not flags & _FLAG_UV:
        raise SignedObjectError("user-verification", "no user verification")
    signed = authenticator_data + hashlib.sha256(client_data_json).digest()
    try:
        if alg == "ES256":
            key.verify(signature, signed, ec.ECDSA(hashes.SHA256()))
        elif alg == "EdDSA":
            key.verify(signature, signed)
        else:
            key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError):
        raise SignedObjectError("signature", "the passkey's signature does not verify") from None
