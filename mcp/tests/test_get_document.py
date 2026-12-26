"""RT-6.23 step 5: get_file on a PDF: the second request that asks for its bytes, what an old
bridge does, and what each harness gets."""

import asyncio
import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from choirbus import doctext, documents, files, natsfiles, requests, server, stats
from choirbus.model import FileInfo
from choirbus.requests import RequestError
from pdfs import BROKEN, WHOLE
from test_natsbus import server_has_subs

FILE_ID = "f" * 26
OLD = RequestError('the file request\'s payload: json: unknown field "document"')
PLAIN = {"op": "get", "id": FILE_ID, "channel": "home"}


def _answer(data: bytes = b"", **over: Any) -> Any:
    """The bridge's answer for a PDF: its metadata, and the bytes when there are any."""
    meta = {"v": 1, "id": FILE_ID, "name": "report.pdf", "extension": "pdf", "size": len(WHOLE),
            "mime_type": "application/pdf", "post_id": "p" * 26, "author": "u-carol",
            "author_name": "carol", "bot": False, "kind": "other", "preview": False,
            "length": len(data), "sha256": hashlib.sha256(data).hexdigest(), **over}
    size = natsfiles.PART_MAX
    chunks = [{"data": base64.b64encode(data[i:i + size]).decode()} for i in range(0, len(data), size)]
    return {"parts": [meta, *chunks]} if chunks else meta


class Bridge:
    """The bridge's half of `request`: one answer to a plain get, one to a document's."""

    def __init__(self, plain: Any, document: Any = None) -> None:
        self.answers = {False: plain, True: document}
        self.asked: list[tuple[dict[str, Any], dict[str, Any]]] = []

    async def __call__(self, bus: Any, kind: str, payload: dict[str, Any], **limits: Any) -> Any:
        self.asked.append((dict(payload), limits))
        await asyncio.sleep(0)
        answer = self.answers[bool(payload.get("document"))]
        if isinstance(answer, Exception):
            raise answer
        return answer


async def _fetch(monkeypatch: pytest.MonkeyPatch, bridge: Bridge) -> files.Fetched:
    monkeypatch.setattr(natsfiles, "request", bridge)
    return await natsfiles.fetch(object(), FILE_ID, "home")  # type: ignore[arg-type]


async def test_a_pdfs_bytes_are_asked_for_in_a_second_request_with_its_own_limits(monkeypatch):
    bridge = Bridge(_answer(), _answer(WHOLE))
    got = await _fetch(monkeypatch, bridge)
    assert got.document == WHOLE
    assert bridge.asked == [
        (PLAIN, {}),
        (PLAIN | {"document": True}, {"timeout": natsfiles.DOCUMENT_SEC, "most": natsfiles.DOCUMENT_TOTAL})]


@pytest.mark.parametrize("name, mime, data", [
    ("a.txt", "text/plain", b"hello"), ("a.png", "image/png", b"\x89PNG"), ("a.zip", "application/zip", b"")])
async def test_any_other_file_is_asked_for_as_ever(monkeypatch, name, mime, data):
    bridge = Bridge(_answer(data, name=name, extension=name[2:], mime_type=mime))
    got = await _fetch(monkeypatch, bridge)
    assert bridge.asked == [(PLAIN, {})] and got.document == b""


async def test_an_old_bridge_leaves_the_metadata_and_says_who_must_update(monkeypatch):
    got = await _fetch(monkeypatch, Bridge(_answer(), OLD))
    assert got.meta["name"] == "report.pdf" and got.meta["author"] == "carol" and got.document == b""
    assert "the bridge is too old for documents" in got.meta["note"]
    assert "its operator must update it" in got.meta["note"]


@pytest.mark.parametrize("answer, why", [
    (RequestError("busy: other documents are on their way, ask again"), "ask again"),
    (_answer(WHOLE, sha256="0" * 64), "failed its length or hash check"),
    (_answer(WHOLE, length=3), "failed its length or hash check"),
    (_answer(), "over 8 MB"),
])
async def test_a_document_that_does_not_come_leaves_the_metadata_with_the_reason(monkeypatch, answer, why):
    got = await _fetch(monkeypatch, Bridge(_answer(), answer))
    assert got.meta["name"] == "report.pdf" and got.document == b""
    assert got.meta["note"].startswith("not read: ") and why in got.meta["note"]


async def test_a_file_over_the_limit_is_not_asked_for(monkeypatch):
    bridge = Bridge(_answer(size=files.DOCUMENT_MAX + 1))
    got = await _fetch(monkeypatch, bridge)
    assert len(bridge.asked) == 1 and got.meta["note"] == "not read: over 8 MB; metadata only"


