"""How tests/vectors/own-settings.json is made (#1595, RT-6.52 step 10a): what a person's own trust subjects may hold
and which of it is their setting. No test and no reader: test_own_settings_vectors.py asks the host's own modules for
the answers, `ownSettings.test.ts` in console/web/src/trust the page's reader.

`CB_WRITE_OWN_SETTINGS_VECTORS=1 uv run --directory mcp pytest -q tests/test_own_settings_vectors.py` writes it. Every
run gives the same bytes: the passkeys here are made from fixed texts and sign without randomness (`FixedDev`), so
they are public and good for nothing but these vectors. The answers are written by hand, not taken from a reader."""
from __future__ import annotations

import json
from typing import Any

from prompt_vectors import FixedDev
from test_pinning import DAY, NOW, ORIGIN, RP

from choirbus import pinning, signedobj
from choirbus.signedobj import b64u

Obj = dict[str, Any]

ME, HOME, OTHER = "ann.k", "projekt-x", "projekt-y"
AT = NOW + 1000  # the reader's clock
LAPTOP, PHONE, OLD, STRANGER = (FixedDev.make(f"own-settings-{n}") for n in ("laptop", "phone", "old", "stranger"))
APPROVALS, REQUESTS, FOLLOW, PATTERN, MANDATE = "chat-approvals", "foreign-requests", "follow", "pattern", "mandate"
NONE, UNKNOWN = {"state": "none"}, {"state": "unknown"}

ABOUT = (
    "What a person's own trust subjects <trust>.<home>.<anchor> may hold and which of it is their setting, for the "
    "console's page (console/web/src/trust/ownSettings.ts) and a host (mcp/src/choirbus). `records` in the stream's "
    "order, `times` for the same bytes several times; `at` in an answer is a record's place with each counted. `levels` "
    "is what holds per home. A host sees one home's subject and more than a browser: the highest number it saw signed "
    "(its login store), which keys count for approvals there, a fixed pin, its key list's end, at most eight records of "
    "one setting. It counts a `pattern` only from the home's owner, by its own login record. These cases leave all of "
    "that out: a host whose every listed key counts, that looked for a setting long before, in a home the person owns.")


def times(at: int) -> Obj:
    return {"iat": NOW + at, "exp": NOW + at + 3600, "nonce": b64u(bytes(16))}


def approvals(level: str = "host", at: int = 0, by: FixedDev = LAPTOP, **kw: Any) -> Obj:
    return {"v": 1, "kind": APPROVALS, "signer": ME, "signer_key": by.cred, "default": "all",
            "homes": [{"home": HOME, "level": level}], "until": NOW + 30 * DAY, **times(at)} | kw


def requests(level: str = "approved", at: int = 0, by: FixedDev = LAPTOP, **kw: Any) -> Obj:
    people = [] if level == "nobody" else ["bob.k"]
    return {"v": 1, "kind": REQUESTS, "signer": ME, "signer_key": by.cred, "default": "members",
            "homes": [{"home": HOME, "level": level, "people": people}], "until": NOW + 30 * DAY, **times(at)} | kw


def follow(at: int = 0, by: FixedDev = LAPTOP, **kw: Any) -> Obj:
    return {"v": 1, "kind": FOLLOW, "signer": ME, "signer_key": by.cred, "home": HOME, "persons": ["bob.k"],
            "owner": "named", "sandboxed": "no", "repo": "", "hosts": [], "until": NOW + 30 * DAY, **times(at)} | kw


def pattern(at: int = 0, by: FixedDev = LAPTOP, **kw: Any) -> Obj:
    return {"v": 1, "kind": PATTERN, "signer": ME, "signer_key": by.cred, "home": HOME, "pattern": "ad-hoc",
            "partners": "none", "until": NOW + 30 * DAY, **times(at)} | kw


def mandate(at: int = 0, by: FixedDev = LAPTOP, **kw: Any) -> Obj:
    return {"v": 1, "kind": MANDATE, "signer": ME, "signer_key": by.cred, "home": HOME, "coordinator": "web",
            "note": "", "until": NOW + 30 * DAY, **times(at)} | kw


