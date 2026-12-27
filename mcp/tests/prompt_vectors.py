"""How tests/vectors/permission-prompt.json is made, but for its part `route` (prompt_route_vectors.py) (#1380, ADR-022's amendment of 2026-12-23): what the host, the
bridge, the console and its page say to each other about one permission prompt. No test and no reader: what reads the
file is test_permission_prompt_vectors.py, `contract_test.go` in services/bridge/internal/permission and
`promptVectors.test.ts` in console/web/src/trust.

`CB_WRITE_PROMPT_VECTORS=1 uv run --directory mcp pytest -q tests/test_permission_prompt_vectors.py` writes it. Every
run gives the same bytes: the one passkey here is made from a fixed text and signs without randomness (RFC 6979), so
it is public and good for nothing but these vectors. The bodies are written by hand from plain dicts and hashlib,
not by the code they will test."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from test_pinning import NOW, ORIGIN, RP, Dev

from choirbus import approvals, signedobj
from choirbus.signedobj import b64u

Obj = dict[str, Any]

HOME, AGENT, ID = "projekt-x", "agent-a", "abcde"
OWNER, TOKEN = "ann.k", "ann~k"  # the anchor as records and pins spell it, and as a subject's token
SALT, SALT_2 = bytes(range(16)), bytes(range(16, 32))  # as in signed-approval.json's prompt_digests
CALL, SAYS = '{"command":"rm -rf build"}', "Remove the build folder"
FILE_CALL = '{"file_path":"src/a.py","content":"‹1234 chars›"}'
REF_PREFIX = "choirbus.permission.prompt_ref.v1:"
PART_BYTES, TEXT_BYTES, MESSAGE_BYTES, VERDICT_BYTES, LIFE = 2048, 4096, 4096, 8192, 1800
GONE = object()  # a key taken out


def dump(obj: Any, *, ascii_only: bool = False) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=ascii_only)


def changed(obj: Obj, change: Obj) -> Obj:
    return {k: v for k, v in (obj | change).items() if v is not GONE}


def digest(salt: bytes, call: str, description: str) -> str:
    a, b = call.encode(), description.encode()
    return hashlib.sha256(salt + len(a).to_bytes(4, "big") + a + b).hexdigest()


def prompt_ref(salt: bytes) -> str:
    return hashlib.sha256(REF_PREFIX.encode() + salt).hexdigest()


def raw_cases(body: str, end: str = "}") -> list[Obj]:
    """The faults of a body as bytes, before any key is looked at: the same for every message."""
    assert body.endswith(end)
    return [
        {"why": "a byte that is no UTF-8", "rule": "utf8", "body_hex": (body[:-2].encode() + b"\xff" + body[-2:].encode()).hex()},
        {"why": "a byte order mark before the object", "rule": "json", "body_hex": (b"\xef\xbb\xbf" + body.encode()).hex()},
        {"why": "cut short", "rule": "json", "body": body[:-1]},
        {"why": "data after the object", "rule": "json", "body": body + "{}"},
        {"why": "an array around the object", "rule": "object", "body": f"[{body}]"},
    ]


# --- C1: the host's request to the bridge ------------------------------------------------------

OLD = {"op": "prompt", "channel": HOME, "id": ID, "to": OWNER, "name": "ann",
       "text": "🔒 **Permission for `Bash`?** · id `abcde`"}
NEW = OLD | {"tool": "Bash", "salt": b64u(SALT), "allow": "signed", "call": CALL, "description": SAYS}
NOTE = {"op": "note", "channel": HOME, "id": ID, "text": "✅ allowed by ann", "close": True}
NO_TEXT = {"call": GONE, "description": GONE}
TWICE = '"call":{"a":"x","a":"y"}'


def _taken(obj: Obj, dropped: str | None) -> Obj:
    """What the bridge goes on with: `terminal` where something was dropped, and what the console may get."""
    if "allow" not in obj:
        return {"allow": None, "tool": None, "call": None, "description": None}
    whole = dropped in (None, "tool") and "call" in obj
    return {"allow": "terminal" if dropped else obj["allow"], "tool": None if dropped == "tool" else obj["tool"],
            "call": obj["call"] if whole else None, "description": obj["description"] if whole else None}


def _prompt(why: str, change: Obj | None = None, *, dropped: str | None = None, ascii_only: bool = False) -> Obj:
    obj = changed(NEW, change or {})
    case = {"why": why, "rule": "ok", "body": dump(obj, ascii_only=ascii_only), "taken": _taken(obj, dropped)}
    if dropped:
        case["dropped"] = dropped
    if case["taken"]["call"] is not None:
        case["digest"] = digest(SALT, obj["call"], obj["description"])
    return case


def _bad(why: str, rule: str, change: Obj, *, base: Obj = NEW) -> Obj:
    return {"why": why, "rule": rule, "body": dump(changed(base, change))}


def _good_prompts() -> list[Obj]:
    p = _prompt
    exact = {"call": '{"body":"' + "ü" * 1500 + '"}', "description": "é" * 542 + "x"}
    assert len((exact["call"] + exact["description"]).encode()) == TEXT_BYTES
    return [
        p("a request without the new keys, as every host before 0.132.0 sends it",
          {"tool": GONE, "salt": GONE, "allow": GONE} | NO_TEXT),
        p("signed, with the call and its description"),
        p("signed, the description empty", {"description": ""}),
        p("plain, with the call and its description", {"allow": "plain"}),
        p("plain, without the text", {"allow": "plain"} | NO_TEXT),
        p("terminal, file content as its size in the call", {"allow": "terminal", "tool": "Write", "call": FILE_CALL}),
        p("terminal, without the text: a credential is involved, or it is too long", {"allow": "terminal"} | NO_TEXT),
        p("terminal, a call without arguments", {"allow": "terminal", "call": "{}"}),
        p("plain, a call without arguments", {"allow": "plain", "call": "{}"}),
        p("exactly 4096 bytes of text, most characters of two bytes", exact),
        p("text outside ASCII as it is", {"call": '{"body":"Grüße 👩‍💻🚀"}', "description": "Schreibt Grüße 🎉"}),
        p("the same text as JSON escapes: the same digest", {"call": '{"body":"Grüße 👩‍💻🚀"}', "description": "Schreibt Grüße 🎉"},
          ascii_only=True),
        p("a direction character, a byte order mark, a NUL and a line break in the text",
          {"call": '\ufeff{"command":"echo \u202etxt"}', "description": "a\x00b\nc"}, ascii_only=True),
        p("a tool's name of 128 characters", {"tool": "mcp__issues:v1.0-x__" + "a" * 108}),
    ]


def _dropped_prompts() -> list[Obj]:
    """Taken, but as `terminal`: the DM goes out, the console gets no text (or no tool), the bridge logs a line."""
    p = _prompt
    return [
        p("a call without a description", {"description": GONE}, dropped="pair"),
        p("a description without a call", {"call": GONE}, dropped="pair"),
        p("plain, a call without a description", {"allow": "plain", "description": GONE}, dropped="pair"),
        p("signed without call and description", NO_TEXT, dropped="offer"),
        p("signed, a call without arguments", {"call": "{}"}, dropped="empty-call"),
        p("an empty text as the call", {"allow": "terminal", "call": ""}, dropped="empty-call"),
        p("4097 bytes of text", {"call": '{"a":"' + "x" * 4088 + '"}', "description": "y"}, dropped="text-size"),
        p("4096 characters of text, 8184 bytes", {"call": '{"a":"' + "ü" * 4088 + '"}', "description": ""}, dropped="text-size"),
        p("a number as the call", {"call": 7}, dropped="type"),
        p("null as the description", {"description": None}, dropped="type"),
        p("null as the call, a wrong type and no missing key (a *string in Go reads both alike)", {"call": None}, dropped="type"),
        p("null as call and description", {"call": None, "description": None}, dropped="type"),
        p("terminal, null as call and description", {"allow": "terminal", "call": None, "description": None}, dropped="type"),
        p("an object as the call", {"call": {"command": "rm -rf build"}}, dropped="type"),
        p("an unpaired surrogate in the call", {"call": '{"command":"ls \ud800"}'}, dropped="encoding", ascii_only=True),
        p("an unpaired surrogate in the description", {"description": "\udc00x"}, dropped="encoding", ascii_only=True),
        p("a tool's name of 129 characters", {"tool": "a" * 129}, dropped="tool"),
        p("an empty tool's name", {"tool": ""}, dropped="tool"),
        p("a look-alike letter in the tool's name", {"tool": "B\u0430sh"}, dropped="tool"),
        p("a space in the tool's name", {"tool": "Bash "}, dropped="tool"),
        p("a number as the tool", {"tool": 7}, dropped="tool"),
        p("null as the tool, a wrong type and no missing key", {"tool": None}, dropped="tool"),
    ]


def _refused_prompts() -> list[Obj]:
    b = _bad
    body = dump(NEW)
    return [
        *raw_cases(body),
        b("an unknown key", "keys", {"reason": "x"}),
        b("a known key in another case", "keys", {"allow": GONE, "Allow": "signed"}),
        b("a note's key", "keys", {"outcome": "allowed"}),
        b("no text", "keys", {"text": GONE}),
        b("tool alone of the three new keys", "keys", {"salt": GONE, "allow": GONE} | NO_TEXT),
        b("no salt", "keys", {"salt": GONE}),
        b("no allow", "keys", {"allow": GONE}),
        b("no tool", "keys", {"tool": GONE}),
        b("call and description without the three", "keys", {"tool": GONE, "salt": GONE, "allow": GONE}),
        {"why": "allow twice", "rule": "duplicate-key", "body": body[:-1] + ',"allow":"plain"}'},
        {"why": "the call twice, the same", "rule": "duplicate-key", "body": body[:-1] + f',"call":{json.dumps(CALL)}}}'},
        {"why": "allow twice, once written with an escape", "rule": "duplicate-key", "body": body[:-1] + ',"\\u0061llow":"signed"}'},
        {"why": "a key twice in an object as the call", "rule": "duplicate-key", "body": dump(NEW | {"call": 0}).replace('"call":0', TWICE)},
        {"why": "a key twice in an object in a list as the call", "rule": "duplicate-key",
         "body": dump(NEW | {"call": 0}).replace('"call":0', '"call":[{"b":{"a":"x","a":"x"}}]')},
        b("an unknown op", "op", {"op": "ask"}),
        b("a home that is no channel name", "channel", {"channel": "Projekt-X"}),
        b("an id with a letter Claude Code does not use", "id", {"id": "abcdl"}),
        b("an anchor the login service does not make", "to", {"to": "hu:owner"}),
        b("an anchor in capitals", "to", {"to": "Ann.K"}),
        b("an empty name", "name", {"name": ""}),
        b("an empty DM text", "text", {"text": " "}),
        b("a salt of 15 bytes", "salt", {"salt": b64u(SALT[:15])}),
        b("a salt of 17 bytes", "salt", {"salt": b64u(SALT + b"\x10")}),
        b("an empty salt", "salt", {"salt": ""}),
        b("a salt with padding", "salt", {"salt": b64u(SALT) + "=="}),
        b("a salt whose trailing bits are not zero", "salt", {"salt": b64u(SALT)[:-1] + "x"}),
        b("an unknown allow", "allow", {"allow": "always"}),
        b("allow in another case", "allow", {"allow": "Signed"}),
        b("null as allow", "allow", {"allow": None}),
    ]


def _notes() -> list[Obj]:
    def n(why: str, change: Obj, rule: str = "ok") -> Obj:
        obj = changed(NOTE, change)
        case = {"why": why, "rule": rule, "body": dump(obj)}
        return case | {"close": obj.get("close", False), "outcome": obj.get("outcome")} if rule == "ok" else case

    return [
        n("allowed", {"outcome": "allowed"}),
        n("denied", {"outcome": "denied"}),
        n("lapsed", {"outcome": "lapsed"}),
        n("answered at the terminal", {"outcome": "terminal"}),
        n("a signature refused, the prompt stays open", {"outcome": "refused", "close": False}),
        n("the same without close, which counts as false", {"outcome": "refused", "close": GONE}),
        n("a closing note without an outcome", {}),
        n("a line under an open prompt, without an outcome", {"close": False}),
        n("an unknown outcome", {"outcome": "unknown"}, "outcome"),
        n("null as the outcome", {"outcome": None}, "outcome"),
        n("refused, but the prompt closes", {"outcome": "refused"}, "outcome-close"),
        n("allowed, but the prompt stays open", {"outcome": "allowed", "close": False}, "outcome-close"),
        n("a text as close", {"close": "true"}, "close"),
        n("a prompt's key", {"tool": "Bash"}, "keys"),
        n("no text", {"text": GONE}, "keys"),
        n("null as close, a wrong type and no missing key (Go reads it into a bool as false)", {"close": None}, "close"),
        n("a number as close", {"close": 1}, "close"),
        n("an empty text", {"text": ""}, "text"),
        n("a text of spaces", {"text": " \n"}, "text"),
        n("null as the text", {"text": None}, "text"),
        n("a number as the text", {"text": 7}, "text"),
        n("an id with a letter Claude Code does not use", {"id": "abcdl"}, "id"),
        n("null as the id", {"id": None}, "id"),
        n("an unknown op", {"op": "ask"}, "op"),
        n("op in another case", {"op": "Note"}, "op"),
        n("null as op", {"op": None}, "op"),
        n("a home that is no channel name", {"channel": "Projekt-X"}, "channel"),
        {"why": "close twice: true, then false", "rule": "duplicate-key", "body": dump(NOTE)[:-1] + ',"close":false}'},
        {"why": "a key twice in an object as the text", "rule": "duplicate-key",
         "body": dump(NOTE | {"text": 0}).replace('"text":0', '"text":{"a":"x","a":"y"}')},
    ]


# --- C2: the bridge's messages to the console --------------------------------------------------

def subject(part: int | str = 1, *, agent: str = AGENT, rid: str = ID) -> str:
    return f"prompt.{TOKEN}.{agent}~{rid}~{part}"


def texts(call: str | bytes | None = CALL, description: str = SAYS, **more: Any) -> list[Obj]:
    """The one or two `text` bodies of a prompt; `call` None: its text was not handed over."""
    a = b"" if call is None else call if isinstance(call, bytes) else call.encode()
    data = a if call is None else a + description.encode()
    parts = 1 if len(data) <= PART_BYTES else 2
    return [changed({
        "v": 1, "kind": "text", "parts": parts, "salt": b64u(SALT), "tool": "Bash", "allow": "signed", "asked": NOW,
        "size": len(data), "call_size": len(a), "data": b64u(data[n * PART_BYTES:(n + 1) * PART_BYTES]),
        "iat": NOW, "exp": NOW + LIFE}, more) for n in range(parts)]


def closed(outcome: str | None = "allowed", at: int = NOW + 60) -> Obj:
    return changed({"v": 1, "kind": "closed", "outcome": outcome or GONE, "closed": at, "iat": at, "exp": at + LIFE}, {})


LONG = '{"body":"' + "x" * 2038 + '🚀 done"}'  # byte 2048 lies inside the rocket
LONG_SAYS = "Schreibt Grüße 🎉"


def sized(n: int) -> str:
    """A call of exactly n bytes."""
    return '{"body":"' + "x" * (n - 11) + '"}'


def _message(why: str, body: Obj, rule: str = "ok", part: int = 1) -> Obj:
    return {"why": why, "rule": rule, "subject": subject(part), "body": dump(body)}


def _good_messages() -> list[Obj]:
    m = _message
    first, second = texts(LONG, LONG_SAYS)
    late = 9_999_990_000
    big = texts("x" * 4096, "", tool="t" * 128, asked=late, iat=late, exp=late + LIFE, last="refused", allow="terminal")
    assert len(dump(big[0]).encode()) < MESSAGE_BYTES
    return [
        m("a prompt in one message", texts()[0]),
        m("the first of two messages, 2048 bytes, cut inside a character", first),
        m("the second of two, the rest", second, part=2),
        m("the largest message there is", big[0]) | {"subject": subject(agent="a" * 128)},
        m("after a refused signature", texts(last="refused")[0]),
        m("plain", texts(allow="plain")[0]),
        m("terminal, the call with a size in it", texts(FILE_CALL, allow="terminal", tool="Write")[0]),
        m("terminal, the text not handed over: no bytes", texts(None, allow="terminal")[0]),
        m("plain, the text not handed over", texts(None, allow="plain")[0]),
        m("terminal, no tool: its name is outside the form", texts(allow="terminal", tool=GONE)[0]),
        *(m(f"closed: {o}", closed(o)) for o in ("allowed", "denied", "lapsed", "terminal")),
        m("closed, without an outcome", closed(None)),
        m("closed, the second message", closed(), part=2),
        m("exactly 2048 bytes, one message", texts(sized(2048), "")[0]),
        m("2049 bytes, the first message", texts(sized(2049), "")[0]),
        m("2049 bytes, the second message: one byte", texts(sized(2049), "")[1], part=2),
        m("4096 bytes, the second message: 2048 of them", texts(sized(4000), "y" * 96)[1], part=2),
    ]


def _bad_subjects() -> list[Obj]:
    body = dump(texts()[0])
    agent = f"{AGENT}~{ID}"
    return [{"why": why, "rule": "subject", "subject": s, "body": body} for why, s in (
        ("today's record's subject, which has no id and no part", f"prompt.{TOKEN}.{AGENT}"),
        ("no part", f"prompt.{TOKEN}.{agent}"),
        ("part 0", subject(0)),
        ("part 3", subject(3)),
        ("part 01", subject("01")),
        ("an id with a letter Claude Code does not use", subject(rid="abcdl")),
        ("no agent", subject(agent="")),
        ("an agent's name with ~", subject(agent="agent~a")),
        ("a token more", f"prompt.{TOKEN}.{agent}~1.x"),
        ("an owner token with a capital", f"prompt.Ann~k.{agent}~1"),
        ("no owner token", f"prompt..{agent}~1"),
        ("the owner token of nobody", f"prompt.-.{agent}~1"),
        ("another prefix", f"presence.{TOKEN}.{agent}~1"),
    )]


def _bad_heads() -> list[Obj]:
    """Refused for the body's bytes, its keys, its version or its kind."""
    m, t = _message, texts
    body = dump(t()[0])
    return [
        *({"subject": subject()} | c for c in raw_cases(body)),
        {"why": "4097 bytes", "rule": "body-size", "subject": subject(), "body": body[:-1] + " " * (4097 - len(body)) + "}"},
        {"why": "allow twice", "rule": "duplicate-key", "subject": subject(), "body": body[:-1] + ',"allow":"signed"}'},
        {"why": "a key twice in an object as the tool", "rule": "duplicate-key", "subject": subject(),
         "body": dump(t(tool=0)[0]).replace('"tool":0', '"tool":{"a":"x","a":"y"}')},
        m("an unknown key", t(home=HOME)[0], "keys"),
        m("no salt", t(salt=GONE)[0], "keys"),
        m("no allow", t(allow=GONE)[0], "keys"),
        m("closed, with a salt", closed() | {"salt": b64u(SALT)}, "keys"),
        m("closed, no time of closing", changed(closed(), {"closed": GONE}), "keys"),
        m("v 2", t(v=2)[0], "version"),
        m("v true", t(v=True)[0], "version"),
        m("v as text", t(v="1")[0], "version"),
        m("v 1.0", t(v=1.0)[0], "number"),
        m("an unknown kind", t(kind="record")[0], "kind"),
    ]