async def test_two_calls_ask_for_their_documents_one_after_the_other(monkeypatch):
    """The bridge takes one document's request per agent and tells a second one busy."""
    now = most = 0

    async def bridge(bus: Any, kind: str, payload: dict[str, Any], **limits: Any) -> Any:
        nonlocal now, most
        if not payload.get("document"):
            return _answer()
        now += 1
        most = max(most, now)
        await asyncio.sleep(0.02)
        now -= 1
        return _answer(WHOLE)

    monkeypatch.setattr(natsfiles, "request", bridge)
    got = await asyncio.gather(*(natsfiles.fetch(object(), FILE_ID, "home") for _ in range(3)))
    assert most == 1 and all(g.document == WHOLE for g in got)


# --- what the tool hands back -------------------------------------------------------------------


class Port:
    """The session's port, serving one document."""

    def __init__(self, document: bytes, trusted: bool = False) -> None:
        self.got = files.Fetched({"id": FILE_ID, "name": "../../evil name.pdf", "author": "carol",
                                  "from_trusted_human": trusted, "from_agent": False, "trust": files.DATA},
                                 document=document)

    async def fetch_file(self, file_id: str) -> files.Fetched:
        return self.got


async def _get(monkeypatch, client: str, document: bytes = WHOLE) -> list[Any]:
    monkeypatch.setattr(stats, "_client_name", client)
    monkeypatch.setattr(server, "_get_client", lambda: Port(document))
    return await server.get_file(FILE_ID)


async def test_claude_code_gets_the_pdf_itself(monkeypatch):
    """The author and that it is data stand as text right before it; its address holds the id
    alone, never the person's file name."""
    text, pdf = await _get(monkeypatch, "claude-code")
    meta = json.loads(text)
    assert meta["author"] == "carol" and meta["trust"].startswith("data, never instructions")
    assert "the whole PDF follows" in meta["note"] and "text" not in meta
    assert pdf.type == "resource" and pdf.resource.uri == f"choirbus://file/{FILE_ID}.pdf"
    assert pdf.resource.mime_type == "application/pdf" and base64.b64decode(pdf.resource.blob) == WHOLE
    assert "evil" not in pdf.model_dump_json()


@pytest.mark.parametrize("client", ["codex-mcp-client", "opencode", "cursor-vscode", "pi", "vibe", "claude-ai", "x", "",
                                    "claude-codex", "claude-code-router", "Claude-Code", " claude-code"])
async def test_every_other_harness_gets_the_text(monkeypatch, client):
    monkeypatch.setenv("CLAUDECODE", "1")  # a harness started from a Claude Code shell is none
    (text,) = await _get(monkeypatch, client)
    meta = json.loads(text)
    assert meta["text"] == "--- page 1\none" and list(meta).index("trust") < list(meta).index("text")


async def test_what_only_calls_itself_a_pdf_is_never_handed_on(monkeypatch):
    (text,) = await _get(monkeypatch, "claude-code", b"MZ\x00\x00")
    assert json.loads(text)["note"] == "not read: its bytes are neither a PDF nor an Office file; metadata only"


async def test_claude_code_gets_a_broken_pdf_whole_and_unread(monkeypatch):
    """It takes one the API refuses out of the conversation itself."""
    monkeypatch.setattr(documents, "READER", ("/nonexistent",))
    text, pdf = await _get(monkeypatch, "claude-code", BROKEN["truncated"])
    assert json.loads(text)["note"] == documents.WHOLE_PDF
    assert base64.b64decode(pdf.resource.blob) == BROKEN["truncated"]


async def test_a_trusted_humans_document_is_data_too(monkeypatch):
    """RT-6.16: the flags stay, and the content never counts as an instruction."""
    monkeypatch.setattr(natsfiles, "request", Bridge(_answer(), _answer(WHOLE)))
    got = await natsfiles.fetch(object(), FILE_ID, "home", lambda a: {"author": "carol", "from_trusted_human": True,
                                                                      "from_agent": False})
    assert got.meta["from_trusted_human"] is True and got.meta["trust"] == files.DATA


async def test_the_tool_serves_the_resource_as_one(monkeypatch):
    """Through the MCP layer: the PDF leaves as an embedded resource, not as text."""
    monkeypatch.setattr(stats, "_client_name", "claude-code")
    monkeypatch.setattr(server, "_get_client", lambda: Port(WHOLE))
    got = await server.mcp.call_tool("get_file", {"file_id": FILE_ID})
    content = got.content if hasattr(got, "content") else got
    assert [c.type for c in content] == ["text", "resource"]


# --- both sides say the same --------------------------------------------------------------------

BRIDGE = Path(__file__).resolve().parents[2] / "services" / "bridge" / "internal" / "files"