def envelope(body: bytes, proofs: Obj, **kw: Any) -> bytes:
    """An envelope around any bytes, whatever they are."""
    return signedobj.canonical({"v": 1, "kind": "envelope", "object": b64u(body), "proofs": proofs} | kw)


def signed(obj: Obj, by: FixedDev = LAPTOP, **kw: Any) -> bytes:
    body = signedobj.canonical(obj)
    return envelope(body, {"assertion": by.assertion(body, **kw)})


def bare(obj: Obj) -> bytes:
    return envelope(signedobj.canonical(obj | {"signer_key": ""}), {})


def assertion_with(obj: Obj, auth: bytes | None = None, client: Obj | bytes | None = None) -> bytes:
    """`obj` signed by the laptop over other authenticator data or clientDataJSON."""
    from hashlib import sha256

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    body = signedobj.canonical(obj)
    a = LAPTOP.assertion(body)
    auth = signedobj.unb64u(a["authenticator_data"]) if auth is None else auth
    data = json.loads(signedobj.unb64u(a["client_data_json"]))
    said = client if isinstance(client, bytes) else json.dumps(data | (client or {}), separators=(",", ":")).encode()
    sig = LAPTOP.priv.sign(auth + sha256(said).digest(), ec.ECDSA(hashes.SHA256(), deterministic_signing=True))
    return envelope(body, {"assertion": {"authenticator_data": b64u(auth), "client_data_json": b64u(said),
                                         "signature": b64u(sig)}})


def case(why: str, *records: bytes | tuple[str, bytes] | tuple[str, bytes, int], now: int = AT, keys: Obj | None = None,
         **want: Any) -> Obj:
    """`records` on HOME's subject unless one names another; every answer not given is the one for nothing found."""
    rows = [("", r) if isinstance(r, bytes) else r for r in records]
    given = [{"home": r[0] or HOME, "raw": b64u(r[1]), **({"times": r[2]} if len(r) > 2 else {})} for r in rows]
    homes = list(dict.fromkeys(r["home"] for r in given))
    empty: Obj = {APPROVALS: NONE, REQUESTS: NONE, "refused": [], "unsigned": [],
                  "full": [], "levels": {h: ["all", "as-today", []] for h in homes}}
    per_home = {kind: {h: NONE for h in homes} | want.pop(kind, {}) for kind in (FOLLOW, PATTERN, MANDATE)}
    levels = empty["levels"] | want.pop("levels", {})
    return {"why": why, "now": now, **({"keys": keys} if keys else {}), "records": given,
            "want": empty | want | per_home | {"levels": levels}}


def in_force(at: int = 0) -> Obj:
    return {"state": "in-force", "at": at}


def ended(at: int = 0) -> Obj:
    return {"state": "ended", "at": at}


def doubt(why: str, at: int) -> Obj:
    return {"state": "doubt", "why": why, "iat": NOW + at}


def refused(reason: str, at: int = 0) -> Obj:
    return {"at": at, "reason": reason}