def _bad_bodies() -> list[Obj]:
    m, t = _message, texts
    first, second = t(LONG, LONG_SAYS)
    size = first["size"]
    return [
        m("a salt of 15 bytes", t(salt=b64u(SALT[:15]))[0], "salt"),
        m("a salt with padding", t(salt=b64u(SALT) + "==")[0], "salt"),
        m("a tool's name outside the form", t(tool="B\u0430sh")[0], "tool"),
        m("null as the tool", t(tool=None, allow="terminal")[0], "tool"),
        m("an unknown allow", t(allow="always")[0], "allow"),
        m("size 49.0", t(size=49.0)[0], "number"),
        m("size as text", t(size="49")[0], "number"),
        m("a negative time", t(asked=-1)[0], "number"),
        m("a time above 2^53 - 1", t(asked=2**53)[0], "number"),
        m("a size of 4097", t("x" * 4097, "")[0], "text-size"),
        m("the call longer than the text", t(call_size=50)[0], "call-size"),
        m("a text without a call", t(call_size=0)[0], "empty-call"),
        m("three parts", t(parts=3)[0], "parts"),
        m("two parts for a text of 49 bytes", t(parts=2)[0], "parts"),
        m("two parts for a text of exactly 2048 bytes", t(sized(2048), "", parts=2)[0], "parts"),
        m("one part for a text of 2049 bytes", t(sized(2049), "", parts=1)[0], "parts"),
        m(f"one part for a text of {size} bytes", first | {"parts": 1}, "parts"),
        m("the second message of a prompt in one", t()[0], "part", 2),
        m("data with padding", t(data=t()[0]["data"] + "==")[0], "data"),
        m("data whose trailing bits are not zero", t(data=t()[0]["data"][:-1] + "x")[0], "data"),
        m("a byte less than size says", t(size=50)[0], "data-size"),
        m("a byte more than size says", t(size=48)[0], "data-size"),
        m("the first of two with a byte less than 2048", first | {"data": b64u(LONG.encode()[:2047])}, "data-size"),
        m("the second of two under the first one's subject", second, "data-size"),
        m("signed, the text not handed over", t(None)[0], "offer"),
        m("signed, no tool", t(tool=GONE)[0], "offer"),
        m("plain, no tool", t(tool=GONE, allow="plain")[0], "offer"),
        m("another last than refused", t(last="allowed")[0], "last"),
        m("null as last", t(last=None)[0], "last"),
        m("it ends before it begins", t(exp=NOW - 1)[0], "times"),
        m("it lasts longer than 30 minutes", t(exp=NOW + LIFE + 1)[0], "times"),
        m("closed as refused, which leaves a prompt open", closed("refused"), "outcome"),
        m("closed with an unknown outcome", closed("unknown"), "outcome"),
        m("closed with null as the outcome", closed() | {"outcome": None}, "outcome"),
    ]


