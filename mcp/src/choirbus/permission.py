"""Claude Code permission prompts relayed to the responsible human (RT-6.13).

Research preview (code.claude.com/docs/en/channels-reference, "Relay permission
prompts"). A channel that declares `claude/channel/permission` gets each
tool-use approval prompt as `notifications/claude/channel/permission_request`
with a five-letter request id, while the terminal dialog stays open. A verdict
`notifications/claude/channel/permission` {request_id, behavior: allow|deny}
answers it; whichever answer comes first wins, a verdict for an id that is no
longer open is dropped by Claude Code without a word.

The prompt goes by DM to the responsible human, and Mattermost keeps every post
(retention, search, admin access, backups). So the preview carries what a
decision needs and no file content: a Bash command in full, for any other tool
paths and short values, file content and long text only as their size. Claude
Code from 2.1.234 on puts `[REDACTED]` for a provider token it recognizes; a secret
without a known prefix or with whitespace in it (a private key block) arrives as it is.
A verdict counts only from a trusted human (server-verified author, RT-6.8):
`yes <id>` / `no <id>`, or 👍/👎 on the prompt post. On a host that pins keys only the
no counts there, a yes needs the terminal (ADR-022, step 10).

Claude Code says nothing when the terminal answers first. An open dialog of the
main conversation lets no turn end, so the turn's end (the Stop hook's presence
idle or listening) closes its prompts, with a note in the DM; those of a
subagent, which may wait on in the background, only when none runs any more. A
turn the person interrupts runs no Stop hook: their next prompt closes what the
main conversation left (step 5).

Each step leaves one JSON line in the relay log (`note`), so a prompt that got
no DM can be told from one Claude Code never sent.

In a home over NATS with plan B piece 10 on (RT-6.13 step 7) the session makes no
Mattermost call for a prompt: the bridge DMs it to the responsible human and carries
their answer back on `<bus>.hu.dm.<agent>.<anchor>`; a verdict counts only from that
very person (`Pending.to`), one of the session's attested trusted anchors who approves.
A verdict counts only for a prompt that was asked before it: Claude Code's ids come again, so
an answer must be newer, by the NATS server's time, than the prompt it names (`Pending.since`),
and a `yes <id>` as a message of its own newer than the bridge's answer that names the prompt's
post (`Pending.named`).

Where the bridge names piece 14 (since 0.132.0) the console answers too (RT-6.13 step 11, #1380): a
no by a click, a yes only signed, checked by `approvals.verify_verdict` in `in_thread`.
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import fnmatch
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar
from urllib.parse import unquote, urlsplit

from . import a2a, asks, attach, config, owners, promptorigin, secret_scan, session_file, stats
from .model import Answer, Mark

if TYPE_CHECKING:
    from .promptoffer import Offer  # it imports this module

T = TypeVar("T")

log = logging.getLogger(__name__)

CAPABILITY = "claude/channel/permission"
REQUEST = "notifications/claude/channel/permission_request"
VERDICT = "notifications/claude/channel/permission"
# What became of a prompt, as a line under it tells the bridge: the prompt closes with each but the last.
ALLOWED, DENIED, LAPSED, TERMINAL, REFUSED = "allowed", "denied", "lapsed", "terminal", "refused"
OUTCOMES = {"allow": ALLOWED, "deny": DENIED}
# Claude Code's ids: five letters a-z without l. /i for phone autocorrect.
REPLY = re.compile(r"^\s*(y|yes|n|no)\s+([a-km-z]{5})\s*$", re.I)
# A verdict counts as long as a yes on an ask (RT-6.11); and Claude Code says
# nothing when the terminal answered first: forget then.
MAX_AGE_SEC = float(asks.APPROVAL_SEC)
# Prompts that may still wait, a subagent's or one in doubt, stay open past a turn: the newest ones only.
# Those answered at the terminal look open too, and the bridge takes no 17th of an agent (RT-6.13 step 5).
MAYBE_WAITING_MAX = 4
# A person's answer that hangs on a post the host does not know yet holds up their other messages this long at
# most, once per open request, while the request for a prompt is out (the 5 s that request took at most
# before it waited PROMPT_SEC); then it is held for that prompt and judged once the request is over
# (RT-6.13 step 7, #1743).
SETTLE_SEC = 5.0
HELD_MAX = 16  # answers held at once; past it the oldest is dropped
# A post holds 16383 characters; Claude Code caps each field at 3,500.
PREVIEW_CHARS = 12000
CUT = " ⋯ cut"

# Not shown as themselves in the DM (#1804): controls (not \n and \t), format characters with the bidi
# and zero-width ones, line and paragraph separators, private use, unassigned and lone surrogates.
_UNSEEN = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cn", "Cs"})
# Nor these, whatever their category. _ODD is the bridge's list of characters that show as nothing
# (services/bridge/internal/linkguard/odd.go, held equal by a test); _MORE adds the rest of Unicode's
# Default_Ignorable_Code_Point (DerivedCoreProperties.txt, unassigned ranges with it) and U+2424, U+2800
# and U+FFFC, which Mattermost rewrites, shows as a blank or drops. The page's reader holds the same set.
_ODD = ("\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff"
        "\ufe00-\ufe0f\U000e0100-\U000e01ef")
_MORE = ("\u115f-\u1160\u17b4-\u17b5\u180b-\u180f\u2065-\u206f\u3164\uffa0\ufff0-\ufff8"
         "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff\u2424\u2800\ufffc")
_IGNORABLE = re.compile(f"[{_ODD}{_MORE}]")
_SPACES = " " * 10
_SPACED = re.compile(r"[^\S \n\t]")  # the approval shows whether the whole command is in view (RT-6.13)
HASH_NOTE = "What follows # may still run."
WIDE_COLUMNS = 40
# The bridge refuses a longer text (permission.go MaxPromptText) and a request over 64 KiB, of which
# 2 KiB stay for all but the text.
TEXT_CHARS = 16000
TEXT_BYTES = 62 * 1024
# Tools whose input carries file content: the DM names the path and sizes only.
CONTENT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
# A key that names a text to apply to files: content also where the call names no path.
PATCH_KEYS = frozenset({"patch", "diff"})
# Keys that name content, in snake case (_snake): whatever its length, beside a path.
CONTENT_KEYS = PATCH_KEYS | {
    "content", "old_string", "new_string", "new_source", "edits", "text", "body", "data",
    "new_text", "old_text", "new_str", "old_str", "lines", "insert", "replacement", "file_text", "contents"}
# The keys whose value the DM always shows whole.
PATH_KEYS = frozenset({"file_path", "notebook_path", "path"})
# What else names a path, for the checks alone: a key that ends so (camel case too) but is no
# profile, one of these names, or a value that starts like a path.
PATH_LISTS = ("paths", "files")
PATH_ENDINGS = ("path", "file", "filename", "file_name", "dir", "directory", "folder", *PATH_LISTS)
PATH_NAMES = frozenset({"source", "destination", "dest", "target"})
NO_PATHS = ("profile", "profiles")
PATH_LIKE = re.compile(r"~?/|\.\.?[\\/]|file:|[a-z]:[\\/]", re.I)
# Any other tool's string longer than this, or spanning lines, shows as its size.
SHORT_CHARS = 200
# Claude Code relays a longer value as its start and end around this marker.
ELIDED = re.compile(r"⋯ (\d+) code points elided ⋯")
# A key and, when it is a string, the start of its value and its closing quote, in a preview
# that Claude Code cut so that it no longer parses.
PAIR = re.compile(r'"((?:[^"\\]|\\.)*)"\s*:\s*(?:"((?:[^"\\]|\\.)*)("?))?')

# A key whose last part or parts name a secret: what lies under it never shows (`max_tokens` does).
SECRET_KEY = re.compile(
    r"(?:^|_)(?:password|passwd|passphrase|secret|token|api_key|private_key|credentials?)$")
# Files that usually hold credentials (credential_path): names, and folders anywhere in the path.
CREDENTIAL_NAMES = (
    ".env", ".env.*", "*.env", ".envrc", ".netrc", ".npmrc", ".pypirc", ".pgpass", ".my.cnf",
    ".git-credentials", ".htpasswd", "credentials*", "secret*", "kubeconfig", "*.tfvars", "*.tfstate*",
    "id_rsa*", "id_ecdsa*", "id_ed25519*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "*.kdbx", "*.gpg", "*.asc", "*.creds", "*.nk", "*.seed")
CREDENTIAL_FOLDERS = (
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config/gcloud", ".config/gh", "secrets")
_CREDENTIAL_NAME = re.compile("|".join(fnmatch.translate(n) for n in CREDENTIAL_NAMES))
# A variable, a wildcard, a control character or one of Claude Code's marks: no path to judge by.
_NO_PLAIN_PATH = re.compile(r"[$`*?\[\]{}⋯\x00-\x1f]|%\w+%|\(value unserializable\)")

# How long the look at the file system may take (credential_prompt), and how many of them may
# hang at once: a thread on a dead network mount cannot be ended.
CHECK_SEC = 1.0
CHECKS_MAX = 4
_checks = threading.BoundedSemaphore(CHECKS_MAX)
# The same for the check of a signed verdict, which may wait 2 s for the lock of the used nonces.
VERDICT_SEC = 5.0
verdict_checks = threading.BoundedSemaphore(CHECKS_MAX)


# The relay log (RT-6.13 step 6): past LOG_LINES it is cut to the newest LOG_KEEP,
# so a full log is not rewritten by every note.
LOG_LINES = 500
LOG_KEEP = 400


def log_path() -> Path | None:
    """`permission-<uid>.log` in the state directory, None without a bot id."""
    key = session_file.state_key(stats.bot_id())
    return session_file.state_dir() / f"permission-{key}.log" if key else None


def _clean(text: object, pattern: str, limit: int) -> str:
    return re.sub(pattern, "", str(text))[:limit]


def note(step: str, request_id: object, tool: object = "", reason: str = "") -> None:
    """One line of the relay log: time, request id, tool name, step, reason
    (RT-6.13 step 6). Never the prompt's description or preview, nor anything of
    the tool's input: the log is for telling what the relay did, and nobody
    keeps stderr. `reason` is a fixed word or a human's username, an error as
    its class name only. Never more than 500 lines: past that the newest 400 stay. Never raises: a failed write
    must not fail the relay."""
    try:
        path = log_path()
        if path is None:
            return
        line = json.dumps({
            "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "id": _clean(request_id, r"[^A-Za-z0-9]", 16),
            "tool": _clean(tool, r"[^\w.:-]", 64),
            "step": step,
            "reason": _clean(reason, r"[^\w .:@,-]", 120),
        }) + "\n"
        session_file.append_private(path, line)
        lines = path.read_text().splitlines(keepends=True)
        if len(lines) > LOG_LINES:
            session_file.write_private(path, "".join(lines[-LOG_KEEP:]))
    except Exception as exc:  # noqa: BLE001 — a diagnostic, never part of the relay
        # A warning: this is what makes a missing `request received` line ambiguous.
        log.warning("permission relay log not written: %s", type(exc).__name__)


def relayed() -> bool:
    """Someone can answer: the same variables trusted_humans() reads (RT-6.8)."""
    return any(config.env(v).strip() for v in owners.TRUSTED_VARS)


def parse(message: str) -> tuple[str, str] | None:
    """`yes abcde` → ("allow", "abcde"); None for anything else."""
    m = REPLY.match(message or "")
    if not m:
        return None
    return ("allow" if m[1].lower().startswith("y") else "deny"), m[2].lower()


def _unseen(char: str) -> bool:
    return char not in "\n\t" and (unicodedata.category(char) in _UNSEEN or _IGNORABLE.match(char) is not None)


def _escape(char: str) -> str:
    units = char.encode("utf-16-be", "surrogatepass")
    return "".join(f"\\u{units[i:i + 2].hex()}" for i in range(0, len(units), 2))


def _visible(text: str) -> str:
    """The text with every unseen character written as \\uXXXX, so none hides or reorders what is read."""
    return "".join(_escape(c) if _unseen(c) else c for c in text)


def _spaced(text: str) -> str:
    return _SPACED.sub(lambda found: _escape(found[0]), text)


def _named(name: str) -> str:
    """A tool's name for the DM's head: what is not an ASCII letter, digit, `_`, `.`, `:` or `-` stands
    as \\uXXXX, a backtick too, so nothing is dropped and nothing closes the code it stands in."""
    return "".join(c if re.fullmatch(r"[\w.:-]", c, re.ASCII) else _escape(c) for c in name) or "?"


def _fenced(text: str) -> str:
    """Untrusted text as a code block no backtick run inside can close."""
    runs = [len(r) for r in re.findall(r"`+", text)]
    fence = "`" * max(3, max(runs, default=0) + 1)
    return f"{fence}\n{text}\n{fence}"


def _inline(command: str) -> bool:
    """Whether Mattermost shows the command as inline code just as it is (#1804): by what is allowed, so
    web and phone agree on it: letters, marks, numbers, punctuation, symbols and single spaces, none at
    the edges and no run of ten, which would push the rest out of sight."""
    if command != command.strip(" ") or _SPACES in command:
        return False
    return all(c == " " or (unicodedata.category(c)[0] in "LMNPS" and not _unseen(c)) for c in command)


def _spanned(command: str) -> str:
    """Inline code no backtick run inside can close."""
    fence = "`" * (max((len(r) for r in re.findall(r"`+", command)), default=0) + 1)
    pad = " " if command.startswith("`") or command.endswith("`") else ""
    return f"{fence}{pad}{command}{pad}{fence}"


def _width_note(block: str) -> list[str]:
    """The approval shows whether the whole command is in view (RT-6.13 step 2). The console's page holds the same
    (`widthNote`)."""
    lines = block.split("\n")
    if len(lines) == 1 and sum(1 if ord(c) < 0x1100 else 2 for c in block) <= WIDE_COLUMNS:
        return []
    return [f"Block above: {len(lines)} line(s), longest {max(map(len, lines))} characters; it can scroll sideways."]


def _chars(text: str) -> int:
    """The length of the value Claude Code relayed, elided part included, the blanks around the marker not. Of a
    number of absurd length its start is enough: `int` refuses one of more than 4300 digits."""
    first, *rest = ELIDED.split(text)  # text, number, text, …
    if not rest:
        return len(text)
    between = sum(len(part.strip()) for part in rest[1:-1:2])
    return len(first.rstrip()) + between + len(rest[-1].lstrip()) + sum(int(n[:15]) for n in rest[::2])


def _size(text: str) -> str:
    """A value as its size. Claude Code folds line breaks to spaces (older
    versions did not), so lines are counted only where they are left."""
    lines = len(text.splitlines())
    return f"‹{_chars(text)} chars, {lines} lines›" if lines > 1 else f"‹{_chars(text)} chars›"


def _long(text: str) -> bool:
    return _chars(text) > SHORT_CHARS or "\n" in text


def _snake(key: str) -> str:
    """`newText`, `new-text` and `New.Text` as `new_text`, `APIKey` as `api_key`."""
    parts = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", key)
    return re.sub(r"[^a-z0-9]+", "_", parts.lower())


def _names_path(key: str) -> bool:
    name = _snake(key)
    return (name.endswith(PATH_ENDINGS) and not name.endswith(NO_PATHS)) or name in PATH_NAMES


class _Node(NamedTuple):
    """One value of a call: the key it goes by (an array's items go by the array's) and
    whether that key, or one above it, names content or a secret."""

    key: str
    value: Any
    content: bool = False
    secret: bool = False

    def child(self, key: str, value: Any) -> _Node:
        name = _snake(key)
        return _Node(key, value, self.content or name in CONTENT_KEYS,
                     self.secret or bool(SECRET_KEY.search(name)))

    def children(self) -> list[_Node]:
        if isinstance(self.value, dict):
            return [self.child(k, v) for k, v in self.value.items()]
        if isinstance(self.value, list):
            return [self._replace(value=v) for v in self.value]
        return []


def _nodes(node: _Node) -> Iterator[_Node]:
    """The node and every value below it."""
    yield node
    for child in node.children():
        yield from _nodes(child)


def _weight(value: Any) -> int:
    """The characters of all strings, numbers and keys in a value."""
    if isinstance(value, str):
        return _chars(value)
    if isinstance(value, dict):
        return sum(len(k) + _weight(v) for k, v in value.items())
    if isinstance(value, list):
        return sum(map(_weight, value))
    return len(json.dumps(value)) if _is_number(value) else 0


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_path(node: _Node) -> bool:
    """A value under a key that names a path, or one that starts like a path under a key that
    names no content. An array's items are judged, not it."""
    if isinstance(node.value, dict):
        return _names_path(node.key) and not any(_may_be_path(n) for c in node.children() for n in _nodes(c))
    return _may_be_path(node)


def _may_be_path(node: _Node) -> bool:
    """_is_path, but an object under a key that names a path always is one: it is, or it holds one. So a look
    into an object never looks into the objects in it again: nested ones took twice as long with each level."""
    if _names_path(node.key):
        return isinstance(node.value, (str, dict)) or _path_number(node)
    return isinstance(node.value, str) and not node.content and bool(PATH_LIKE.match(node.value))


def _path_number(node: _Node) -> bool:
    """Under a key that names a path a number (but a count: `max_files`) may be one that cannot be read; so may
    an object that names no path of its own (_is_path)."""
    return _is_number(node.value) and not _snake(node.key).endswith(PATH_LISTS)


def _path_list(node: _Node) -> bool:
    """Whether an array holds nothing but paths, none with a blank: no content, however long."""
    named = node.key in PATH_KEYS or (_names_path(node.key) and _snake(node.key).endswith(PATH_LISTS))
    return all(isinstance(c.value, str) and _is_path(c) and not re.search(r"\s", c.value)
               and (named or PATH_LIKE.match(c.value)) for c in node.children())


def _content_text(node: _Node) -> bool:
    if _names_path(node.key):
        return node.key not in PATH_KEYS and _long(node.value)
    return node.content or _long(node.value)


def _content_array(node: _Node) -> bool:
    if not node.value or _path_list(node):
        return False
    return node.content or _weight(node.value) > SHORT_CHARS


def _is_content(node: _Node) -> bool:
    """A long value, or any under a key that names content; an array's strings are added up, and
    a long key counts as a long value."""
    if isinstance(node.value, str):
        return _content_text(node)
    if isinstance(node.value, list):
        return _content_array(node)
    return isinstance(node.value, dict) and any(map(_long, node.value))


def _is_patch(node: _Node) -> bool:
    return _snake(node.key) in PATCH_KEYS and bool(node.value) and isinstance(node.value, (str, list, dict))


def file_content(tool: str, args: dict[str, Any]) -> bool:
    """Whether a call holds file content (RT-6.13 step 2): always for the four file tools, never
    for Bash; for any other tool a path and a long value anywhere in its arguments, or a patch."""
    return _file_content(tool, list(_nodes(_Node("", args))))


def without_content(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a call that holds file content as the DM shows them: the content as its size."""
    return _View(tool, content=True, credential=False)._object(_Node("", args))


def _file_content(tool: str, nodes: list[_Node]) -> bool:
    if tool == "Bash":
        return False
    if tool in CONTENT_TOOLS or any(map(_is_patch, nodes)):
        return True
    return any(map(_is_path, nodes)) and any(map(_is_content, nodes))


def _plain(path: str) -> str:
    """A path as written, a `file:` URL as the path it names."""
    return unquote(urlsplit(path).path) if path.lower().startswith("file:") else path


def _listed(path: str) -> bool:
    """Whether a path's last part or one of its folders is on the lists above, in any case."""
    parts = [p for p in re.split(r"[\\/]+", path.casefold()) if p not in ("", ".")]
    inside = f"/{'/'.join(parts)}/"
    return bool(parts and _CREDENTIAL_NAME.match(parts[-1])) or any(f"/{f}/" in inside for f in CREDENTIAL_FOLDERS)


def _resolved(path: str) -> str:
    """Where a path leads on this host, a relative one from the workspace."""
    return os.path.realpath(os.path.join(session_file.project_dir(), os.path.expanduser(path)))


def _credential_file(path: str) -> bool:
    """Whether a path, as written or as it resolves on this host, names a file or folder of the
    lists above or the bus's own state. It looks at the file system, so it can hang."""
    try:
        plain = _plain(path.strip())
        if _listed(plain):
            return True
        resolved = _resolved(plain)
    except (OSError, ValueError):
        return True
    return _listed(resolved) or any(
        f"{resolved}/".casefold().startswith(f"{d}/".casefold()) for d in attach.own_dirs())


def credential_path(path: object) -> bool:
    """Whether a file usually holds credentials, by its name, its folders or where a link leads.
    In doubt yes: no string, a variable, a wildcard, a part left out. The list cannot be
    complete: a password in `config.yml` is on none."""
    return not isinstance(path, str) or bool(_NO_PLAIN_PATH.search(path)) or _credential_file(path)


def credential_call(tool: str, args: dict[str, Any]) -> bool:
    """Whether the DM hides anything of a call as a credential: the call touches a file that
    usually holds some, a value looks like one, or a key names a secret. It can hang
    (_credential_file). A Bash command's words are not judged as paths."""
    nodes = list(_nodes(_Node("", args)))
    return (_credential_mode(tool, nodes) or _credential_value(nodes, doubt=False)
            or any(_is_secret(tool, n) for n in nodes))


def _is_secret(tool: str, node: _Node) -> bool:
    """A string or number under a key that names a secret; true, false and null tell none."""
    return node.secret and tool != "Bash" and (isinstance(node.value, str) or _is_number(node.value))


def _credential_mode(tool: str, nodes: list[_Node]) -> bool:
    """Whether every value but the paths is hidden: the call touches a file that usually holds
    credentials, or beside any path a value looks like one. In doubt yes: a file tool without a
    path, and beside a path a line too long to judge."""
    paths = [n for n in nodes if _is_path(n)]
    if not paths:
        return tool in CONTENT_TOOLS
    return any(map(_credential_node, paths)) or _credential_value(nodes, doubt=True)


def _credential_value(nodes: list[_Node], *, doubt: bool) -> bool:
    """Whether a string looks like a credential; `doubt`: one with a line too long to judge does."""
    found = [secret_scan.findings(n.value, file=True) for n in nodes if isinstance(n.value, str)]
    return any(found) or (doubt and None in found)


def _credential_node(node: _Node) -> bool:
    """credential_path; but a value that only starts like a path and holds a blank may be a
    sentence (`/deploy now?`), so its question mark is no wildcard."""
    if not _names_path(node.key) and re.search(r"\s", node.value):
        return _credential_file(node.value)
    return credential_path(node.value)


@dataclass(frozen=True)
class _View:
    """How the DM shows a call's values: long text, a value that looks like a credential and what
    a key names a secret as their size; in a call with file content (`content`) all of that too;
    in one with a credential file (`credential`) every value but the paths."""

    tool: str
    content: bool
    credential: bool

    def shown(self, node: _Node) -> Any:
        if isinstance(node.value, dict):
            return self._object(node)
        if isinstance(node.value, list):
            return self._array(node)
        if isinstance(node.value, str):
            return _size(node.value) if self.hides(node) else node.value
        if _is_number(node.value) and (self.credential or _is_secret(self.tool, node)):
            return _size(json.dumps(node.value))
        return node.value

    def hides(self, node: _Node) -> bool:
        """Whether a string shows as its size."""
        if self.tool == "Bash":
            return node.key not in PATH_KEYS | {"command"} and _long(node.value)
        if node.secret or node.key in PATH_KEYS:
            return node.secret
        if _long(node.value) or secret_scan.findings(node.value, file=True):
            return True
        return self._beside_paths(node) and not _is_path(node)

    def _beside_paths(self, node: _Node) -> bool:
        """Whether the call, not the value, makes it hidden."""
        return self.credential or (self.content and node.content)

    def _object(self, node: _Node) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for child in node.children():
            name = _size(child.key) if self.tool != "Bash" and _long(child.key) else child.key
            while name in out:  # two long keys of one size
                name += "+"
            out[name] = self.shown(child)
        return out

    def _array(self, node: _Node) -> Any:
        """An array as one size where it is content as a whole; one that holds objects or
        arrays keeps its shape, with their values as sizes."""
        whole = (self.content or self.credential) and _is_content(node)
        whole = whole or (node.secret and self.tool != "Bash")
        items = node.children()
        if self._one_size(items, whole):
            return f"‹{len(items)} items, {_weight(node.value)} chars›"
        return [self.shown(c._replace(content=node.content or whole)) for c in items]

    def _one_size(self, items: list[_Node], whole: bool) -> bool:
        if not items or any(isinstance(c.value, (dict, list)) for c in items):
            return False
        return whole or (self.credential and not any(map(_is_path, items)))


class _Call(NamedTuple):
    """An `input_preview` as read: its arguments, None when it is no whole JSON object; every
    value in it; and for one that does not parse each key and value found, with whether the
    value is there to its end."""

    args: dict[str, Any] | None
    nodes: list[_Node]
    pairs: list[tuple[str, str, str]]


def _read(text: str) -> _Call:
    try:
        args = json.loads(text)
    except ValueError:
        args = None
    if isinstance(args, dict):
        return _Call(args, list(_nodes(_Node("", args))), [])
    # Each escaped quote may start a search to the end; a longer text shows only as its size (_cut_preview).
    top, pairs = _Node("", text), PAIR.findall(text) if len(text) <= PREVIEW_CHARS else []
    return _Call(None, [top, *(top.child(k, v) for k, v, _ in pairs)], pairs)


def preview(tool: str, text: str, credential: bool | None = None) -> str:
    """input_preview without file content (RT-6.13): Bash's command in full, no
    decision without it; the rest as _View. Claude Code sends JSON-shaped text,
    cut per top-level field; what does not parse shows only for Bash, or short
    and without a sign of file content or credentials. `credential`: credential_prompt's
    answer; without it the check runs here."""
    call = _read(text)
    if tool == "Bash":
        view = _View(tool, content=False, credential=False)
        return text if call.args is None else _dump(view, call.args)
    if credential is None:
        credential = _credential_mode(tool, call.nodes)
    view = _View(tool, _file_content(tool, call.nodes), credential)
    return _cut_preview(view, text, call) if call.args is None else _dump(view, call.args)


def _dump(view: _View, args: dict[str, Any]) -> str:
    return json.dumps(view.shown(_Node("", args)), ensure_ascii=False)


def _cut_preview(view: _View, text: str, call: _Call) -> str:
    """A preview that is no JSON object, judged by the keys and values found in it."""
    hidden = (len(text) > PREVIEW_CHARS,  # no key was looked for (_read), and _chars leaves blanks out
              view.content, view.credential, _chars(text) > SHORT_CHARS,
              any(n.secret for n in call.nodes), _credential_value(call.nodes, doubt=False))
    if not any(hidden):
        return text
    named = [_Node("", {}).child(k, v) for k, v, closed in call.pairs if closed and _names_path(k)]
    paths = [f"{n.key}: {n.value}" for n in named if not view.hides(n)]
    return " ".join([*paths, f"‹input not shown: {_chars(text)} chars›"])


async def credential_prompt(params: Mapping[str, Any]) -> bool:
    """Whether the prompt's call touches a file that usually holds credentials (_credential_mode),
    for `prompt`. The model chose the path, and a look at a dead network mount hangs: so a call
    with a path is judged in a thread (in_time)."""
    tool, nodes = str(params.get("tool_name", "")), _read(str(params.get("input_preview", ""))).nodes
    if tool == "Bash" or not any(map(_is_path, nodes)):
        return tool in CONTENT_TOOLS
    return await in_time(lambda: _credential_mode(tool, nodes))


async def in_time(check: Callable[[], bool]) -> bool:
    """`check` by `in_thread`, True when it fails or takes longer than CHECK_SEC."""
    try:
        return await in_thread(check, CHECK_SEC, _checks)
    except NoAnswer as exc:
        log.warning("permission check: %s, the answer is yes", exc)
    except Exception as exc:  # noqa: BLE001 — in doubt yes
        log.warning("permission check failed: %s", type(exc).__name__)
    return True


class NoAnswer(Exception):
    """A check that gave no answer in its time or got no thread; its text is this module's own."""


def _settle(answer: asyncio.Future[Any], put: Callable[[Any], None], value: Any) -> None:
    """The thread's word, unless nobody waits for it any more."""
    if not answer.done():
        put(value)


def _spawn(run: Callable[[], None], slots: threading.Semaphore) -> None:
    """A thread that gives its slot back itself; without one the slot is given back here."""
    try:
        threading.Thread(target=run, name="permission-check", daemon=True).start()
    except RuntimeError:
        slots.release()
        raise NoAnswer("no thread to be had") from None


async def in_thread(check: Callable[[], T], sec: float, slots: threading.Semaphore) -> T:
    """What `check` returns or raises, run in a thread of its own; NoAnswer after `sec`. A thread that
    hangs is left behind: a daemon, so it holds up no exit, and at most as many as `slots` has; past
    that NoAnswer at once."""
    if not slots.acquire(blocking=False):
        raise NoAnswer("too many still hang")
    loop = asyncio.get_running_loop()
    answer: asyncio.Future[T] = loop.create_future()

    def run() -> None:
        put: Callable[[Any], None] = answer.set_result
        value: Any = None
        try:
            value = check()
        except Exception as exc:  # noqa: BLE001 — the caller's to judge
            put, value = answer.set_exception, exc
        finally:
            slots.release()
        with contextlib.suppress(RuntimeError):  # the loop has ended meanwhile
            loop.call_soon_threadsafe(_settle, answer, put, value)

    _spawn(run, slots)
    try:
        return await asyncio.wait_for(answer, sec)
    except asyncio.TimeoutError:
        raise NoAnswer(f"no answer in {sec:g} s") from None


def _how_to_answer(rid: str, pinned: bool) -> str:
    """The prompt's last line. On a host that pins keys a yes there carries no signature and
    approves nothing, so it is not invited (RT-6.13 step 10)."""
    yes, no = a2a.answer_symbol(Answer.YES), a2a.answer_symbol(Answer.NO)
    if pinned:
        return (f"To deny it, reply `no {rid}`, or {no} on this post. To allow it, answer at the terminal: "
                "this host pins your key, so a yes here does not count. The first answer wins.")
    return (f"Reply `yes {rid}` or `no {rid}`, or {yes} / {no} on this post. "
            "The terminal can answer too; the first answer wins.")


def unsigned_yes(rid: str, *, pinned: bool = True, signed: bool = False) -> str:
    """The line under a prompt whose yes did not count on a host that pins keys (RT-6.13 step 10), or
    that pinned them when the prompt went out and no longer does (`pinned` false, #1397). `signed`:
    the prompt offers a signature, so the console can allow it too (step 11)."""
    # a new message: the bridge carries a post once, so an edited `yes` is not read again
    why = "this host pins your key" if pinned else "this host pinned keys when it sent this prompt"
    where = "at the terminal, or on the console's Asks page" if signed and pinned else "at the terminal"
    return (f"A yes here does not count: {why}. Allow it {where}, or deny it by "
            f"sending `no {rid}` as a new message; it applies unless the terminal answered first.")


def older_yes(rid: str) -> str:
    """The line under a prompt for a yes that is not newer than the prompt itself, or as a message of
    its own not newer than the bridge's word on the prompt's post (RT-6.13 step 7)."""
    return (f"A yes from before this prompt was asked does not count; `{rid}` is still open. "
            "Answer it again here, or at the terminal.")


def untimed_yes(rid: str) -> str:
    """The line under a prompt for which the host did not know the NATS server's time (RT-6.13 step 7)."""
    return (f"A yes here does not count: this host cannot tell when it asked `{rid}`. "
            f"Allow it at the terminal, or deny it by sending `no {rid}` as a new message.")


def unposted_answer(rid: str) -> str:
    """The line under a prompt whose post the host never learned, for a yes or no reaction it could not
    match to any prompt (RT-6.13 step 7): it may have been on this one."""
    return (f"A reaction here does not count: the bridge's answer about `{rid}` did not reach this host. "
            f"Allow it at the terminal, or deny it by sending `no {rid}` as a new message.")


def unposted_yes(rid: str) -> str:
    """The line under a prompt whose post the host never learned, for a `yes <id>` as a message of its
    own (RT-6.13 step 7)."""
    return (f"A yes here does not count: the bridge's answer about `{rid}` did not reach this host. "
            f"Allow it at the terminal, or deny it by sending `no {rid}` as a new message.")


def edited_yes(rid: str) -> str:
    """The line under a prompt for a yes from a post that was edited: a yes counts only from a post never
    edited, a no always (RT-6.13 step 7)."""
    return (f"A yes in an edited message does not count; `{rid}` is still open. "
            "Answer it again in a new message, or at the terminal.")


def unwritten_yes(rid: str) -> str:
    """The line under a prompt for a yes whose Mattermost time the bridge did not name, where it named the
    prompt's (RT-6.13 step 7)."""
    return (f"A yes here does not count: this host cannot tell when it was written. "
            f"Allow `{rid}` at the terminal, or deny it by sending `no {rid}` as a new message.")


def of_mcp_server(tool: str) -> bool:
    """Whether Claude Code gives this tool's help text as a prompt's description, not the agent's words."""
    return tool.startswith("mcp__")


def _command_of(tool: str, params: Mapping[str, Any]) -> tuple[str, str] | None:
    """A `Bash` call as its command and its other arguments as JSON ("" for none), where the DM shows the
    command by itself (#1804). None, and the call shows as JSON as any other: a preview that is no whole
    object, no command text, or one with a character the DM would write as its escape."""
    args = _read(str(params.get("input_preview", ""))).args if tool == "Bash" else None
    command = args.get("command") if args else None
    if args is None or not isinstance(command, str) or not command or any(map(_unseen, command)) or "\t" in command \
            or _SPACED.search(command):
        return None
    return command, _others(args, params.get("description", ""))


def _others(args: dict[str, Any], said: object) -> str:
    """A `Bash` call's arguments beside its command as JSON, "" for none; a `description` equal to the
    prompt's is left out, it is shown as the agent's intent."""
    shown = _View("Bash", content=False, credential=False).shown(_Node("", args))
    rest = {k: v for k, v in shown.items() if k != "command" and not (k == "description" and args[k] == said)}
    return _spaced(_visible(json.dumps(rest, ensure_ascii=False))) if rest else ""


def _command_lines(command: str, rest: str, words: str, how: list[str], most: int) -> list[str]:
    """The DM's lines under its head for a command: agent text only as code, the labels outside."""
    shown = _start(command, min(most, PREVIEW_CHARS))
    inline = _inline(shown)
    lines = ["", "Command:", "", _spanned(shown) if inline else _fenced(shown)]
    for note in [] if inline else _width_note(shown):
        lines += ["", note]
    if "#" in command:
        lines += ["", HASH_NOTE]
    after = [*(["Other arguments:", _fenced(_start(rest, min(most, PREVIEW_CHARS)))] if rest else []),
             *(["Agent intent:", _fenced(_start(words, most))] if words else []), *how]
    return [*lines, "", *after] if after else lines


def prompt(params: Mapping[str, Any], *, pinned: bool = False, credential: bool | None = None,
           how: bool = True) -> str:
    """The DM to the human: what wants to run, a `Bash` command by itself (_command_of), and how to
    answer (`pinned`: whether this host pins keys, `credential`: credential_prompt's answer; `how`
    false: without that last line, which the bridge writes then, step 11). Both texts come from the
    model's tool call: shown as code, never as markdown, unseen characters as \\uXXXX. The help text
    of an MCP server's tool is left out, with its block (#1680)."""
    rid, description, name = (str(params.get(key, "")) for key in ("request_id", "description", "tool_name"))
    bare, words = re.sub(r"[^\w.:-]", "", name, flags=re.ASCII), not of_mcp_server(name)
    tool = _named(name)  # never shortened: only the name `Bash` itself gets the Bash form
    description = _visible(description)
    judged = name if bare == "Bash" else bare  # filtered to `Bash` alone skips no content or credential check
    call = _command_of(tool, params)
    args = "" if call else _visible(preview(judged, str(params.get("input_preview", "")), credential))

    def text(most: int) -> str:
        """The DM with none of its parts longer than `most`."""
        head = f"{a2a.symbol(Mark.LOCK)} **Permission for `{_start(tool, most)}`?** · id `{rid}`"
        last = [_how_to_answer(rid, pinned)] if how else []
        if call:
            return "\n".join([head, *_command_lines(*call, description, last, most)])
        said = [_fenced(_start(description, most))] if words else []
        block = _start(_spaced(args) if name == "Bash" else args, min(most, PREVIEW_CHARS))
        under = _width_note(block) if name == "Bash" else []
        return "\n".join([head, *said, _fenced(block), *under, *last])

    whole = text(max(PREVIEW_CHARS, len(description), len(tool)))
    if _deliverable(whole):
        return whole
    too_long = bisect.bisect_left(range(PREVIEW_CHARS), True, key=lambda n: not _deliverable(text(n)))
    return text(max(too_long - 1, 0))


def _start(text: str, most: int) -> str:
    """At most `most` characters of a text, and where any are missing the word that it is cut."""
    return text if len(text) <= most else text[:most] + CUT


def _deliverable(text: str) -> bool:
    """Whether the bridge takes a prompt of this text: it refuses a longer one, and no DM would go out."""
    size = len(json.dumps(text, ensure_ascii=False).encode("utf-8", "surrogatepass"))
    return len(text) <= TEXT_CHARS and size <= TEXT_BYTES


@dataclass(eq=False)
class Pending:
    """One open prompt, known before the request for it goes to the bridge (RT-6.13 step 11): an answer
    may be here before the bridge's own, or that one be lost."""

    post_id: str  # "" until the bridge names the post, for good when its answer is lost
    tool: str
    at: float
    # Plan B piece 10 (RT-6.13 step 7): the anchor of the person the bridge DMed the prompt
    # to, and their attested name; "" for a prompt DMed on Mattermost.
    to: str = ""
    name: str = ""
    settle_by: float = 0.0  # until when answers wait for the request, set by the first (`Relay.settled`)
    told: bool = False  # the line that an unsigned yes does not count is out (RT-6.13 step 10)
    pinned: bool = False  # the host pinned keys when the prompt went out: no unsigned yes ever counts (#1397)
    offer: Offer | None = None  # what the request offered the console, as it went out; None: today's request
    out: bool = False  # the request was written to the bus: from here on the bridge may have it
    asked: asyncio.Event = field(default_factory=asyncio.Event)  # the request is over, answered or not
    again: tuple[str, str] | None = None  # a closing line (text, outcome) to send once more after it
    # The NATS server's time when the prompt was added (RT-6.13 step 7): only an answer the server
    # stamped later is one to this prompt, since Claude Code's ids come again. 0.0: not known.
    since: float = 0.0
    # The same when the bridge's answer came that names the post: a `yes <id>` as a message of its own is
    # one to this prompt only when it is newer than that, since the person saw no DM before. 0.0: not known.
    named: float = 0.0
    # The prompt post's create_at on Mattermost's clock (ms), from the bridge's answer that names the post
    # (Cb-Prompt-Written): a yes counts only from a post written after it, by the answer's Cb-Written. 0: the
    # bridge named none (an older bridge: the NATS times alone).
    mm_at: int = 0
    said: set[str] = field(default_factory=set)  # the reasons a yes did not count that the person was told
    checking: asyncio.Lock = field(default_factory=asyncio.Lock)  # one signature at a time
    crowded_out: bool = False  # closed by MAYBE_WAITING_MAX alone: it may still wait at the terminal
    doubt: bool = False  # left standing by take_left: perhaps answered at the terminal already (#1696)
    doubt_sent: bool = False  # the bridge was told so, once

    def went_out(self) -> None:
        self.out = True

    def awaited_by(self, sender: str) -> bool:
        """Whether the bridge's word on this prompt's post is on its way, and `sender` is the one asked."""
        return self.out and self.to == sender and not self.asked.is_set()


CLOSED_POSTS_MAX = 256  # the posts of closed prompts a relay remembers (RT-6.67 step 9)


async def _request_over(pending: Pending, within: float | None, deadline: float | None) -> bool:
    """Waits for the request of `pending` to be over. False when the time of `Relay.settled` ran out first,
    at once when its `within` is 0."""
    if within is not None and within <= 0:
        return False
    try:
        await asyncio.wait_for(pending.asked.wait(),
                               None if deadline is None else max(0.0, deadline - time.monotonic()))
    except asyncio.TimeoutError:
        return False
    return True


class Relay:
    """Open prompts of this session, by request id and by prompt post."""

    def __init__(self) -> None:
        self.pending: dict[str, Pending] = {}
        self.lapsed: set[str] = set()  # the ids that ran out after MAX_AGE_SEC in this turn
        # RT-6.67 step 9: the posts of prompts that are open no more, the newest CLOSED_POSTS_MAX: a reply under
        # one is still the relay's, never the agent's `dm`
        self.closed: dict[str, None] = {}
        # answers (sender, the answer as it came) that hang on a post a request still out may name
        self.held: list[tuple[str, Any]] = []

    def _closed(self, prompt: Pending | None) -> None:
        if prompt is None or not prompt.post_id:
            return
        self.closed[prompt.post_id] = None
        while len(self.closed) > CLOSED_POSTS_MAX:
            del self.closed[next(iter(self.closed))]

    def named(self, request_id: str, prompt: Pending) -> None:
        """The bridge's answer named `prompt`'s post (RT-6.67 step 9). One that closed before that is
        remembered now: `_closed` had no post to keep then, and a reply under it is the relay's all the same."""
        if self.pending.get(request_id) is not prompt:
            self._closed(prompt)

    def knows(self, post_id: str) -> bool:
        """Whether `post_id` is the post of a prompt of this relay, open or closed in this process."""
        return bool(post_id) and (self.for_post(post_id) is not None or post_id in self.closed)

    def _expire(self) -> None:
        now = time.time()
        for rid in [r for r, p in self.pending.items() if now - p.at > MAX_AGE_SEC]:
            self._closed(self.pending.pop(rid))
            self.lapsed.add(rid)

    def add(self, request_id: str, tool: str, *, to: str = "", name: str = "", pinned: bool = False,
            offer: Offer | None = None, since: float = 0.0) -> Pending:
        """A prompt that is about to go out; its post is not known yet. `since` is the NATS server's
        time now, `at` the host's own for the 24 h."""
        self._expire()
        self.lapsed.discard(request_id)
        made = self.pending[request_id] = Pending("", tool, time.time(), to, name, pinned=pinned, offer=offer,
                                                  since=since)
        return made

    def get(self, request_id: str) -> Pending | None:
        self._expire()
        return self.pending.get(request_id)

    def __contains__(self, request_id: str) -> bool:
        self._expire()
        return request_id in self.pending

    def for_post(self, post_id: str) -> str | None:
        self._expire()
        return next((r for r, p in self.pending.items() if post_id and p.post_id == post_id), None)

    def take(self, request_id: str, prompt: Pending) -> bool:
        """Takes this very prompt out: False when it is open no more, also when another prompt has its
        id by now, since Claude Code's five letters can come again."""
        if self.get(request_id) is not prompt:
            return False
        self._closed(self.pending.pop(request_id))
        return True

    def drop(self, request_id: str) -> None:
        """Claude Code asks under this id anew: an answer to the prompt before it must not reach this one."""
        self._closed(self.pending.pop(request_id, None))

    async def settled(self, post_id: str, sender: str, request_id: str = "", *, within: float | None = None) -> bool:
        """Waits until a prompt of this post is known or no request is out that could name it: one for a
        prompt to `sender`, with this id when the answer names one. The people's other messages wait
        meanwhile, so not at all for a post that is known already. Without a post (a `yes <id>` as a
        message of its own) it waits for the request of the prompt with that id alone. False when
        `within` seconds ran out first, at once when it is 0: the caller holds the answer then (`hold`).
        Each request is waited for that long once: the first answer's time (`Pending.settle_by`) is every
        later one's."""
        deadline = None if within is None else time.monotonic() + within
        for rid, pending in list(self.pending.items()):
            if self.knows(post_id):  # open or closed: no request still out names it
                return True
            if request_id in ("", rid) and pending.awaited_by(sender):
                if within:
                    pending.settle_by = pending.settle_by or time.monotonic() + within
                until = None if deadline is None else min(deadline, pending.settle_by or deadline)
                if not await _request_over(pending, within, until):
                    return False
        return True

    def hold(self, sender: str, answer: Any) -> bool:
        """Keeps an answer of `sender` that `settled` gave up on, until a request for a prompt to them is
        over (`take_held`); False, and nothing kept, when none is out any more: judge it now."""
        if not any(p.awaited_by(sender) for p in self.pending.values()):
            return False
        self.held.append((sender, answer))
        if len(self.held) > HELD_MAX:  # RT-6.13 step 6: the relay log says that one is lost
            note("held answer dropped", "", reason=f"more than {HELD_MAX} answers held, the oldest goes")
        del self.held[:-HELD_MAX]
        return True

    def take_held(self, sender: str) -> list[Any]:
        """The answers of `sender` held so far, in the order they came, now no longer held."""
        mine = [a for s, a in self.held if s == sender]
        self.held = [(s, a) for s, a in self.held if s != sender]
        return mine

    def unposted(self, sender: str) -> list[tuple[str, Pending]]:
        """The open prompts to `sender` whose request is over and may have made a DM the host never
        learned the post of: an answer on a post in that DM is matched to none of them."""
        self._expire()
        return [(r, p) for r, p in self.pending.items()
                if p.to == sender and p.out and p.asked.is_set() and not p.post_id]

    def take_left(self, before: float = math.inf) -> dict[str, Pending]:
        """The prompts of the main conversation asked before the person's new prompt, or all of its own at
        the turn's end, now closed (RT-6.13 step 5): it waits at none of them any more. Of those that are
        not surely its own (promptorigin.of_main) the newest MAYBE_WAITING_MAX stay, marked `doubt`."""
        self._expire()
        old = {r: p for r, p in self.pending.items() if p.at < before}
        maybe = sorted((r for r, p in old.items() if not promptorigin.of_main(p.tool, p.at)), key=lambda r: old[r].at)
        for rid in maybe[:-MAYBE_WAITING_MAX]:
            old[rid].crowded_out = True
        taken = {r: p for r, p in old.items() if r not in maybe[-MAYBE_WAITING_MAX:]}
        for rid in taken:
            self._closed(self.pending.pop(rid))
        for rid in maybe[-MAYBE_WAITING_MAX:]:
            old[rid].doubt = True
        return taken

    def doubted(self) -> dict[str, Pending]:
        """The open prompts in doubt that the bridge was not told about."""
        self._expire()
        return {r: p for r, p in self.pending.items() if p.doubt and not p.doubt_sent}

    def take_all(self) -> dict[str, Pending]:
        """Every open prompt, now closed: the turn ended and no subagent runs (RT-6.13 step 5)."""
        self._expire()
        taken, self.pending = self.pending, {}
        for prompt in taken.values():
            self._closed(prompt)
        self.lapsed.clear()
        return taken