def form_cases() -> list[Obj]:
    """One for every rule of the form, on a follow: a host drops it, and nothing else of it counts."""
    good = follow()
    body = signedobj.canonical(good)
    proof = {"assertion": LAPTOP.assertion(body)}
    env = json.loads(envelope(body, proof))

    def of(obj: Obj) -> bytes:
        return signed(obj)
    broken: list[tuple[str, str, bytes]] = [
        ("over 8 KiB", "size", b" " * 8193),
        ("no JSON", "json", b"{"),
        ("a key twice", "duplicate-key", b'{"v":1,"v":1}'),
        ("a float", "number", b'{"v":1.0}'),
        ("a key too many in the envelope", "envelope", envelope(body, proof, note="x")),
        ("an envelope of another v", "envelope", envelope(body, proof, v=2)),
        ("an envelope of v true", "envelope", envelope(body, proof, v=True)),
        ("an envelope without proofs", "envelope", signedobj.canonical({k: v for k, v in env.items() if k != "proofs"})),
        ("an envelope of another kind", "envelope", envelope(body, proof, kind="follow")),
        ("a list for an envelope", "envelope", b"[]"),
        ("the object with padding", "base64url", envelope(body, proof, object=b64u(body) + "=")),
        ("an object of another v", "version", of(good | {"v": 2})),
        ("an unknown kind", "kind", of(good | {"kind": "invitation"})),
        ("a key too many in the object", "schema", of(good | {"approves": "yes"})),
        ("a key too few in the object", "schema", of({k: v for k, v in good.items() if k != "repo"})),
        ("the owner, whoever it is, without a sandbox", "schema", of(good | {"owner": "any", "persons": []})),
        ("an exp past the kind's life", "life", of(good | {"exp": NOW + 8 * DAY})),
        ("an until past 90 days", "term", of(good | {"until": NOW + 91 * DAY})),
        ("an object in another spelling", "not-canonical", envelope(b" " + body, {"assertion": LAPTOP.assertion(b" " + body)})),
        ("no proof", "proof", envelope(body, {})),
        ("a proof too many", "proof", envelope(body, proof | {"mac": "AA"})),
        ("an assertion without its signature", "proof", envelope(
            body, {"assertion": {k: v for k, v in proof["assertion"].items() if k != "signature"}})),
        ("a signature that is no base64url", "base64url", envelope(
            body, {"assertion": proof["assertion"] | {"signature": "+"}})),
        ("a signed one that names no key", "schema", of(good | {"signer_key": ""})),
    ]
    removal = {"v": 1, "kind": "key-removed", "signer": ME, "signer_key": LAPTOP.cred, "target": PHONE.cred, **times(0)}
    return [case(f"a follow refused: {why}", raw, refused=[refused(rule)]) for why, rule, raw in broken] + [
        case("a key's object, which no host takes from here", signed(removal), refused=[refused("kind")]),
        case("a home's pattern (ADR-026 point 3) beside approvals and a follow that count", signed(pattern()),
             signed(approvals(at=-100)), signed(follow()), **{
                 APPROVALS: in_force(1), FOLLOW: {HOME: in_force(2)}, PATTERN: {HOME: in_force()}},
             levels={HOME: ["host", "as-today", []]})]


def signature_cases() -> list[Obj]:
    """One for every rule of the signature, on a `chat-approvals`: the older record stays in force."""
    old, new = signed(approvals("host")), approvals("none", 10)
    body = signedobj.canonical(new)
    auth = signedobj.unb64u(LAPTOP.assertion(body)["authenticator_data"])
    broken: list[tuple[str, str, bytes]] = [
        ("signed for another person", "signer", signed(new | {"signer": "bob.k"})),
        ("the anchor as a subject spells it", "signer", signed(new | {"signer": "ann~k"})),
        ("by a key that is not on the list", "signer-key", signed(approvals("none", 10, STRANGER), STRANGER)),
        ("by a key that was removed", "signer-key", signed(approvals("none", 10, OLD), OLD)),
        ("by another key than it names", "signature", signed(new, STRANGER)),
        ("a signature that is no DER", "signature", envelope(
            body, {"assertion": LAPTOP.assertion(body) | {"signature": b64u(bytes(64))}})),
        ("a signature over other bytes", "challenge", envelope(body, {"assertion": LAPTOP.assertion(b"other")})),
        ("clientDataJSON that is no JSON", "client-data", assertion_with(new, client=b"{")),
        ("the type of a registration", "client-type", assertion_with(new, client={"type": "webauthn.create"})),
        ("signed in a cross-origin frame", "cross-origin", assertion_with(new, client={"crossOrigin": True})),
        ("signed on another origin", "origin", signed(new, origin="https://evil.example.org")),
        ("authenticator data cut short", "auth-data", assertion_with(new, auth=auth[:36])),
        ("signed for another relying party", "rp-id", assertion_with(new, auth=bytes(32) + auth[32:])),
        ("without the person's presence", "presence", signed(new, flags=0x04)),
        ("without user verification", "user-verification", signed(new, flags=0x01)),
    ]
    want: Obj = {APPROVALS: in_force(), "levels": {HOME: ["host", "as-today", []]}}
    bad_key = {"credential_id": LAPTOP.cred, "alg": "RS256", "public_key": LAPTOP.key["pub"], "label": "laptop", "added": NOW}
    no_keys: Obj = {"rp_id": RP, "origin": ORIGIN, "keys": [], "removed": []}
    return [case(f"approvals refused, the older one stays: {why}", old, raw, refused=[refused(rule, 1)], **want)
            for why, rule, raw in broken] + [
        case("the list names another algorithm for the key", old, keys=no_keys | {"keys": [bad_key]}, refused=[refused("key")]),
        case("no key on the list", old, keys=no_keys, refused=[refused("not-pinned")]),
    ]