# --- C2: the messages put together -------------------------------------------------------------

def stored(body: Obj, part: int = 1, at: int = NOW) -> Obj:
    return {"subject": subject(part), "stored": at, "body": dump(body)}


def _pair(call: str = LONG, description: str = LONG_SAYS, second: Obj | None = None, **more: Any) -> list[Obj]:
    a, b = texts(call, description, **more)
    return [stored(a), stored(changed(b, second or {}), 2)]


def _join(why: str, messages: list[Obj], state: str, **more: Any) -> Obj:
    out = {"why": why, "messages": messages, "state": state, "signable": False, "call": None, "description": None,
           "last": None, "outcome": None} | more
    if out["call"] is not None:
        out["digest"] = digest(SALT, out["call"], out["description"])
    return out


SHORT = {"call": CALL, "description": SAYS}
WHOLE = {"call": LONG, "description": LONG_SAYS}


def _joined_whole() -> list[Obj]:
    j = _join
    edge = '{"body":"' + "x" * 2037 + '"}'  # 2048 bytes: the call fills the first message
    small, long = [stored(texts()[0])], _pair()
    refused = texts(LONG, LONG_SAYS, last="refused", iat=NOW + 30, exp=NOW + 30 + LIFE)
    return [
        j("one message", small, "whole", signable=True, **SHORT),
        j("two messages, cut inside a character", long, "whole", signable=True, **WHOLE),
        j("the second one came first", long[::-1], "whole", signable=True, **WHOLE),
        j("the call fills the first message, the description the second", _pair(edge, SAYS), "whole", signable=True,
          call=edge, description=SAYS),
        j("the call ends in the second message, no description", _pair(LONG, ""), "whole", signable=True, call=LONG,
          description=""),
        j("plain: shown whole, no button", [stored(texts(allow="plain")[0])], "whole", **SHORT),
        j("terminal: shown whole, no button", [stored(texts(FILE_CALL, allow="terminal")[0])], "whole", call=FILE_CALL,
          description=SAYS),
        j("signed, but the call has no arguments: no button", [stored(texts("{}")[0])], "whole", call="{}", description=SAYS),
        j("written again after a refused signature, the newer one of a subject counts",
          [*long, stored(refused[0], at=NOW + 30), stored(refused[1], 2, NOW + 30)], "whole", signable=True, last="refused", **WHOLE),
        j("the same, the second message not yet written again", [*long, stored(refused[0], at=NOW + 30)], "whole",
          signable=True, last="refused", **WHOLE),
        j("the text not handed over", [stored(texts(None, allow="terminal")[0])], "withheld"),
        j("exactly 2048 bytes in one message", [stored(texts(sized(2000), "y" * 48)[0])], "whole", signable=True, call=sized(2000),
          description="y" * 48),
        j("2049 bytes: the second message holds one", _pair(sized(2000), "y" * 49), "whole", signable=True, call=sized(2000),
          description="y" * 49),
        j("exactly 4096 bytes in two full messages", _pair(sized(4000), "y" * 96), "whole", signable=True, call=sized(4000),
          description="y" * 96),
    ]


