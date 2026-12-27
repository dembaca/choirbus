"""Files over the bridge: plan B piece 8 (ADR-014 phase 5, RT-6.23, RT-6.33).

Behind always (ADR-032) the session makes no Mattermost call for
files: an upload's bytes go to the bridge as parts of requests on
``<req>.file.<agent>`` — the first part declares the length and the SHA-256
hash of the whole, each part at most ``PART_MAX`` bytes, base64 in the
envelope — and the bridge uploads with the agent's own bridge bot and
answers with the file's Mattermost id. ``get_file`` asks the same subject
for a person's file, naming the channel it saw the file's post in; the
bridge answers in parts, the first the metadata (with the author's account
record and anchor), the others the bytes, and the session checks the length
and the hash — both a must in the answer — before it serves anything. The
bytes of a PDF take a second request that says ``document`` (``_document``).

The session checks a file before any part is sent (``attach.check``) and the
bridge checks it again (its own rules are the same): both sides, as the piece
asks. A request that fails raises ``RequestError`` — fail closed, no
fallback to a Mattermost call; the switch off, an unresolved home or a file
whose channel the session has not seen take today's path unchanged.

The author of a person's file is classified without a Mattermost read:
``bot`` marks a bot account (an agent's file); a person is trusted only when
the port's own classifier says so — the login service's record binding the
posting person's account to one of the session's attested trusted anchors,
the rule a Mattermost account approves by (RT-6.41 step 6,
``NatsPort._file_author`` through ``NatsPort._account_approves``); unsure
stays not trusted (RT-6.16). A foreign
owner is not told apart here (the answer's data does not carry it), which
touches nothing: the flags say "agent", "trusted" or "data", never "peer".
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Callable, Mapping

from . import files
from .model import FileInfo
from .requests import HISTORY_SEC, RequestError, request

if TYPE_CHECKING:
    from .natsbus import NatsBus

log = logging.getLogger(__name__)

# One part carries at most this many raw bytes: base64 and the envelope must
# stay under the scaffold's own body bound for the kind "file" (requests.py).
PART_MAX = 700 * 1024
# The most parts one direction takes: a file at today's size limit.
MAX_PARTS = (10 * 1024 * 1024 + PART_MAX - 1) // PART_MAX
# A fetched file's answer must name both: the bytes are checked against them.
_SUM = re.compile(r"[0-9a-f]{64}")

# What a fetched file's author fields come from: the bridge's answer alone.
AuthorOf = Callable[[Mapping[str, Any]], dict[str, Any]]


def _image_format(mime_type: str, has_preview: bool) -> str:
    """The format a fetched image is served as: the bridge made a preview a
    JPEG; else the original's own format, if an MCP client shows it as a
    picture (the bridge judges the same way, so the two agree)."""
    if has_preview:
        return "jpeg"
    return files._IMAGE_FORMATS.get(mime_type.split(";")[0].strip().lower(), "")  # noqa: SLF001


def _author_fields(answer: Mapping[str, Any],
                   author_of: AuthorOf | None = None) -> dict[str, Any]:
    """The uploader as an event names an author (RT-6.16), from the bridge's
    answer alone. The port's classifier decides trust (the account bound to an
    attested trusted anchor); without one — or without a word — a bot's file is an
    agent's and a person's is never trusted: unsure stays data (RT-6.16)."""
    out: dict[str, Any] = {
        "author": str(answer.get("author_name") or answer.get("author") or ""),
        "from_trusted_human": False, "from_agent": False}
    if answer.get("bot"):
        out["from_agent"] = True
        return out
    if author_of is not None:
        return {**out, **author_of(answer)}
    return out


async def upload(bus: NatsBus, channel: str, name: str, data: bytes) -> FileInfo:
    """Send one checked file to the bridge in parts (the ``put`` flow) and
    return what it uploaded: the file's Mattermost id, name and size, as
    today's ``ChatPort.upload_file`` answers it (RT-6.33 step 4). The parts
    go strictly one after another, each waiting for its ack, so one
    transfer per agent runs at a time; a refusal, or a lost answer before
    the last part, leaves nothing uploaded. A lost last answer leaves the
    file uploaded with its id unknown — the agent sends again, for its id
    cannot be told from the error."""
    length = len(data)
    digest = hashlib.sha256(data).hexdigest()
    file_id, out_name, size = "", name, length
    for part in range(1, (length + PART_MAX - 1) // PART_MAX + 1):
        last = part * PART_MAX >= length
        chunk = data[(part - 1) * PART_MAX:part * PART_MAX]
        # The last part carries the bridge's Mattermost upload of the whole, which takes
        # its time with multi-MB images (previews built in the call): the history read's
        # headroom, not the 5 s a plain request waits (HISTORY_SEC, as #286 round 2).
        answer = await request(bus, "file", {
            "op": "put", "name": name, "channel": channel, "length": length,
            "sha256": digest, "part": part, "last": last,
            "data": base64.b64encode(chunk).decode("ascii")},
            timeout=HISTORY_SEC if last else None)
        if last:
            file_id = str(answer.get("file_id") or "")
            out_name = str(answer.get("name") or name)
            try:
                size = int(answer.get("size") or length)
            except (TypeError, ValueError):
                size = length
    if not file_id:
        raise RequestError("the bridge's answer names no uploaded file")
    return FileInfo(id=file_id, name=out_name,
                    extension=out_name.rpartition(".")[2].lower(), size=size)


# The copy op (#411): the bridge waits up to 20 s for its copy of the post and the attach;
# the request waits a little longer, so the bridge's own answer ("pending") comes first.
COPY_SEC = 25.0
PENDING_NOTE = "the copy follows; do not post again"
# The bridge's answer for a post its mirror passed while it no longer holds the result (dropped
# after 10 minutes or 4096 entries, or a bridge restarted since): the bridge handled the post,
# but not whether Mattermost took it (a restart forgets a refused post too).
NOT_KEPT = "the copy's result is no longer kept"
NOT_KEPT_NOTE = "the bridge handled the post; what became of it and its files is no longer known: do not post again"


# A reply without files asks only whether it was written (#1304): the bridge waits 3 s for a
# brief copy op, the request a little longer.
MIRROR_SEC = 4.0
# A ``pending`` answered within AT_ONCE_SEC is the bridge's waits being taken (another reply's
# or agent's), not a result still to come: ask again after MIRROR_RETRY_SEC, inside MIRROR_SEC.
AT_ONCE_SEC = 1.0
MIRROR_RETRY_SEC = 0.6
NO_REASON = "the bridge wrote no post for it and gave no reason"
MIRROR_NOTE = ("the reply is on the bus but the bridge did not write it to Mattermost, so people "
               "there do not see it: do not post it again")


def unwritten(answer: Any) -> str:
    """Why the ``copy`` answer says the post was not written to Mattermost: its ``why``, or
    ``NO_REASON`` for a final answer with an empty ``post_id`` (an older bridge names none); ""
    when it was written or nothing final is said."""
    if not isinstance(answer, Mapping) or answer.get("pending") is True:
        return ""
    why = answer.get("why")
    if isinstance(why, str) and why:
        return why[:200]
    return NO_REASON if answer.get("post_id") == "" else ""


def says_unwritten(result: Mapping[str, Any]) -> bool:
    """Whether a tool result's `copy` keys tell the agent its post is not in Mattermost."""
    return "mirror_refused" in result or result.get("mm_post_id") == ""