def approvals_cases() -> list[Obj]:
    host, most, none = (signed(approvals(v, at)) for v, at in (("host", 0), ("most", 5), ("none", 5)))
    later = signed(approvals("most", 1061))
    unread = signed(approvals("none", 9, classes=["routine"]))
    return [
        case("nothing came"),
        case("the newest by its number holds, wherever and in whatever order it came", (OTHER, most), host,
             **{APPROVALS: in_force(0)}, levels={HOME: ["most", "as-today", []], OTHER: ["all", "as-today", []]}),
        case("one record sent to every home is one", host, (OTHER, host), **{APPROVALS: in_force(1)},
             levels={HOME: ["host", "as-today", []]}),
        case("two of one second: neither", most, none, host, **{APPROVALS: doubt("same-second", 5)}),
        case("past its end", signed(approvals(until=AT)), **{APPROVALS: ended()}),
        case("a second before its end", signed(approvals(until=AT + 1)), **{APPROVALS: in_force()},
             levels={HOME: ["host", "as-today", []]}),
        case("an ended one brings no older one back", host, signed(approvals("none", 9, until=NOW + 100)),
             **{APPROVALS: ended(1)}),
        case("one of the future, over a minute ahead: no older one counts", host, later, **{APPROVALS: doubt("future", 1061)}),
        case("a minute ahead is within the clocks' difference", host, later, now=AT + 1, **{APPROVALS: in_force(1)},
             levels={HOME: ["most", "as-today", []]}),
        case("one in a later release's form, signed: no older one counts", host, unread, refused=[refused("schema", 1)],
             **{APPROVALS: doubt("unreadable", 9)}),
        case("one in a later release's form by a stranger's key counts for nothing", host,
             signed(approvals("none", 9, classes=["routine"]), STRANGER), refused=[refused("schema", 1)],
             **{APPROVALS: in_force()}, levels={HOME: ["host", "as-today", []]}),
        case("a newer one after the one that cannot be read", unread, signed(approvals("most", 10)),
             refused=[refused("schema")], **{APPROVALS: in_force(1)}, levels={HOME: ["most", "as-today", []]}),
        case("an unknown level is the strictest", signed(approvals("later", default="none")), **{APPROVALS: in_force()}),
        case("by the other key on the list, past its exp", signed(approvals(by=PHONE), PHONE), now=NOW + 10 * DAY,
             **{APPROVALS: in_force()}, levels={HOME: ["host", "as-today", []]}),
    ]


def requests_cases() -> list[Obj]:
    some, nobody = signed(requests()), signed(requests("nobody", 5))
    today = {HOME: ["all", "as-today", []]}
    held = {HOME: ["all", "nobody", []]}
    approved = {HOME: ["all", "approved", ["bob.k"]]}
    also = signed(requests("nobody", 5, default="nobody"))
    return [
        case("the newest holds", nobody, some, signed(requests("members", 9)), **{REQUESTS: in_force(2)},
             levels={HOME: ["all", "members", ["bob.k"]]}),
        case("the default for a home it does not name", (OTHER, some), **{REQUESTS: in_force()},
             levels={OTHER: ["all", "members", []]}),
        case("past its end: today's rule", signed(requests(until=AT)), **{REQUESTS: ended()}, levels=today),
        case("Nobody still counts past its end", signed(requests("nobody", until=AT)), **{REQUESTS: ended()}, levels=held),
        case("two of one second: neither", some, signed(requests("members")), **{REQUESTS: doubt("same-second", 0)}, levels=today),
        case("two of one second that both say Nobody here", nobody, also, (OTHER, also),
             **{REQUESTS: doubt("same-second", 5)}, levels={**held, OTHER: ["all", "as-today", []]}),
        case("one of the future does not hide a Nobody before it", nobody, signed(requests("members", 1061)),
             **{REQUESTS: doubt("future", 1061)}, levels=held),
        case("one of the future hides any other level", some, signed(requests("members", 1061)),
             **{REQUESTS: doubt("future", 1061)}, levels=today),
        case("one in a later release's form hides Nobody too", nobody, signed(requests("members", 9, note="x")),
             refused=[refused("schema", 1)], **{REQUESTS: doubt("unreadable", 9)}, levels=today),
        case("an unknown level reads as the approved people", signed(requests("later")), **{REQUESTS: in_force()}, levels=approved),
        case("a level kept beside the approvals setting", some, signed(approvals()), **{REQUESTS: in_force(), APPROVALS: in_force(1)},
             levels={HOME: ["host", "approved", ["bob.k"]]}),
    ]


