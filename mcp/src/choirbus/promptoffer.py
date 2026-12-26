"""What a permission prompt offers the person (RT-6.13; ADR-022's amendment of 2026-12-23, points 1, 2, 5 and
13; #1380): the call as text, whether it may be signed for in the console, and the keys of the request that say
so. The server asks it only while the bridge names piece 14 (`promptrelay._permission_over_nats`), as one does since 0.132.0.

A wrong "whole" lets a person sign a call they did not see in full. So `signed` needs every check here to pass,
and in doubt, on an error or after `permission.CHECK_SEC` the terminal alone answers (`terminal`). A host that
pins no key gives `plain`: an unsigned yes counts there, as today, whatever was left out.

- **The call** is Claude Code's `input_preview`, read strictly (`read`) and written out again (`write`): the keys
  in the order they came, numbers as they were written, no blanks, characters outside ASCII as they are. File
  content stands in it as its size. It is not the DM's preview, which shortens long values too.
- **The description** of a tool of an MCP server is that tool's help text, not the agent's word on the call: it
  stays here, and an empty one travels and is hashed (#1680).
- **What travels is what is hashed:** `Offer.digest` is made of the very strings `Offer.keys` sends.
- **Nothing here logs,** and an `Offer`'s repr leaves out the salt and both texts: only `reasons`, fixed words,
  may go into a log.
"""
from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from . import approvals, callsecrets, permission, requests, shellpaths, signedobj, trust

PLAIN, SIGNED, TERMINAL = "plain", "signed", "terminal"

# Why only the terminal answers on a host that pins keys. The call as Claude Code sent it:
# no whole JSON object, a key twice, NaN, nested too deep; half a surrogate pair, or no text, there or as the
# description. Neither text goes on.
UNREADABLE = "unreadable"
MARKED = "marked"                # Claude Code left something out, here or in the description
EMPTY = "empty call"             # no arguments
KEY = "odd key"                  # a key outside ASCII: the lists of names cannot judge it
TOOL = "tool name"               # none that can be signed
DESCRIPTION = "description"      # Bash's own one in the call says something else than the prompt's
# what this host leaves out:
CONTENT = "file content"
CREDENTIAL = "credential"        # in the call, or the check gave no answer in time; neither text goes on
CREDENTIAL_TEXT = "credential in the description"  # neither text goes on
SIZE = "size"                    # both texts over 4096 bytes; neither goes on
REQUEST_SIZE = "request size"    # the request would be over 64 KiB; neither text goes on
# and who is asked:
NOT_OWNER = "not the owner"      # the prompt goes to someone else than the agent's owner
NO_KEY = "no key"                # the owner has no live pin with a key that approves

DEPTH_MAX = 32  # objects and arrays in one another; no tool's arguments come near
TOOL_CHARS = 200  # of a tool's name that is none: enough to find it, too long to pass for one
_WITHHELD = frozenset({UNREADABLE, CREDENTIAL, CREDENTIAL_TEXT, SIZE, REQUEST_SIZE})
# Claude Code's marks, wider than it writes them today.
_MARK = re.compile(r"⋯|code points elided|\[REDACTED|\(value unserializable", re.I)


class Unreadable(ValueError):
    """An `input_preview` that is no whole call. Its text names the rule alone, never the input."""


# --- the call as text ---------------------------------------------------------------------------------------

class _Int(int):
    """An integer that keeps how it was written (`-0`); a number to every check."""

    written: str


class _Float(float):
    """The same for `1.00` and `1e400`."""

    written: str


def _int(text: str) -> _Int:
    number = _Int(text)
    number.written = text
    return number


def _float(text: str) -> _Float:
    number = _Float(text)
    number.written = text
    return number


def _constant(_name: str) -> Any:
    raise Unreadable("no JSON number")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise Unreadable("a key twice in one object")
    return out


def _parsed(text: object) -> Any:
    if not isinstance(text, str):
        raise Unreadable("no text")
    try:
        return json.loads(text, object_pairs_hook=_object, parse_int=_int, parse_float=_float,
                          parse_constant=_constant)
    except Unreadable:
        raise
    except (ValueError, RecursionError):
        raise Unreadable("no JSON") from None


def read(text: object) -> dict[str, Any]:
    """The arguments in an `input_preview`, or Unreadable: a strict reader, since what it would pass over
    nobody would see. Its numbers keep how they were written, for `write`."""
    args = _parsed(text)
    if not isinstance(args, dict):
        raise Unreadable("no object")
    if _too_deep(args):
        raise Unreadable("nested too deep")
    if not _utf8(write(args)):
        raise Unreadable("half a surrogate pair")
    return args


