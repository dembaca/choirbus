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
Code masks well-known secrets before it sends the preview.
A verdict counts only from a trusted human (server-verified author, RT-6.8):
`yes <id>` / `no <id>`, or 👍/👎 on the prompt post.

Claude Code says nothing when the terminal answers first. An open dialog lets
no turn end, so the turn's end (the Stop hook's presence idle or listening)
closes every prompt still open, with a note in the DM.

Each step leaves one JSON line in the relay log (`note`), so a prompt that got
no DM can be told from one Claude Code never sent.

In a home over NATS with plan B piece 10 on (RT-6.13 step 7) the session makes no
Mattermost call for a prompt: the bridge DMs it to the responsible human and carries
their answer back on `<bus>.hu.dm.<agent>.<anchor>`; a verdict counts only from that
very person (`Pending.to`), one of the session's attested trusted anchors who approves.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit

from . import a2a, asks, attach, config, owners, secret_scan, session_file, stats
from .model import Answer, Mark

log = logging.getLogger(__name__)

CAPABILITY = "claude/channel/permission"
REQUEST = "notifications/claude/channel/permission_request"
VERDICT = "notifications/claude/channel/permission"
# Claude Code's ids: five letters a-z without l. /i for phone autocorrect.
REPLY = re.compile(r"^\s*(y|yes|n|no)\s+([a-km-z]{5})\s*$", re.I)
# A verdict counts as long as a yes on an ask (RT-6.11); and Claude Code says
# nothing when the terminal answered first: forget then.
MAX_AGE_SEC = float(asks.APPROVAL_SEC)
# A post holds 16383 characters; Claude Code caps each field at 3,500.
PREVIEW_CHARS = 12000
# Tools whose input carries file content: the DM names the path and sizes only.
CONTENT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
# A key that names a text to apply to files: content also where the call names no path.
PATCH_KEYS = frozenset({"patch", "diff"})
# Keys that name content, in snake case (_snake): whatever its length, beside a path.
CONTENT_KEYS = PATCH_KEYS | {
    "content", "old_string", "new_string", "new_source", "edits", "text", "body", "data",
    "new_text", "old_text", "new_str", "old_str", "lines", "insert", "replacement"}
# The keys whose value the DM always shows whole.
PATH_KEYS = frozenset({"file_path", "notebook_path", "path"})
# What else names a path, for the checks alone: a key that ends so (camel case too), one of
# these names, or a value that starts like a path.
PATH_ENDINGS = ("path", "file", "filename", "file_name", "dir", "directory", "folder")
PATH_NAMES = frozenset({"source", "destination", "dest", "target"})
PATH_LIKE = re.compile(r"~?/|\.\.?[\\/]|file:|[a-z]:[\\/]", re.I)
# Any other tool's string longer than this, or spanning lines, shows as its size.
SHORT_CHARS = 200
# Claude Code relays a longer value as its start and end around this marker.
ELIDED = re.compile(r"\s*⋯ (\d+) code points elided ⋯\s*")
# A key and, when it is a string, the start of its value and its closing quote, in a preview
# that Claude Code cut so that it no longer parses.
PAIR = re.compile(r'"((?:[^"\\]|\\.)*)"\s*:\s*(?:"((?:[^"\\]|\\.)*)("?))?')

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


def _fenced(text: str) -> str:
    """Untrusted text as a code block no backtick run inside can close."""
    runs = [len(r) for r in re.findall(r"`+", text)]
    fence = "`" * max(3, max(runs, default=0) + 1)
    return f"{fence}\n{text}\n{fence}"


def _chars(text: str) -> int:
    """The length of the value Claude Code relayed, elided part included."""
    return len(ELIDED.sub("", text)) + sum(int(n) for n in ELIDED.findall(text))


def _size(text: str) -> str:
    """A value as its size. Claude Code folds line breaks to spaces (older
    versions did not), so lines are counted only where they are left."""
    lines = len(text.splitlines())
    return f"‹{_chars(text)} chars, {lines} lines›" if lines > 1 else f"‹{_chars(text)} chars›"