def follow_cases() -> list[Obj]:
    one, end = signed(follow()), signed(follow(5, persons=[]))
    same = signed(follow(5, persons=["carol"]))
    gone = signed(follow(9, OLD), OLD)

    def got(found: Obj) -> Obj:
        return {FOLLOW: {HOME: found}}
    return [
        case("each home has its own", one, (OTHER, signed(follow(3, home=OTHER))), **{FOLLOW: {HOME: in_force(), OTHER: in_force(1)}}),
        case("the newest of a home holds, in whatever order it came", same, one, **got(in_force())),
        case("one that names nobody ends it", one, end, **got(ended(1))),
        case("one that follows the owner, whoever it is, ends nothing", one,
             signed(follow(5, persons=[], owner="any", sandboxed="yes")), **got(in_force(1))),
        case("past its end", signed(follow(until=AT)), **got(ended())),
        case("two of one second: the one that ends it, come last", same, end, **got(ended(1))),
        case("two of one second: the one that ends it, come first", end, same, **got(ended())),
        case("two of one second: else the first stays", same, signed(follow(5, persons=["dave"])), **got(in_force())),
        case("one of the future counts for nothing, the older one stays", one, signed(follow(1061)),
             refused=[refused("iat-future", 1)], **got(in_force())),
        case("on another home's subject it counts for nothing", one, signed(follow(5, home=OTHER)),
             refused=[refused("home", 1)], **got(in_force())),
        case("a newer one by a key off the list sets the follow aside", one, gone, refused=[refused("signer-key", 1)],
             **got(doubt("suspended", 9))),
        case("alone it does so too", gone, refused=[refused("signer-key")], **got(doubt("suspended", 9))),
        case("an older one by a key off the list does nothing", signed(follow(10)), gone,
             refused=[refused("signer-key", 1)], **got(in_force())),
        case("a newer one that verifies ends that", one, gone, signed(follow(9)), refused=[refused("signer-key", 1)],
             **got(in_force(2))),
        case("a forged one does not set it aside", one, signed(follow(9), STRANGER), refused=[refused("signature", 1)],
             **got(in_force())),
        case("a later release's form is dropped", one, signed(follow(9, note="x")), refused=[refused("schema", 1)],
             **got(in_force())),
    ]