def _unwritten_note(answer: Any) -> dict[str, str]:
    why = unwritten(answer)
    return {"mirror_refused": why, "mirror_note": MIRROR_NOTE} if why else {}


def _refused_files(raw: Any, ids: list[str], attached: list[str]) -> list[dict[str, str]]:
    """The ids the ``copy`` answer refused, with the bridge's reason; an id it names neither
    attached nor refused is refused here, never dropped unsaid."""
    want = set(ids)
    refused: list[dict[str, str]] = []
    for r in raw if isinstance(raw, list) else []:
        if isinstance(r, Mapping) and str(r.get("id") or "") in want and str(r["id"]) not in attached:
            refused.append({"id": str(r["id"]), "why": str(r.get("why") or "refused by the bridge")[:200]})
    named = set(attached) | {r["id"] for r in refused}
    return refused + [{"id": i, "why": "the bridge's answer does not name it"} for i in ids if i not in named]


async def _copy_answer(bus: NatsBus, channel: str, seq: int) -> Mapping[str, Any]:
    answer = await request(bus, "file", {"op": "copy", "channel": channel, "seq": seq},
                           timeout=COPY_SEC)
    if not isinstance(answer, Mapping):
        raise RequestError("the bridge's copy answer is not an object")
    return answer


def _files_result(answer: Mapping[str, Any], ids: list[str]) -> dict[str, Any]:
    """The tool result's keys for a ``copy`` answer about the files ``ids``."""
    if answer.get("pending") is True:
        return {"copy_pending": True, "copy_note": PENDING_NOTE}
    want = set(ids)
    attached = [str(i) for i in answer.get("attached") or [] if str(i) in want] \
        if isinstance(answer.get("attached"), list) else []
    refused = _refused_files(answer.get("refused"), ids, attached)
    out: dict[str, Any] = {"mm_post_id": str(answer.get("post_id") or ""), "files_attached": attached}
    if refused:
        out["files_refused"] = refused
    return out