def _inside(value: Any) -> list[Any]:
    if isinstance(value, dict):
        return list(value.values())
    return value if isinstance(value, list) else []


def _too_deep(value: Any) -> bool:
    level = [value]
    for _ in range(DEPTH_MAX):
        level = [inner for one in level for inner in _inside(one)]
    return any(isinstance(one, (dict, list)) for one in level)


def _utf8(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def write(value: Any) -> str:
    """A value `read` gave as JSON again, by the contract's form: the order of the keys and each number as they
    came, no blanks between the parts, only what JSON must escape escaped."""
    if isinstance(value, dict):
        return "{" + ",".join(f"{_plain(k)}:{write(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(write, value)) + "]"
    return value.written if isinstance(value, (_Int, _Float)) else _plain(value)


def _plain(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


# --- what it offers -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Asked:
    """Who a prompt goes to: the person's anchor, the anchor of the agent's attested owner, this host's pins as
    they are now, and the host's clock."""

    to: str
    owner: str
    pins: trust.State
    now: int


@dataclass(frozen=True)
class Offer:
    """What the host offers for one prompt. `call` and `description` are both there or both None; with `allow`
    `signed` they are there and `reasons` is empty. `reasons` are the constants above, also with `plain`, where
    they say what is missing from the text."""

    allow: str
    tool: str
    reasons: tuple[str, ...] = ()
    salt: bytes = field(default=b"", repr=False)
    call: str | None = field(default=None, repr=False)
    description: str | None = field(default=None, repr=False)

    @property
    def digest(self) -> str:
        """What a signed verdict must name: of the two texts as they travel; "" when none do."""
        if self.call is None or self.description is None:
            return ""
        return signedobj.prompt_digest(self.salt, self.call, self.description)

    @property
    def prompt_ref(self) -> str:
        """What a `deny` for this prompt names."""
        return signedobj.prompt_ref(self.salt)

    def keys(self) -> dict[str, str]:
        """The keys a `prompt` request gets beside today's. None for a `plain` prompt of a tool whose name has not
        the form: the bridge would take it as `terminal` and tell the person that the yes that counts does not."""
        if self.allow == PLAIN and not signedobj.tool_ok(self.tool):
            return {}
        out = {"tool": self.tool, "salt": signedobj.b64u(self.salt), "allow": self.allow}
        if self.call is not None and self.description is not None:
            out |= {"call": self.call, "description": self.description}
        return out

    def as_pinned(self) -> Offer:
        """The offer of a host that pinned a key while it was made: `plain` would invite a yes that counts no more."""
        return replace(self, allow=TERMINAL) if self.allow == PLAIN else self

    def open_prompt(self, home: str, agent: str, request: str, asked: Asked) -> approvals.OpenPrompt:
        """What `approvals.verify_verdict` compares a verdict with."""
        return approvals.OpenPrompt(home=home, agent=agent, request=request, tool=self.tool, digest=self.digest,
                                    offered=self.allow == SIGNED, to=asked.to, owner=asked.owner)

    def without_text(self, reason: str) -> Offer:
        """The same prompt with neither text: nothing to sign then."""
        return replace(self, allow=PLAIN if self.allow == PLAIN else TERMINAL, call=None, description=None,
                       reasons=(*self.reasons, reason))


async def offer(params: Mapping[str, Any], asked: Asked) -> Offer:
    """What Claude Code's prompt `params` offers the person in `asked`, with a new salt. Takes at most
    `permission.CHECK_SEC` for the look at the file system and never raises for what `params` holds."""
    name = params.get("tool_name")
    tool, args, call = name if isinstance(name, str) else "", _args(params), ""
    description = _agents_words(tool, params.get("description", ""))
    reasons = _of_the_rest(tool, description)
    if args is None:
        reasons.append(UNREADABLE)
    else:
        args, same = _without_description(tool, args, description)
        call, found = _judged(tool, args, description)
        reasons += found if same else [*found, DESCRIPTION]
        if _WITHHELD.isdisjoint(reasons) and await permission.in_time(_credential(tool, args, call)):
            reasons.append(CREDENTIAL)
    reasons += _of_the_person(asked)
    goes = _WITHHELD.isdisjoint(reasons)
    return Offer(allow=_allow(asked, reasons), tool=_sendable(tool), reasons=tuple(dict.fromkeys(reasons)),
                 salt=secrets.token_bytes(signedobj.PROMPT_SALT_BYTES),
                 call=call if goes else None, description=description if goes else None)


def _agents_words(tool: str, description: Any) -> Any:
    """The description without the help text of an MCP server's tool, which Claude Code gives as one. One that is
    no text stays, for the checks to refuse."""
    return "" if permission.of_mcp_server(tool) and isinstance(description, str) else description


def _args(params: Mapping[str, Any]) -> dict[str, Any] | None:
    try:
        return read(params.get("input_preview"))
    except Unreadable:
        return None


def request(base: Mapping[str, Any], made: Offer) -> tuple[dict[str, Any], Offer]:
    """The payload of the `prompt` request, `base` (today's keys) with the offer's, and the offer as it then
    stands: when both texts would take the request over the bridge's 64 KiB they stay here, and a signature is
    offered no more. The host keeps the returned offer, never the one it gave."""
    payload = {**base, **made.keys()}
    if made.call is None or requests.fits("permission", payload):
        return payload, made
    short = made.without_text(REQUEST_SIZE)
    return {**base, **short.keys()}, short


def _allow(asked: Asked, reasons: list[str]) -> str:
    if not asked.pins.pinned:
        return PLAIN
    return TERMINAL if reasons else SIGNED


def _sendable(tool: str) -> str:
    """A tool's name as it can travel: one outside the form stays outside it."""
    return tool if signedobj.tool_ok(tool) else tool[:TOOL_CHARS].encode("utf-8", "replace").decode("utf-8")


def _judged(tool: str, args: dict[str, Any], description: object) -> tuple[str, list[str]]:
    """The call as text, and what of point 1 speaks against a signature for it."""
    content = permission.file_content(tool, args)
    call = write(permission.without_content(tool, args) if content else args)
    found = {EMPTY: not args, CONTENT: content, MARKED: bool(_MARK.search(write(args))),
             KEY: not all(n.key.isascii() for n in _nodes(args)), SIZE: _too_long(call, description)}
    return call, [reason for reason, holds in found.items() if holds]


def _without_description(tool: str, args: dict[str, Any], description: object) -> tuple[dict[str, Any], bool]:
    """A `Bash` call without the agent's own words about it, which go beside it. When they are not the same
    text they stay in the call, so that nothing is missing from it unseen, and False."""
    if tool != "Bash" or "description" not in args:
        return args, True
    if args["description"] != description:
        return args, False
    return {k: v for k, v in args.items() if k != "description"}, True


def _too_long(call: str, description: object) -> bool:
    words = description if isinstance(description, str) else ""
    return len((call + words).encode("utf-8", "surrogatepass")) > signedobj.PROMPT_MAX_BYTES


def _of_the_rest(tool: str, description: object) -> list[str]:
    """What speaks against a signature beside the call."""
    out = [] if signedobj.tool_ok(tool) else [TOOL]
    if not isinstance(description, str):
        return [*out, UNREADABLE]
    found = {MARKED: bool(_MARK.search(description)), UNREADABLE: not _utf8(description),
             CREDENTIAL_TEXT: not _too_long("", description) and callsecrets.in_text(description)}
    return out + [reason for reason, holds in found.items() if holds]


def _of_the_person(asked: Asked) -> list[str]:
    if not asked.pins.pinned:
        return []
    out = [] if asked.to and asked.to == asked.owner else [NOT_OWNER]
    return out if approvals.can_sign(asked.pins, asked.owner, asked.now) else [*out, NO_KEY]


# --- credentials --------------------------------------------------------------------------------------------

def _nodes(args: dict[str, Any]) -> Iterator[permission._Node]:
    return permission._nodes(permission._Node("", args))


def _credential(tool: str, args: dict[str, Any], call: str) -> Callable[[], bool]:
    """The check for `permission.in_time`: whether the call touches a file that usually holds credentials, or
    seems to hold one itself (point 13)."""
    def check() -> bool:
        plain = {k: callsecrets.without_pwd(v) if isinstance(v, str) else v for k, v in args.items()}
        return (callsecrets.in_call(args, call) or permission.credential_call(tool, plain if tool == "Bash" else args)
                or any(map(shellpaths.names_credentials, _commands(tool, list(_nodes(args))))))
    return check


def _commands(tool: str, nodes: list[permission._Node]) -> list[str]:
    """What may be a shell command in a call: every text of `Bash`, and any other tool's under a key `command`."""
    return [n.value for n in nodes if isinstance(n.value, str)
            and (tool == "Bash" or permission._snake(n.key) == "command")]