def pattern_cases() -> list[Obj]:
    one, back = signed(pattern()), signed(pattern(5, pattern="coordinator"))
    same, open_ = signed(pattern(5)), signed(pattern(5, partners="allowed"))
    twin = signed(pattern(5, until=NOW + 29 * DAY))
    gone = signed(pattern(9, OLD), OLD)
    first = min((0, 1), key=lambda i: signedobj.digest(signedobj.unb64u(json.loads((same, twin)[i])["object"])))

    def got(found: Obj) -> Obj:
        return {PATTERN: {HOME: found}}
    return [
        case("a pattern: each home has its own", one, (OTHER, signed(pattern(3, home=OTHER))),
             **{PATTERN: {HOME: in_force(), OTHER: in_force(1)}}),
        case("a pattern: the newest of a home holds, in whatever order it came", back, one, **got(in_force())),
        case("a pattern: `coordinator` is a setting too, not an end", one, back, **got(in_force(1))),
        case("a pattern: past its end", signed(pattern(until=AT)), **got(ended())),
        case("a pattern: an ended one brings no older one back", one, signed(pattern(5, until=AT)), **got(ended(1))),
        case("a pattern: two of one second, `coordinator` before `ad-hoc`, come last", same, back, **got(in_force(1))),
        case("a pattern: two of one second, `coordinator` before `ad-hoc`, come first", back, same, **got(in_force())),
        case("a pattern: two of one second, partners `none` before `allowed`", open_, same, **got(in_force(1))),
        case("a pattern: two of one second, else the lower digest", same, twin, **got(in_force(first))),
        case("a pattern: the lower digest, whatever came first", twin, same, **got(in_force(1 - first))),
        case("a pattern of the future counts for nothing, the older one stays", one, signed(pattern(1061)),
             refused=[refused("iat-future", 1)], **got(in_force())),
        case("a pattern on another home's subject counts for nothing", one, signed(pattern(5, home=OTHER)),
             refused=[refused("home", 1)], **got(in_force())),
        case("a pattern of another person", one, signed(pattern(5, signer="bob.k")), refused=[refused("signer", 1)],
             **got(in_force())),
        case("a newer pattern by a key off the list sets the home's aside", one, gone,
             refused=[refused("signer-key", 1)], **got(doubt("suspended", 9))),
        case("a pattern by a key off the list does so alone too", gone, refused=[refused("signer-key")],
             **got(doubt("suspended", 9))),
        case("an older pattern by a key off the list does nothing", signed(pattern(10)), gone,
             refused=[refused("signer-key", 1)], **got(in_force())),
        case("a newer pattern that verifies ends that", one, gone, signed(pattern(9)), refused=[refused("signer-key", 1)],
             **got(in_force(2))),
        case("a forged pattern does not set it aside", one, signed(pattern(9), STRANGER), refused=[refused("signature", 1)],
             **got(in_force())),
        case("a pattern this release does not know is dropped", one, signed(pattern(9, pattern="solo")),
             refused=[refused("schema", 1)], **got(in_force())),
        case("a pattern never comes without a signature", bare(pattern()), refused=[refused("schema")]),
    ]


def mandate_cases() -> list[Obj]:
    one, end = signed(mandate()), signed(mandate(5, coordinator=""))
    same, twin = signed(mandate(5)), signed(mandate(5, coordinator="ops"))
    gone = signed(mandate(9, OLD), OLD)
    off = {"refused": [refused("signer-key", 1)]}

    def got(found: Obj) -> Obj:
        return {MANDATE: {HOME: found}}
    return [
        case("a mandate: each home has its own", one, (OTHER, signed(mandate(3, home=OTHER))),
             **{MANDATE: {HOME: in_force(), OTHER: in_force(1)}}),
        case("a mandate: the newest of a home holds, in whatever order it came", same, one, **got(in_force())),
        case("a mandate: one that names no coordinator ends it", one, end, **got(ended(1))),
        case("a mandate: an end is remembered, an older one does not come back", end, one, **got(ended())),
        case("a mandate: past its end", signed(mandate(until=AT)), **got(ended())),
        case("a mandate: a second before its end", signed(mandate(until=AT + 1)), **got(in_force())),
        case("a mandate: one past its end brings no older one back", one, signed(mandate(5, until=AT)), **got(ended(1))),
        case("a mandate: two of one second, the one that ends it, come last", same, end, **got(ended(1))),
        case("a mandate: two of one second, the one that ends it, come first", end, same, **got(ended())),
        case("a mandate: two of one second, else the first stays", same, twin, **got(in_force())),
        case("a mandate of the future counts for nothing, the older one stays", one, signed(mandate(1061)),
             refused=[refused("iat-future", 1)], **got(in_force())),
        case("a mandate on another home's subject counts for nothing", one, signed(mandate(5, home=OTHER)),
             refused=[refused("home", 1)], **got(in_force())),
        case("a mandate of another person", one, signed(mandate(5, signer="bob.k")), refused=[refused("signer", 1)],
             **got(in_force())),
        case("a newer mandate by a key off the list: none holds", one, gone, **off, **got(doubt("suspended", 9))),
        case("a mandate by a key off the list, alone", gone, refused=[refused("signer-key")], **got(doubt("suspended", 9))),
        case("an older mandate by a key off the list does nothing", signed(mandate(10)), gone, **off, **got(in_force())),
        case("a newer mandate that verifies ends that", one, gone, signed(mandate(10)), **off, **got(in_force(2))),
        case("a mandate of the same second as one by a key off the list, come after it", gone, signed(mandate(9)),
             refused=[refused("signer-key")], **got(doubt("suspended", 9))),
        case("a mandate of the same second as one by a key off the list, come before it", signed(mandate(9)), gone, **off,
             **got(in_force())),
        case("an end of the same second as one by a key off the list, come after it", gone, signed(mandate(9, coordinator="")),
             refused=[refused("signer-key")], **got(ended(1))),
        case("a forged mandate does not set it aside", one, signed(mandate(9), STRANGER), refused=[refused("signature", 1)],
             **got(in_force())),
        case("a mandate over 30 days is dropped", one, signed(mandate(9, until=NOW + 9 + 31 * DAY)),
             refused=[refused("term", 1)], **got(in_force())),
        case("a mandate never comes without a signature", bare(mandate()), refused=[refused("schema")]),
    ]