def _joined_cut() -> list[Obj]:
    j, p = _join, _pair
    first, second = p()
    old = {"iat": NOW - LIFE, "exp": NOW}
    bad = texts(b'{"a":"\xff"}', "")[0]
    split = texts("caf\u00e9", SAYS, call_size=4)[0]
    return [
        j("the second message is missing", [first], "cut"),
        j("the first message is missing", [second], "cut"),
        j("the halves differ in the salt", p(second={"salt": b64u(SALT_2)}), "cut"),
        j("the halves differ in the call's size", p(second={"call_size": 2000}), "cut"),
        j("the halves differ in the size", [first, stored(texts(LONG, LONG_SAYS + "!")[1], 2)], "cut"),
        j("the halves differ in the tool", p(second={"tool": "Write"}), "cut"),
        j("the halves differ in allow", p(second={"allow": "terminal"}), "cut"),
        j("the halves differ in the time asked", p(second={"asked": NOW - 1}), "cut"),
        j("the second message ran out", p(second=old), "cut"),
        j("the second message was stored more than 30 minutes ago", [first, second | {"stored": NOW + 60 - LIFE - 1}], "cut"),
        j("the second message is refused by its own rule", p(second={"last": "allowed"}), "cut"),
        j("a prompt in one message and another one's second message", [stored(texts()[0]), second], "cut"),
        j("bytes that are no UTF-8 in the call", [stored(bad)], "cut"),
        j("the call ends inside a character", [stored(split)], "cut"),
    ]


