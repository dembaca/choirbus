"""Files attached to posts, for the agent (RT-6.23).

A slim post and an event name a post's files in a short `files` hint; the
agent fetches one with get_file. The session holds no chat token (ADR-032): the
bridge serves the bytes over NATS (RT-6.23), and this server hands back the
content: an image as a picture, a text file as text, anything else as metadata
only.
Nothing is written anywhere: the server may run on the host, outside the
agent's sandbox. Like a post, a file is data; only its author's class says
whether it may approve anything (RT-6.16).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Sequence

from .model import Refused

if TYPE_CHECKING:
    from .model import FileInfo
    from .port import ChatPort

# An image larger than this (its preview, else the original) is not shown.
IMAGE_MAX = 5 * 1024 * 1024
# A text file is cut after this many characters (about 5k tokens).
TEXT_MAX = 20_000
# Formats an MCP client shows as a picture.
_IMAGE_FORMATS = {"image/png": "png", "image/jpeg": "jpeg", "image/gif": "gif", "image/webp": "webp"}
_IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff", "heic", "svg"}
_TEXT_MIME = {"application/json", "application/xml", "application/yaml", "application/x-yaml",
              "application/toml", "application/javascript", "application/x-sh", "application/sql",
              "application/x-ndjson", "application/csv"}
_TEXT_EXT = {"txt", "md", "markdown", "csv", "tsv", "json", "jsonl", "ndjson", "log", "yaml", "yml",
             "toml", "ini", "cfg", "conf", "env", "xml", "html", "css", "js", "ts", "py", "sh", "go",
             "rs", "java", "kt", "rb", "php", "c", "h", "cpp", "sql", "diff", "patch", "properties"}


def hint(f: FileInfo) -> dict[str, Any]:
    """A file as a slim post names it: id, name, type (its extension), size in
    bytes; what Mattermost did not say is left out."""
    out: dict[str, Any] = {"id": f.id}
    if f.name:
        out["name"] = f.name
    if f.extension:
        out["type"] = f.extension
    if f.size:
        out["size"] = f.size
    return out


def attribute(hints: Any) -> str:
    """A slim post's `files` as one channel push attribute (string values
    only, RT-6.12 step 3): `<id> <name>` per file, joined by `; `."""
    if not isinstance(hints, list):
        return ""
    return "; ".join(" ".join(str(h.get(k)) for k in ("id", "name") if h.get(k))
                     for h in hints if isinstance(h, dict) and h.get("id"))


def kind(f: FileInfo) -> str:
    """image, text or '' (neither: metadata only)."""
    mime = f.mime_type.split(";")[0].strip().lower()
    if mime.startswith("image/") or f.extension in _IMAGE_EXT:
        return "image"
    if mime.startswith("text/") or mime in _TEXT_MIME or f.extension in _TEXT_EXT:
        return "text"
    return ""


@dataclass
class Fetched:
    """What get_file hands back: the metadata (with the text of a text file,
    or a note why there is no content), and an image's bytes and format."""

    meta: dict[str, Any] = field(default_factory=dict)
    image: bytes = b""
    image_format: str = ""


# Plan B piece 8 (RT-6.23 step 2): which channel a seen file id belongs to. Every
# slim post names the files of its post (slim._one harvests them here), so the
# session knows a file's channel without a Mattermost read; get_file's path over
# the bridge is switched per channel (planb.on(8, channel), NatsPort.fetch_file).
_seen: dict[str, str] = {}
_SEEN_MAX = 4096


def saw(fs: Sequence[FileInfo], channel_id: str) -> None:
    """Note the channel of the files a post carries; without this, a file id
    takes today's path (the session cannot tell its channel). The first post
    that names an id keeps it: any sender may name any id, so a later post
    naming another's file never moves it (the bridge checks the channel)."""
    if not channel_id:
        return
    for f in fs:
        if f.id and f.id not in _seen:
            _seen[f.id] = channel_id
    while len(_seen) > _SEEN_MAX:
        del _seen[next(iter(_seen))]


def channel_of(file_id: str) -> str:
    """The channel a seen post carried the file in ('' unknown)."""
    return _seen.get(file_id, "")



async def fetch(client: ChatPort, file_id: str) -> Fetched:
    """The file's metadata and content (RT-6.23 steps 2-4), over NATS only
    (NatsPort.fetch_file): no Mattermost call, the bytes checked by length and
    hash. Raises Refused for what NATS does not serve: a file no seen post named,
    a DM's file, or a bridge whose file handler is not wired (ADR-032)."""
    over_nats: Callable[[str], Awaitable[Fetched | None]] | None = getattr(client, "fetch_file", None)
    if over_nats is not None:
        got = await over_nats(file_id)
        if got is not None:
            return got
    if not channel_of(file_id):
        raise Refused(f"file {file_id} was not named by a post this session saw (a post "
                      "that carries only a file count names no ids: the bridge is older, or "
                      "its file handler is not wired); no file is read from Mattermost")
    raise Refused(f"file {file_id}: its channel does not serve files over NATS (a DM, or "
                  "the bridge's file handler is not wired); no file is read from Mattermost")