def unsigned_cases() -> list[Obj]:
    return [
        case("records without a signature are no setting", bare(follow(9)), bare(requests("nobody", 9)), signed(follow()),
             unsigned=[{"at": 0, "kind": FOLLOW}, {"at": 1, "kind": REQUESTS}], **{FOLLOW: {HOME: in_force(2)}}),
        case("no such record of the approvals setting", bare(approvals()), refused=[refused("schema")]),
        case("one of another person", bare(follow(signer="bob.k")), refused=[refused("signer")]),
        case("one of the future", bare(requests(at=1061)), refused=[refused("iat-future")]),
        case("one on another home's subject", bare(follow(home=OTHER)), refused=[refused("home")]),
        case("an empty key with a proof is no such record", signed(requests(signer_key="")), refused=[refused("schema")]),
    ]


def full_cases() -> list[Obj]:
    host = signed(approvals())
    return [
        case("a full subject: what is missing is unknown", (HOME, host, 32), (OTHER, host), full=[HOME],
             **{APPROVALS: in_force(32), REQUESTS: UNKNOWN, FOLLOW: {HOME: UNKNOWN}, PATTERN: {HOME: UNKNOWN}, MANDATE: {HOME: UNKNOWN}}, levels={HOME: ["host", "as-today", []]}),
        case("one short of it: there is none", (HOME, host, 31), **{APPROVALS: in_force(30)},
             levels={HOME: ["host", "as-today", []]}),
        case("full of what counts for nothing", (HOME, b"{", 32), full=[HOME], refused=[refused("json", i) for i in range(32)],
             **{APPROVALS: UNKNOWN, REQUESTS: UNKNOWN, FOLLOW: {HOME: UNKNOWN}, PATTERN: {HOME: UNKNOWN}, MANDATE: {HOME: UNKNOWN}}),
    ]


def build() -> Obj:
    keys = [{"credential_id": d.cred, "alg": "ES256", "public_key": d.key["pub"], "label": d.name, "added": NOW}
            for d in (LAPTOP, PHONE, OLD)]
    assert pinning.parse_envelope(signed(follow())).kind == FOLLOW
    return {
        "about": ABOUT, "me": ME, "subject_keeps": 32,
        # OLD stands in both lists: a key named as removed counts for nothing
        "keys": {"rp_id": RP, "origin": ORIGIN, "keys": keys, "removed": [{"credential_id": OLD.cred, "at": NOW - DAY}]},
        "cases": [*form_cases(), *signature_cases(), *approvals_cases(), *requests_cases(), *follow_cases(),
                  *pattern_cases(), *mandate_cases(), *unsigned_cases(), *full_cases()],
    }