def _joined_closed() -> list[Obj]:
    j = _join
    first, second = _pair()
    end = [stored(closed(), n, NOW + 60) for n in (1, 2)]
    return [
        j("both messages overwritten at the end", [first, second, *end], "closed", outcome="allowed"),
        j("only the first one overwritten so far", [first, second, end[0]], "closed", outcome="allowed"),
        j("only the second one overwritten so far", [first, second, end[1]], "closed", outcome="allowed"),
        j("closed without an outcome", [stored(closed(None), at=NOW + 60)], "closed"),
        j("two ends that differ: the newer one", [stored(closed("denied"), 1, NOW + 59), end[1]], "closed", outcome="allowed"),
        j("no message", [], "none"),
        j("the only message ran out", [stored(texts(iat=NOW - LIFE, exp=NOW)[0])], "none"),
        j("the only message is refused by its own rule", [stored(texts(allow="always")[0])], "none"),
    ]


# --- C3: the console's verdict to the host -----------------------------------------------------

DENY = {"v": 1, "kind": "verdict", "agent": AGENT, "request": ID, "behavior": "deny", "prompt_ref": prompt_ref(SALT)}
ALLOW = {"v": 1, "kind": "verdict", "agent": AGENT, "request": ID, "behavior": "allow", "proof": "eyJ2IjoxfQ"}


