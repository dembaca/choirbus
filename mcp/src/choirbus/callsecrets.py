"""Whether a tool call holds a credential, by the words beside a value (RT-6.13, ADR-022's amendment of
2026-12-23, point 13; #1380). For the offer of a signature alone (`promptoffer`): a call that seems to hold one is
answered at the terminal, and its text stays on this host.

Wider than `secret_scan`'s rules for files, which it takes in: the options of command lines (`curl -u`, `mysql -p`,
`--password`), a value beside any name that names a secret (`DB_PASS=`, `X-Api-Key:`, `secretKey`), and the pair of a
name and its value in an object or an array. A hit too many costs a button. The rule for long runs of characters
stays out: it would take every commit hash. What has no name and no known shape is not seen (`echo hunter2 | …`)."""
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from . import permission, secret_scan

# A name in snake case (permission._snake) that names a secret. `max_tokens` and a bare `key` or `auth` name none.
_SECRET = re.compile(
    r"passw|passphrase|passcode|kennwort|geheim|secret|token$"
    r"|(?:^|_)(?:pass|pwd|pw|pin|otp|psk|token|jwt|bearer|creds?|credentials?|authorization|cookies?"
    r"|(?:api|access|private|auth|account|master|signing|encryption|shared|license)_?key)(?:_|$)")
# `NAME=value`, `Name: value`, `"name": "value"`; JSON's null, true and false are no value.
_NAMED = re.compile(r"([\w.-]{1,64})[\"']?\s{0,8}[:=]\s{0,8}(?!(?:null|true|false)\b)[\"']?[^\s\"',;}\]]")
# `--name value`, `-name value`.
_OPTION = re.compile(r"(?<!\S)--?(\w[\w.-]{1,63})[ \t]{1,8}\S")
# `-u user:password` of curl, `-a` of httpie; `-u 1000:1000` is a user's and a group's number.
_USER = re.compile(r"(?<!\S)(?:-[ua]|--user|--auth)[ \t=]{0,8}(?!\d{1,10}:\d{1,10}(?!\S))[^\s:]{1,256}:\S")
# `-p value` or `-pvalue`, but no port and no protocol's number.
_DASH_P = re.compile(r"(?<!\S)-p(?:[ \t]{1,8}|(?=[^\s\"'}\]]{0,256}[^A-Za-z\s\"'}\]]))(?!\d{1,5}(?::\d{1,5}){1,2}(?!\S))\S")
# Where `-p` right after the command has another meaning: taken out before `_DASH_P` looks.
_OTHER_P = re.compile(r"(?<![\w-])(?:mkdir|cp|ssh|ps|pytest|git (?:log|show|diff|add)|npx|cargo \w{1,20})"
                      r"(?:[ \t]{1,8}-[A-Za-z]{1,8}){0,4}[ \t]{1,8}-p(?=[ \t])")
# Commands with an option of their own for it, whatever it looks like.
_COMMANDS = re.compile(r"(?<![\w-])(?:(?:mysql\w{0,16}|mariadb|sshpass|7za?)\b[^;|&\n]{0,512}?\s-p\S"
                       r"|redis-cli\b[^;|&\n]{0,512}?\s-a[ \t]{0,8}\S|(?:un)?zip\b[^;|&\n]{0,512}?\s-P[ \t]{0,8}\S)")
_VALUES = frozenset({"value", "values", "val"})


def in_text(text: str) -> bool:
    """Whether a text seems to hold a credential; one with a line too long to judge does."""
    if secret_scan.findings(text, file=True) != []:
        return True
    return any(map(_in_words, {text, re.sub(r"[\"'\\]", "", text)}))


def _in_words(text: str) -> bool:
    if any(p.search(text) for p in (_USER, _COMMANDS, secret_scan._USERINFO_SLASH, secret_scan._USERINFO_BARE)):
        return True
    return bool(_DASH_P.search(_OTHER_P.sub(" ", text))) or any(
        names_secret(m[1]) for pattern in (_NAMED, _OPTION) for m in pattern.finditer(text))


def names_secret(name: str) -> bool:
    """Whether what stands under this name would be a secret."""
    return bool(_SECRET.search(permission._snake(name)))


def in_call(args: dict[str, Any], call: str) -> bool:
    """Whether a call seems to hold one: in a key or a value, in `call`, its text as it would travel, under a key
    that names a secret, or in what an object or an array says of a name."""
    nodes = list(permission._nodes(permission._Node("", args)))
    texts = {call} | {n.key for n in nodes} | {n.value for n in nodes if isinstance(n.value, str)}
    return any(map(in_text, texts)) or any(map(_named_so, nodes)) or any(_paired(n.value) for n in nodes)


def _named_so(node: permission._Node) -> bool:
    filled = isinstance(node.value, str) or permission._is_number(node.value)
    return filled and (node.secret or names_secret(node.key))


def _paired(value: Any) -> bool:
    if isinstance(value, dict):
        return _object_of_two(value)
    return isinstance(value, list) and _array_of_two(value)


def _object_of_two(value: dict[str, Any]) -> bool:
    """`{"name": "DB_PASSWORD", "value": …}`"""
    return not _VALUES.isdisjoint(map(permission._snake, value)) and any(_names(value.values()))


def _array_of_two(value: list[Any]) -> bool:
    """`["--password", …]`, also among more, and `["Authorization", …]`"""
    words = " ".join(v for v in value if isinstance(v, str))
    return in_text(words) or (len(value) == 2 and any(_names(value[:1])))


def _names(values: Any) -> Iterator[bool]:
    return (names_secret(v) for v in values if isinstance(v, str) and re.fullmatch(r"[\w.-]{1,64}", v))
