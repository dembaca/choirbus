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
    r"passw|passphrase|passcode|kennwort|geheim|secret|token$|(?<!com)(?<!by)pass$"
    r"|(?:^|_)(?:pass|pwd|pw|pin|otp|psk|token|jwt|bearer|creds?|credentials?|authorization|cookies?|apikey"
    r"|(?:api|access|private|auth|account|master|signing|encryption|shared|license)_key)(?:_|$)")
_SOME_KEY = re.compile(r"(?:^|_)([a-z0-9]+)_key$")  # OPENAI_KEY, but none of these:
_PLAIN_KEYS = frozenset(
    "issue project parent epic board space primary foreign unique sort partition cache row group object file s3 public "
    "host index hot short idempotency dedup routing".split())
# `NAME=value`, `Name: value`, `"name": "value"`; JSON's null, true and false are no value.
_NAMED = re.compile(r"([\w.-]{1,64})[\"']?\s{0,8}[:=](?=\s{0,8}(?!(?:null|true|false)\b)[\"']?[^\s\"',;}\]])")
# `--name value`, `-name value`.
_OPTION = re.compile(r"(?<!\S)--?(\w[\w.-]{1,63})(?=[ \t]{1,8}\S)")
# `-u user:password` of curl, also `-su`, `-a` of httpie; not a user's and a group's number, not date's `-u +%H:%M`.
_USER = re.compile(r"(?<!\S)-(?:[A-Za-z]{0,8}[uU]|a|-(?:proxy-)?user|-auth)[ \t=]{0,8}(?!\+|\d{1,10}:\d{1,10}(?!\S))"
                   r"[^\s:)]{0,256}:\S")
# What `-p` takes beside a password: a port, a mapping of ports, a process.
_PORTS = r"(?:[\d.]{1,15}:)?(?:\d{0,5}:)?\d{1,7}(?:-\d{1,5})?(?:/(?:tcp|udp))?(?![^\s\"'}\],;)])"
# `-p value` or `-pvalue`.
_DASH_P = re.compile(rf"(?<!\S)-p(?:[ \t]{{1,8}}|(?=[^\s\"'}}\]]{{0,256}}[^A-Za-z\s\"'}}\]]))(?!{_PORTS})\S")
# Where `-p` has another meaning: taken out before `_DASH_P` looks.
_OTHER_P = re.compile(r"(?<![\w-])(?:git\b[^;|&\n]{0,512}?|(?:mkdir|cp|ssh|ps|pytest|npx|cargo \w{1,20})"
                      r"(?:[ \t]{1,8}-[A-Za-z]{1,8}){0,4})[ \t]{1,8}-p(?=[ \t])")
# Commands with an option of their own for it, whatever it looks like, and SQL's words.
_COMMANDS = re.compile(r"(?<![\w-])(?:(?:mysql\w{0,16}|mariadb|7za?)\b[^;|&\n]{0,512}?\s-p\S"
                       r"|(?:sshpass|login)\b[^;|&\n]{0,512}?\s-p[ \t]{0,8}\S"
                       r"|redis-cli\b[^;|&\n]{0,512}?\s-a[ \t]{0,8}\S|(?:un)?zip\b[^;|&\n]{0,512}?\s-P[ \t]{0,8}\S)"
                       r"|(?i:\b(?:password|identified\s{1,8}by)\s{1,8}\\{0,2}['\"][^\s'\"])")
# Tokens known by their start that secret_scan does not know, and Slack's webhooks.
_SHAPES = re.compile(r"(?<![A-Za-z0-9])(?:glpat-[\w-]{10}|AIza[\w-]{20}|npm_[A-Za-z0-9]{20}|[sr]k_(?:live|test)_[A-Za-z0-9]{8}"
                     r"|hvs\.[\w-]{10}|pypi-[\w-]{16})|hooks\.slack\.com/services/\w")
_PWD = re.compile(r"\$\{?(?:OLD)?PWD\b\}?")  # the shell's folder, no password
_VALUES = frozenset({"value", "values", "val", "text", "content", "data", "input"})


def without_pwd(text: str) -> str:
    """A text with `$PWD` as the folder it is: `pwd` names a password everywhere else."""
    return _PWD.sub(".", text)


def in_text(text: str) -> bool:
    """Whether a text seems to hold a credential; one with a line too long to judge does."""
    text = without_pwd(text)
    if secret_scan.findings(text, file=True) != []:
        return True
    return any(map(_in_words, {text, re.sub(r"[\"'\\]", "", re.sub(r"\\\s+", " ", text))}))


def _in_words(text: str) -> bool:
    known = (_USER, _COMMANDS, _SHAPES, secret_scan._USERINFO_SLASH, secret_scan._USERINFO_BARE)
    if any(p.search(text) for p in known) or _DASH_P.search(_OTHER_P.sub(" ", text)):
        return True
    return any(names_secret(m[1]) for pattern in (_NAMED, _OPTION) for m in pattern.finditer(text))


def names_secret(name: str) -> bool:
    """Whether what stands under this name would be a secret."""
    snake = permission._snake(name)
    some = _SOME_KEY.search(snake)
    return bool(_SECRET.search(snake)) or (some is not None and some[1] not in _PLAIN_KEYS)


def in_call(args: dict[str, Any], call: str) -> bool:
    """Whether a call seems to hold one: in a key or a value, in `call`, its text as it would travel, under a key
    that names a secret, or in what an object or an array says of a name."""
    nodes = list(permission._nodes(permission._Node("", args)))
    texts = {call} | {n.key for n in nodes} | {n.value for n in nodes if isinstance(n.value, str)}
    return any(map(in_text, texts)) or any(map(_named_so, nodes)) or any(_paired(n.value) for n in nodes)


def _named_so(node: permission._Node) -> bool:
    """A string or a number under a key that names a secret; a string also under `auth` or the plural (`api_keys`)."""
    if isinstance(node.value, str):
        name = permission._snake(node.key)
        return node.secret or name == "auth" or names_secret(name) or names_secret(name.removesuffix("s"))
    return permission._is_number(node.value) and (node.secret or names_secret(node.key))


def _paired(value: Any) -> bool:
    if isinstance(value, dict):
        return _object_of_two(value)
    return isinstance(value, list) and _array_of_two(value)


def _object_of_two(value: dict[str, Any]) -> bool:
    """`{"name": "DB_PASSWORD", "value": …}`, `{"type": "password", "text": …}`"""
    values = {k for k in value if permission._snake(k) in _VALUES}
    return any(values - {k} and any(_names([v])) for k, v in value.items())


def _array_of_two(value: list[Any]) -> bool:
    """`["--password", …]`, also among more, and `["Authorization", …]`"""
    words = " ".join(v for v in value if isinstance(v, str))
    return in_text(words) or (len(value) == 2 and any(_names(value[:1])))


def _names(values: Any) -> Iterator[bool]:
    return (names_secret(v) for v in values if isinstance(v, str) and len(v) <= 64)