def _largest(size: int) -> str:
    body = dump(ALLOW | {"proof": ""})
    return dump(ALLOW | {"proof": "A" * ((size - len(body)) // 4 * 4)}).ljust(size)


def _bad_verdicts() -> list[Obj]:
    def b(why: str, rule: str, change: Obj, base: Obj = ALLOW) -> Obj:
        return _bad(why, rule, change, base=base)

    body = dump(ALLOW)
    return [
        *raw_cases(body),
        {"why": "8193 bytes", "rule": "body-size", "body": _largest(VERDICT_BYTES + 1)},
        {"why": "behavior twice: deny, then allow", "rule": "duplicate-key", "body": dump(DENY)[:-1] + ',"behavior":"allow"}'},
        {"why": "the proof twice, the same", "rule": "duplicate-key", "body": body[:-1] + ',"proof":"eyJ2IjoxfQ"}'},
        {"why": "a key twice in an object as the proof", "rule": "duplicate-key",
         "body": dump(ALLOW | {"proof": 0}).replace('"proof":0', '"proof":{"a":"x","a":"y"}')},
        b("an unknown key", "keys", {"home": HOME}),
        b("the salt itself, which never lies on the bus", "keys", {"salt": b64u(SALT)}, DENY),
        b("a known key in another case", "keys", {"proof": GONE, "Proof": "eyJ2IjoxfQ"}),
        b("no request", "keys", {"request": GONE}),
        b("v 2", "version", {"v": 2}),
        b("v true", "version", {"v": True}),
        b("v 1.0", "number", {"v": 1.0}),
        b("an answer to an ask", "kind", {"kind": "answer"}),
        b("an agent's name with a dot", "agent", {"agent": "agent.a"}),
        b("an id with a letter Claude Code does not use", "request", {"request": "abcdl"}),
        b("a permission for the whole session", "behavior", {"behavior": "allow_always"}),
        b("allow in another case", "behavior", {"behavior": "Allow"}),
        b("an allow without a proof", "proof", {"proof": GONE}),
        b("an allow with null as the proof", "proof", {"proof": None}),
        b("an allow with an empty proof", "proof", {"proof": ""}),
        b("a proof with padding", "proof", {"proof": "eyJ2IjoxfQ=="}),
        b("a proof whose trailing bits are not zero", "proof", {"proof": "eyJ2IjoxfR"}),
        b("a deny with a proof", "proof", {"proof": "eyJ2IjoxfQ"}, DENY),
        b("an allow with a prompt_ref", "prompt-ref", {"prompt_ref": prompt_ref(SALT)}),
        b("a prompt_ref of 63 characters", "prompt-ref", {"prompt_ref": prompt_ref(SALT)[:-1]}, DENY),
        b("a prompt_ref in capitals", "prompt-ref", {"prompt_ref": prompt_ref(SALT).upper()}, DENY),
        b("a prompt_ref in base64url", "prompt-ref", {"prompt_ref": b64u(bytes.fromhex(prompt_ref(SALT)))}, DENY),
        b("null as the prompt_ref", "prompt-ref", {"prompt_ref": None}, DENY),
    ]


def _verdicts() -> list[Obj]:
    def ok(why: str, obj: Obj, body: str | None = None) -> Obj:
        return {"why": why, "rule": "ok", "body": body or dump(obj), "behavior": obj["behavior"]}

    return [
        ok("an allow with its proof (here only a proof's form; the chains hold signed ones)", ALLOW),
        ok("a deny that names its prompt", DENY),
        ok("a deny that names no prompt", changed(DENY, {"prompt_ref": GONE})),
        ok("exactly 8192 bytes", ALLOW, _largest(VERDICT_BYTES)),
        ok("keys in another order and spaces between them", DENY, json.dumps(DENY, sort_keys=True, indent=1)),
        *_bad_verdicts()]


def _denies() -> Obj:
    """What the host does with a no on `sender`'s subject while its prompt is open, offered as `allow` says."""
    def case(why: str, effect: str, body: str, *, sender: str = OWNER, allow: str = "signed") -> Obj:
        return {"why": why, "effect": effect, "body": body, "sender": sender, "allow": allow}

    other = dump(DENY | {"prompt_ref": prompt_ref(SALT_2)})
    allow = dump(ALLOW | {"prompt_ref": prompt_ref(SALT)})
    no, bare = dump(DENY), dump(changed(DENY, {"prompt_ref": GONE}))
    return {"salt": b64u(SALT), "agent": AGENT, "id": ID, "owner": OWNER, "cases": [
        case("it names the open prompt", "denied", no),
        case("it names another prompt with the same request id: an old deny", "ignored", other),
        case("it names no prompt: in doubt a no counts", "denied", bare),
        case("a malformed name of a prompt", "dropped", dump(DENY | {"prompt_ref": "00"})),
        case("an allow that carries one, for the open prompt", "dropped", allow),
        case("from another person", "ignored", no, sender="bob"),
        case("from another person, naming no prompt", "ignored", bare, sender="bob"),
        case("from the owner's anchor in another spelling than the pin's", "ignored", no, sender="Ann.K"),
        case("for another agent whose prompt has the same id", "ignored", dump(DENY | {"agent": "agent-b"})),
        case("the same, naming no prompt", "ignored", dump(changed(DENY, {"agent": "agent-b", "prompt_ref": GONE}))),
        case("for another request id", "ignored", dump(changed(DENY, {"request": "abcdf", "prompt_ref": GONE}))),
        case("on an open prompt that is answered at the terminal", "denied", no, allow="terminal"),
        case("on an open prompt of a host that pins no key", "denied", no, allow="plain"),
    ]}


# --- one prompt from the host to the host ------------------------------------------------------

class FixedDev(Dev):
    """A passkey whose key and signatures are the same in every run."""

    @classmethod
    def make(cls, name: str) -> FixedDev:
        secret = int.from_bytes(hashlib.sha256(f"choirbus test vectors: {name}".encode()).digest(), "big")
        return cls(name, ec.derive_private_key(secret % 2**255, ec.SECP256R1()))

    def assertion(self, raw: bytes, *, flags: int = 0x05, origin: str = ORIGIN) -> dict[str, str]:
        client = dump({"type": "webauthn.get", "origin": origin, "challenge": b64u(hashlib.sha256(raw).digest())}).encode()
        auth = hashlib.sha256(RP.encode()).digest() + bytes([flags]) + bytes(4)
        sig = self.priv.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256(), deterministic_signing=True))
        return {"authenticator_data": b64u(auth), "client_data_json": b64u(client), "signature": b64u(sig)}


LAPTOP = FixedDev.make("ann-laptop")
ANSWER_SUBJECT = f"bus.ans.{HOME}.{TOKEN}"


def _signed(call: str, description: str, salt: bytes = SALT) -> tuple[str, str]:
    """(the signed string, the proof) of the page's `allow` over what it drew."""
    obj = {"v": 1, "kind": "signed-verdict", "home": HOME, "agent": AGENT, "request": ID, "tool": "Bash",
           "digest": digest(salt, call, description), "class": "host", "behavior": "allow", "signer": OWNER,
           "key": LAPTOP.cred, "iat": NOW, "exp": NOW + 600, "nonce": b64u(SALT_2)}
    raw = signedobj.canonical(obj)
    return raw.decode(), b64u(approvals.make_envelope(obj, {"assertion": LAPTOP.assertion(raw)}))


def _chain(why: str, call: str, description: str) -> Obj:
    bodies = texts(call, description)
    signed, proof = _signed(call, description)
    allow = ALLOW | {"proof": proof}
    return {
        "why": why, "digest": digest(SALT, call, description),
        "request": {"subject": f"req.permission.{AGENT}", "body": dump(NEW | {"call": call, "description": description})},
        "messages": [stored(b, n + 1) for n, b in enumerate(bodies)],
        "row": {"agent": AGENT, "home": HOME, "id": ID, "state": "open", "tool": "Bash", "allow": "signed",
                "salt": b64u(SALT), "call": call, "description": description, "answerable": True, "last": None,
                "outcome": None},
        "signed": signed,
        "post": dump({"agent": AGENT, "request": ID, "behavior": "allow", "proof": proof}),
        "verdict": {"subject": ANSWER_SUBJECT, "body": dump(allow)},
        "note": dump(NOTE | {"outcome": "allowed"}),
        "closed": [stored(closed(), n + 1, NOW + 60) for n in range(len(bodies))],
    }


def _spoiled() -> list[Obj]:
    """The first chain with one thing changed on the way: signed as the page then saw it, refused by the host."""
    def case(why: str, rule: str, call: str = CALL, description: str = SAYS, *, salt: bytes = SALT, sender: str = OWNER) -> Obj:
        return {"why": why, "rule": rule, "sender": sender, "body": dump(ALLOW | {"proof": _signed(call, description, salt)[1]})}

    return [
        case("another call shown", "prompt", '{"command":"rm -rf dist"}'),
        case("another description shown", "prompt", CALL, "Remove the dist folder"),
        case("the call's end shown as the start of the description", "prompt", CALL[:-1], CALL[-1:] + SAYS),
        case("another salt handed on", "prompt", salt=SALT_2),
        case("the sender's anchor in another spelling than the pin's", "signer", sender="Ann.K"),
        case("the sender as the subject's token spells it", "signer", sender=TOKEN),
        case("another person's anchor", "signer", sender="bob"),
    ]


# --- what each case ends in ----------------------------------------------------------------------

def _outcomes() -> list[Obj]:
    """The table of the design's point 9 (`row`: its first column) and what the other points add to it."""
    def c(when: str, answer: str | None, claude: str | None, note: Obj | None, page: Obj, post: list[Any] | None = None, *,
          nonce: str | None = None, row: bool = False) -> Obj:
        return {"when": when, "row": row, "answer": answer, "claude": claude, "nonce": nonce, "note": note, "page": page,
                "post": post}

    def end(outcome: str | None) -> Obj:
        return {"state": "closed", "last": None, "outcome": outcome}

    def close(outcome: str) -> Obj:
        return {"close": True, "outcome": outcome}

    opened = {"state": "open", "last": None, "outcome": None}
    refused = opened | {"last": "refused"}
    again = {"close": False, "outcome": "refused"}
    signed, deny = "signed allow", "deny"
    done, sent, gone = [200, "confirmed"], [202, "sent"], [404, "unknown"]
    return [
        c("The DM shows a size, the console the whole value", signed, "allow", close("allowed"), end("allowed"), done,
          nonce="spent", row=True),
        c("The terminal answered, the turn goes on", signed, "allow", close("allowed"), end("allowed"), done, nonce="spent", row=True),
        c("The turn ended", signed, None, close("terminal"), end("terminal"), gone, row=True),
        c("The host's server restarts", signed, None, None, opened, sent, row=True),
        c("The bridge restarts", signed, "allow", close("allowed"), opened, sent, nonce="spent", row=True),
        c("The NATS server restarts", None, None, None, {"state": None, "last": None, "outcome": None}, row=True),
        c("A verdict is replayed", signed, None, None, end("allowed"), nonce="spent", row=True),
        c("Two browsers answer", signed, None, None, end("allowed"), done, row=True),
        c("A yes after 24 hours", signed, None, None, end("lapsed"), gone, row=True),
        c("A deny in the console", deny, "deny", close("denied"), end("denied"), done),
        c("A deny that names no prompt", deny, "deny", close("denied"), end("denied")),
        c("A deny that names another prompt with the same id", deny, None, None, opened),
        c("An allow without a signature, at every level of Signed approvals", "unsigned allow", None, None, opened, [409, "proof"]),
        c("An allow whose signature the host refuses", signed, None, again, refused, [200, "refused"]),
        c("The same from another person's anchor", signed, None, None, opened),
        c("The prompt closes between the check and the allow", signed, None, close("terminal"), end("terminal"), done, nonce="spent"),
        c("A yes in the DM on a host that pins keys", "yes in the DM", None, {"close": False}, opened),
        c("A yes in the DM on a host that pins no key", "yes in the DM", "allow", close("allowed"), end("allowed")),
        c("A closing note without an outcome", None, None, {"close": True}, end(None)),
    ]


# --- the bridge's doubt message to the console (#1696) -------------------------------------------

def doubt(**more: Any) -> Obj:
    return changed({"v": 1, "kind": "doubt", "asked": NOW, "iat": NOW + 60, "exp": NOW + 60 + LIFE}, more)


def _doubts() -> list[Obj]:
    at = subject("doubt")
    body = dump(doubt())

    def d(why: str, message: Obj, rule: str = "ok") -> Obj:
        return {"why": why, "rule": rule, "subject": at, "body": dump(message)}

    return [
        d("a doubt about an open prompt", doubt()),
        *({"why": why, "rule": "subject", "subject": s, "body": body} for why, s in (
            ("a part in place of the word", subject(1)),
            ("the word in another case", subject("Doubt")),
            ("a token more", f"{at}.x"),
            ("no id", f"prompt.{TOKEN}.{AGENT}~doubt"),
            ("an id with a letter Claude Code does not use", subject("doubt", rid="abcdl")),
            ("the owner token of nobody", f"prompt.-.{AGENT}~{ID}~doubt"),
        )),
        *({"subject": at} | c for c in raw_cases(body)),
        {"why": "asked twice", "rule": "duplicate-key", "subject": at, "body": body[:-1] + f',"asked":{NOW}}}'},
        d("an unknown key", doubt(tool="Bash"), "keys"),
        d("no time of asking", doubt(asked=GONE), "keys"),
        d("v 2", doubt(v=2), "version"),
        d("the kind of a closed message", doubt(kind="closed"), "kind"),
        d("asked as text", doubt(asked=str(NOW)), "number"),
        d("it ends before it starts", doubt(exp=NOW), "times"),
        d("it lasts longer than 30 minutes", doubt(exp=NOW + 61 + LIFE), "times"),
    ]


ABOUT = (
    "What the host, the bridge, the console and its page say to each other about one permission prompt (ADR-022's amendment "
    "of 2026-12-23, #1380). Read by mcp/tests/test_permission_prompt_vectors.py, "
    "services/bridge/internal/permission/contract_test.go and console/web/src/trust/promptVectors.test.ts; made by "
    "mcp/tests/prompt_vectors.py (CB_WRITE_PROMPT_VECTORS=1), the same bytes in every run. A body stands as text (`body`) or, "
    "where it is no text, as hex (`body_hex`); `rule` is why it is refused, ok: it is taken. Each refused body has one fault.")


def build() -> Obj:
    now = NOW + 60
    return {
        "about": ABOUT,
        "requests": {
            "about": "C1, host to bridge: the payload of a request on <req>.permission.<agent>. `prompts`: `taken` is what the "
                     "bridge goes on with (allow null: a request of an older host), `dropped` why it takes the prompt as "
                     "terminal all the same (it logs a line; the DM goes out), `digest` what a signed verdict names (point 2). "
                     "`notes`: `close` and `outcome` as they count.",
            "prompts": [*_good_prompts(), *_dropped_prompts(), *_refused_prompts()], "notes": _notes()},
        "messages": {
            "about": "C2, bridge to console: one message each on <prompt>.<owner token>.<agent>~<id>~<1|2>, judged alone.",
            "cases": [*_good_messages(), *_bad_subjects(), *_bad_heads(), *_bad_bodies()]},
        "doubts": {
            "about": "C2, bridge to console, from a later bridge (#1696): on <prompt>.<owner token>.<agent>~<id>~doubt, "
                     "that the open prompt of this agent, id and `asked` may already be answered at the terminal. A hint "
                     "for the card: it opens and closes nothing, and a closed prompt wins over it.",
            "cases": _doubts()},
        "joined": {
            "about": "C2 put together at `now` (Unix seconds): the messages in the stream's order, `stored` its time. `state` whole: "
                     "`call` and `description` as drawn, `digest` over them; withheld: the host did not hand the text over; cut: "
                     "open, but the text is not whole; closed: `outcome` (null: none given); none: no message that counts. "
                     "`signable`: the messages allow a button; the agent's release and the login decide with it.",
            "now": now, "cases": [*_joined_whole(), *_joined_cut(), *_joined_closed()]},
        "verdicts": {
            "about": "C3, console to host: the body on <bus>.ans.<home>.<anchor token>, by its form alone. Whether an allow "
                     "counts is approvals.verify_verdict's word, over the proof's bytes.",
            "cases": _verdicts()},
        "prompt_refs": {
            "about": "The name of a prompt in a deny: SHA-256 (lower-case hex) over `prefix` and the 16 bytes of the salt. "
                     "`denies`: what the host does with a body on `sender`'s subject while its prompt with `salt`, `agent`, `id` and "
                     "`owner` is open and offered as `allow` says.",
            "prefix": REF_PREFIX,
            "cases": [{"salt": b64u(s), "ref": prompt_ref(s)} for s in (SALT, SALT_2, bytes(16))], "denies": _denies()},
        "chains": {
            "about": "One prompt all the way: the request (C1), the messages (C2), the page's row and its POST (C4), the string the "
                     "passkey signed, the verdict (C3), the host's note and the messages that end it. `spoiled`: the first one "
                     "changed on the way, `rule` is what approvals.verify_verdict says to it on `sender`'s subject.",
            "now": now, "owner": OWNER, "token": TOKEN,
            "pins": {"anchor": OWNER, "rp_id": RP, "origin": ORIGIN, "keys": [LAPTOP.key], "approves": [LAPTOP.cred]},
            "cases": [_chain("a short prompt, one message", CALL, SAYS),
                      _chain("two messages, cut inside a character", LONG, LONG_SAYS)],
            "spoiled": _spoiled()},
        "outcomes": {
            "about": "What each case ends in (point 9 of the design: `row` true, `when` its first column; the rest from the "
                     "other points). `answer` as given, `claude` what the host sends to Claude Code, `nonce` spent or null, `note` what the host "
                     "tells the bridge, `page` the prompt's row afterwards (state null: no row), `post` the console's status and "
                     "state for the page's POST (null: none, or it says nothing of the case).",
            "cases": _outcomes()},
    }