async def copy(bus: NatsBus, channel: str, seq: int, ids: list[str]) -> dict[str, Any]:
    """Ask the bridge what became of the files of the agent's own post `seq` in `channel` (the
    ``copy`` op, RT-6.33 step 5). The bridge's mirror posts its copy with the agent's own bot,
    the one that uploaded the files (Mattermost attaches a file only to a post by its
    uploader), whether or not this is asked; the op only reports. Returns what the tool result
    shows: the copy's Mattermost ``post_id``, the
    ``attached`` ids, the ``refused`` ones with the bridge's reason (every id the answer does
    not name is refused here, never dropped unsaid), or ``copy_pending`` with
    ``PENDING_NOTE``. Raises ``RequestError`` when the bridge is away or answers an error."""
    return _files_result(await _copy_answer(bus, channel, seq), ids)


async def copy_reply(bus: NatsBus, channel: str, seq: int, ids: list[str]) -> dict[str, Any]:
    """``copy`` for a reply naming a Mattermost post: one the bridge did not write also carries
    ``mirror_refused`` and ``mirror_note`` (#1304, ``unwritten``)."""
    answer = await _copy_answer(bus, channel, seq)
    return _files_result(answer, ids) | _unwritten_note(answer)


def _asked_too_soon(answer: Any, asked: float, deadline: float) -> bool:
    """Whether ``answer`` is a ``pending`` given at once, with time left to ask again."""
    now = time.monotonic()
    return (isinstance(answer, Mapping) and answer.get("pending") is True
            and now - asked < AT_ONCE_SEC and deadline - now > MIRROR_RETRY_SEC)


async def mirror_refusal(bus: NatsBus, channel: str, seq: int) -> dict[str, str]:
    """What to show beside the agent's own reply `seq` in `channel`, a reply without files
    naming a Mattermost post: ``mirror_refused`` and ``mirror_note`` when the bridge did not
    write it (#1304, ``unwritten``); empty for a written reply or an answer still pending.
    Asks with ``brief``; a bridge before it refuses the unknown key and is asked without. A
    ``pending`` answered at once is asked again (``AT_ONCE_SEC``). Raises ``RequestError`` when the bridge is away or answers an error (also ``NOT_KEPT``:
    the outcome is unknown)."""
    payload: dict[str, Any] = {"op": "copy", "channel": channel, "seq": seq, "brief": True}
    deadline = time.monotonic() + MIRROR_SEC
    while True:
        asked = time.monotonic()
        try:
            answer = await request(bus, "file", dict(payload), timeout=deadline - asked)
        except RequestError as exc:
            if "brief" not in payload or 'unknown field "brief"' not in str(exc):
                raise
            del payload["brief"]
            continue
        if not _asked_too_soon(answer, asked, deadline):
            return _unwritten_note(answer)
        await asyncio.sleep(MIRROR_RETRY_SEC)