def _long(text: str) -> bool:
    return _chars(text) > SHORT_CHARS or "\n" in text


def _snake(key: str) -> str:
    """`newText` and `new-text` as `new_text`."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key).replace("-", "_").lower()


def _names_path(key: str) -> bool:
    name = _snake(key)
    return name.endswith(PATH_ENDINGS) or name in PATH_NAMES


class _Node(NamedTuple):
    """One value of a call: the key it goes by (an array's items go by the array's) and
    whether that key, or one above it, names content."""

    key: str
    value: Any
    content: bool = False

    def child(self, key: str, value: Any) -> _Node:
        return _Node(key, value, self.content or _snake(key) in CONTENT_KEYS)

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
    return 0 if value is None or isinstance(value, bool) else len(json.dumps(value))


def _is_path(node: _Node) -> bool:
    """A value under a key that names a path (also one that is no string: in doubt), or one that
    starts like a path under a key that names no content. An array's items are judged, not it."""
    if _names_path(node.key):
        return node.value is not None and not isinstance(node.value, list)
    return isinstance(node.value, str) and not node.content and bool(PATH_LIKE.match(node.value))


def _path_list(node: _Node) -> bool:
    """Whether an array holds nothing but paths, none with a blank: no content, however long."""
    return all(isinstance(c.value, str) and _is_path(c) and not re.search(r"\s", c.value)
               and (c.key in PATH_KEYS or PATH_LIKE.match(c.value)) for c in node.children())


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


def _credential_file(path: str) -> bool:
    """Whether a path, as written or as it resolves on this host (a link, a relative one from the
    workspace), names a file or folder of the lists above or the bus's own state."""
    try:
        plain = _plain(path.strip())
        resolved = os.path.realpath(os.path.join(session_file.project_dir(), os.path.expanduser(plain)))
    except (OSError, ValueError):
        return True
    return _listed(plain) or _listed(resolved) or any(
        f"{resolved}/".casefold().startswith(f"{d}/".casefold()) for d in attach.own_dirs())


def credential_path(path: object) -> bool:
    """Whether a file usually holds credentials, by its name, its folders or where a link leads.
    In doubt yes: no string, a variable, a wildcard, a part left out. The list cannot be
    complete: a password in `config.yml` is on none."""
    return not isinstance(path, str) or bool(_NO_PLAIN_PATH.search(path)) or _credential_file(path)


def credential_call(tool: str, args: dict[str, Any]) -> bool:
    """Whether a call touches a file that usually holds credentials, or a value of it looks like
    one (`secret_scan.findings`, the rules for files). In doubt yes: a file tool without a path,
    and beside a path a line too long to judge. A Bash command's words are not judged as paths."""
    return _credential_call(tool, list(_nodes(_Node("", args))))


def _credential_call(tool: str, nodes: list[_Node]) -> bool:
    paths = [n for n in nodes if _is_path(n)]
    if not paths and tool in CONTENT_TOOLS:
        return True
    return any(map(_credential_node, paths)) or _credential_value(nodes, doubt=bool(paths))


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
    """How the DM shows a call's values: long text as its size; in a call with file content
    (`content`) all of that too; with credentials (`credential`) every value but the paths."""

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
        if self.credential and type(node.value) in (int, float):  # true, false and null stay
            return _size(json.dumps(node.value))
        return node.value

    def hides(self, node: _Node) -> bool:
        """Whether a string shows as its size."""
        whole = PATH_KEYS | {"command"} if self.tool == "Bash" else PATH_KEYS
        if node.key in whole:
            return False
        if _long(node.value):
            return True
        if _is_path(node) and not secret_scan.findings(node.value, file=True):
            return False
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
        items = node.children()
        if self._one_size(items, whole):
            return f"‹{len(items)} items, {_weight(node.value)} chars›"
        return [self.shown(c._replace(content=node.content or whole)) for c in items]

    def _one_size(self, items: list[_Node], whole: bool) -> bool:
        if not items or any(isinstance(c.value, (dict, list)) for c in items):
            return False
        return whole or (self.credential and not any(map(_is_path, items)))