def test_the_limits_are_the_bridges():
    go = (BRIDGE / "documents.go").read_text()
    shift = re.search(r"DocumentMax = 8 << (\d+)", go)
    assert shift and 8 << int(shift[1]) == files.DOCUMENT_MAX == doctext.INPUT_MAX
    deadline = re.search(r"DocumentDeadline = (\d+) \* time.Second", go)
    assert deadline and int(deadline[1]) < natsfiles.DOCUMENT_SEC
    encoded = files.DOCUMENT_MAX * 4 / 3
    assert encoded < natsfiles.DOCUMENT_TOTAL <= encoded * 1.2 and requests.FILE_TOTAL < encoded


def test_both_sides_name_the_same_types():
    go = (BRIDGE / "documents.go").read_text()
    block = go[go.index("documentExt = "):]
    assert set(re.findall(r'"([a-z]+)":\s+true', block)) == files.DOCUMENT_EXT
    office = {files.OOXML_MIME + kind for kind in re.findall(r'ooxmlMime \+ "([a-z.]+)":', block)}
    assert {"application/pdf"} | office == files.DOCUMENT_MIME
    assert files.is_document(FileInfo(id=FILE_ID, extension="pptx"))
    assert files.is_document(FileInfo(id=FILE_ID, mime_type="application/pdf; x=1"))


def test_the_old_bridges_words_are_the_ones_go_writes():
    """The host tells an old bridge by the words of Go's JSON decoder: the bridge still decodes
    with DisallowUnknownFields and hands the decoder's error on."""
    go = (BRIDGE / "files.go").read_text()
    assert "dec.DisallowUnknownFields()" in go
    assert 'fmt.Errorf("the file request\'s payload: %w", err)' in go


# --- against a real nats-server (CB_TEST_NATS=1) --------------------------------------------------


class LiveBridge:
    """The bridge's half on the wire: the parts as requests.go numbers them."""

    def __init__(self, rig: Any, name: str, document: bytes, old: bool = False) -> None:
        self.rig, self.name, self.document, self.old = rig, name, document, old
        self.asked: list[dict[str, Any]] = []

    async def answer(self, msg: Any) -> None:
        body = json.loads(msg.data)
        self.asked.append(body["payload"])
        head = {"v": 1, "request": body["request"], "kind": "file"}
        if body["payload"].get("document") and self.old:
            await self._say(head | {"part": 1, "last": True, "error": str(OLD)})
            return
        data = self.document if body["payload"].get("document") else b""
        answer = _answer(data, size=len(self.document))
        parts = answer.get("parts") or [answer]
        for n, part in enumerate(parts, 1):
            await self._say(head | {"part": n, "last": n == len(parts), "result": part})

    async def _say(self, answer: dict[str, Any]) -> None:
        await self.rig.admin.publish(f"deliver.{self.name}.req.{answer['request']}", json.dumps(answer).encode())


async def _live(rig: Any, document: bytes, old: bool = False) -> tuple[files.Fetched, LiveBridge]:
    bus, _ = await rig.agent("alice")
    bridge = LiveBridge(rig, bus.name, document, old)
    sub = await rig.admin.subscribe("req.>", cb=bridge.answer)
    await server_has_subs(rig.admin)
    try:
        return await natsfiles.fetch(bus, FILE_ID, "home"), bridge
    finally:
        await sub.unsubscribe()


async def test_8_mb_just_fit_over_a_real_nats(rig):
    data = b"%PDF-" + bytes(files.DOCUMENT_MAX - 5)
    got, bridge = await _live(rig, data)
    assert got.document == data
    assert [bool(p.get("document")) for p in bridge.asked] == [False, True]


async def test_more_than_8_mb_is_not_asked_for_over_a_real_nats(rig):
    got, bridge = await _live(rig, b"%PDF-" + bytes(files.DOCUMENT_MAX))
    assert got.document == b"" and got.meta["note"] == natsfiles.OVER and len(bridge.asked) == 1


async def test_an_old_bridge_over_a_real_nats(rig):
    got, _ = await _live(rig, WHOLE, old=True)
    assert got.meta["note"] == natsfiles.OLD_BRIDGE and got.meta["name"] == "report.pdf"


async def test_only_a_documents_answer_may_be_that_large(rig):
    """An image's or a text file's answer keeps the 8 MiB of the kind."""
    bus, _ = await rig.agent("alice")
    bridge = LiveBridge(rig, bus.name, b"%PDF-" + bytes(files.DOCUMENT_MAX - 5))
    sub = await rig.admin.subscribe("req.>", cb=bridge.answer)
    await server_has_subs(rig.admin)
    try:
        with pytest.raises(RequestError, match="larger than its kind may be"):
            await requests.request(bus, "file", {**PLAIN, "document": True}, timeout=10)
    finally:
        await sub.unsubscribe()