def _part_data(part: Any) -> bytes:
    """One answer part's bytes: base64, empty when it carries none."""
    if not isinstance(part, Mapping):
        return b""
    try:
        return base64.b64decode(str(part.get("data") or ""), validate=True)
    except Exception:  # noqa: BLE001 — a broken part is the answer's own error
        raise RequestError("the bridge's file answer has a part that is no base64") from None


def _file_info(meta: Mapping[str, Any], file_id: str) -> FileInfo:
    def _int(key: str) -> int:
        try:
            return int(meta.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    return FileInfo(id=str(meta.get("id") or file_id), name=str(meta.get("name") or ""),
                    extension=str(meta.get("extension") or "").lower(), size=_int("size"),
                    mime_type=str(meta.get("mime_type") or ""), width=_int("width"),
                    height=_int("height"), has_preview_image=bool(meta.get("preview")),
                    post_id=str(meta.get("post_id") or ""), user_id=str(meta.get("author") or ""))


def _checked(answer: Any) -> tuple[dict[str, Any], bytes]:
    """A get's answer: its metadata and its bytes, checked by the length and the hash the
    metadata must name. Raises ``RequestError`` when it does not hold together."""
    parts = answer["parts"] if isinstance(answer, dict) and isinstance(answer.get("parts"), list) \
        else [answer]
    if not parts or not isinstance(parts[0], Mapping):
        raise RequestError("the bridge's file answer has no metadata part")
    meta = dict(parts[0])
    want_len = meta.get("length")
    want_hash = str(meta.get("sha256") or "")
    if isinstance(want_len, bool) or not isinstance(want_len, int) or want_len < 0:
        raise RequestError("the bridge's file answer names no length")
    if not _SUM.fullmatch(want_hash):
        raise RequestError("the bridge's file answer names no sha256")
    data = b"".join(_part_data(p) for p in parts[1:])
    if len(data) != want_len or hashlib.sha256(data).hexdigest() != want_hash:
        raise RequestError("the bridge's file answer failed its length or hash check: "
                           "ask again (get_file <id>)")
    return meta, data


def _described(info: FileInfo, author: dict[str, Any], dm: bool = False) -> dict[str, Any]:
    """The result's metadata: the file, and its author as an event names one (RT-6.16). The rule for a file of
    a person's direct message (`dm`, RT-6.67 step 10): it is data and `task_only` as its post, whoever its
    author is, so `trust` and `task_only_hint` stand beside a `from_trusted_human` too."""
    out: dict[str, Any] = files.hint(info)
    if info.mime_type:
        out["mime_type"] = info.mime_type
    if info.width and info.height:
        out["width"], out["height"] = info.width, info.height
    if info.post_id:
        out["post_id"] = info.post_id
    out |= author
    if dm or not out["from_trusted_human"]:
        out["trust"] = files.DATA
    if dm:
        out |= {"task_only": True, "task_only_hint": files.DM_HINT}
    return out


async def fetch(bus: NatsBus, file_id: str, channel: str,
                author_of: AuthorOf | None = None, *, dm: bool = False) -> files.Fetched:
    """One person's file from the bridge (the ``get`` flow), naming the
    channel its post was seen in: the metadata and the bytes, checked by the
    length and the hash the answer must name before anything is served. A
    document's bytes take a second request (``_document``): the first says
    what the file is, and images and text files are asked for as ever.
    Raises ``RequestError`` when the bridge is away, the file is not the
    agent's to read in that channel, the piece is off there, or the answer
    does not hold together — the caller reports it as today's refusal.
    ``dm``: a file of a person's direct message to this agent (RT-6.67 step 10): the request
    names no channel and says ``"dm": true``."""
    ask: dict[str, Any] = {"op": "get", "id": file_id, "dm": True} if dm else {"op": "get", "id": file_id, "channel": channel}
    meta, data = _checked(await request(bus, "file", ask))
    info = _file_info(meta, file_id)
    out = files.Fetched(_described(info, _author_fields(meta, author_of), dm))
    what = files.kind(info)
    if what == "image":
        _image(out, info, data)
    elif what == "text":
        _text(out, info, data)
    elif files.is_document(info):
        await _document(out, info, bus, ask)
    else:
        out.meta["note"] = files.why_not(info)
    return out


def _image(out: files.Fetched, info: FileInfo, data: bytes) -> None:
    """The picture, or the note why there is none."""
    over = f"image over {files.IMAGE_MAX // 2**20} MB"
    fmt = _image_format(info.mime_type, info.has_preview_image)
    if not fmt:
        out.meta["note"] = (f"no preview and {info.mime_type or info.extension} "
                            "is no format shown as a picture")
    elif not info.has_preview_image and info.size > files.IMAGE_MAX:
        out.meta["note"] = f"{over} and no preview: not shown"
    elif not data or len(data) > files.IMAGE_MAX:
        # no bytes: the bridge served none on purpose, the image is over its own limit
        out.meta["note"] = f"{over}: not shown"
    else:
        out.image, out.image_format = data, fmt
        out.meta["shown"] = "preview" if info.has_preview_image else "original"


def _text(out: files.Fetched, info: FileInfo, data: bytes) -> None:
    """The text file's text, cut at its limit."""
    if not data:
        raise RequestError("the bridge's file answer has no text")
    if b"\x00" in data[:8192]:
        out.meta["note"] = "binary content: not shown"
        return
    text = data.decode("utf-8", errors="replace")
    if len(text) > files.TEXT_MAX or info.size > len(data):
        text = text[:files.TEXT_MAX]
        out.meta["note"] = (f"cut after {files.TEXT_MAX} characters; "
                            f"the file has {info.size or 'more'} bytes")
    out.meta["text"] = text


# A document's request alone (RT-6.23 step 5): 8 MB are 11 MB in base64, in 12 parts; the bridge
# answers within 15 s (files.DocumentDeadline), its wait for a free slot included, and then
# publishes the parts.
DOCUMENT_SEC = 25.0
DOCUMENT_TOTAL = 12 * 1024 * 1024
OLD_BRIDGE = ("not read: the bridge is too old for documents (before 0.132.0), its operator must "
              "update it; metadata only")
OVER = f"not read: over {files.DOCUMENT_MAX // 2**20} MB; metadata only"
# The bridge takes one document's request per agent: two calls of one session go one after the other.
_one_document = asyncio.Lock()


async def _document(out: files.Fetched, info: FileInfo, bus: NatsBus, ask: Mapping[str, Any]) -> None:
    """A document's bytes, by a second request that says so; without them the metadata and a
    note why. An old bridge refuses the field and serves everything else as before, so nothing
    here fails the call."""
    out.meta["trust"] = files.DATA  # also a trusted human's: they may pass on what others wrote
    if info.size > files.DOCUMENT_MAX:
        out.meta["note"] = OVER
        return
    try:
        async with _one_document:
            answer = await request(bus, "file", {**ask, "document": True},
                                   timeout=DOCUMENT_SEC, most=DOCUMENT_TOTAL)
        out.document = _checked(answer)[1]
    except RequestError as exc:
        old = 'unknown field "document"' in str(exc)
        out.meta["note"] = OLD_BRIDGE if old else f"not read: {exc}"
        return
    if not out.document:  # larger than Mattermost had said
        out.meta["note"] = OVER