def preview(tool: str, text: str) -> str:
    """input_preview without file content (RT-6.13): Bash's command in full, no
    decision without it; the rest as _View. Claude Code sends JSON-shaped text,
    cut per top-level field; what does not parse shows only for Bash, or short
    and without a sign of file content or credentials."""
    try:
        args = json.loads(text)
    except ValueError:
        args = None
    if isinstance(args, dict):
        if tool == "Bash":
            view = _View(tool, content=False, credential=False)
        else:
            view = _View(tool, file_content(tool, args), credential_call(tool, args))
        return json.dumps(view.shown(_Node("", args)), ensure_ascii=False)
    return text if tool == "Bash" else _cut_preview(tool, text)


def _cut_preview(tool: str, text: str) -> str:
    """A preview that is no JSON object, judged by the keys and values found in it."""
    top = _Node("", text)
    pairs = PAIR.findall(text)
    nodes = [top, *(top.child(k, v) for k, v, _ in pairs)]
    view = _View(tool, _file_content(tool, nodes), _credential_call(tool, nodes))
    if not any((view.content, view.credential, _chars(text) > SHORT_CHARS)):
        return text
    named = [_Node(k, v) for k, v, closed in pairs if closed and _names_path(k)]
    paths = [f"{n.key}: {n.value}" for n in named if not view.hides(n)]
    return " ".join([*paths, f"‹input not shown: {_chars(text)} chars›"])


def prompt(params: Mapping[str, Any]) -> str:
    """The DM to the human: what wants to run, and how to answer. Both texts
    come from the model's tool call: shown as code, never as markdown."""
    rid = str(params.get("request_id", ""))
    tool = re.sub(r"[^\w.:-]", "", str(params.get("tool_name", ""))) or "?"
    args = preview(tool, str(params.get("input_preview", "")))
    if len(args) > PREVIEW_CHARS:
        args = args[:PREVIEW_CHARS] + " ⋯ cut"
    return "\n".join([
        f"{a2a.symbol(Mark.LOCK)} **Permission for `{tool}`?** · id `{rid}`",
        _fenced(str(params.get("description", ""))),
        _fenced(args),
        f"Reply `yes {rid}` or `no {rid}`, or {a2a.answer_symbol(Answer.YES)} / {a2a.answer_symbol(Answer.NO)} on this post. "
        "The terminal can answer too; the first answer wins.",
    ])


@dataclass
class Pending:
    post_id: str
    tool: str
    at: float
    # Plan B piece 10 (RT-6.13 step 7): the anchor of the person the bridge DMed the prompt
    # to, and their attested name; "" for a prompt DMed on Mattermost.
    to: str = ""
    name: str = ""


class Relay:
    """Open prompts of this session, by request id and by prompt post."""

    def __init__(self) -> None:
        self.pending: dict[str, Pending] = {}

    def _expire(self) -> None:
        now = time.time()
        for rid in [r for r, p in self.pending.items() if now - p.at > MAX_AGE_SEC]:
            del self.pending[rid]

    def add(self, request_id: str, post_id: str, tool: str, *, to: str = "", name: str = "") -> None:
        self._expire()
        self.pending[request_id] = Pending(post_id, tool, time.time(), to, name)

    def get(self, request_id: str) -> Pending | None:
        self._expire()
        return self.pending.get(request_id)

    def __contains__(self, request_id: str) -> bool:
        self._expire()
        return request_id in self.pending

    def for_post(self, post_id: str) -> str | None:
        self._expire()
        return next((r for r, p in self.pending.items() if p.post_id == post_id), None)

    def take(self, request_id: str) -> Pending | None:
        self._expire()
        return self.pending.pop(request_id, None)

    def take_all(self) -> dict[str, Pending]:
        """Every open prompt, now closed: the turn ended (RT-6.13 step 5)."""
        self._expire()
        taken, self.pending = self.pending, {}
        return taken
