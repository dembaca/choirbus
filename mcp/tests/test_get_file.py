"""RT-6.23: files a post carries, named in slim posts and pushes, fetched with get_file."""

import json
import time

import pytest

from choirbus import channel, files, server, slim, turnend
from choirbus.mmjson import file_of, post_of
from choirbus.model import FileInfo

from fakes import FakeChat

HUMAN = "h" * 26
STRANGER = "s" * 26
IMG = "i" * 26
TXT = "t" * 26
PDF = "p" * 26
ATTACHED = {
    "id": "a" * 26, "channel_id": "c1", "user_id": STRANGER, "create_at": 1, "message": "see this",
    "file_ids": [IMG],
    "metadata": {"files": [{"id": IMG, "user_id": STRANGER, "post_id": "a" * 26,
                            "name": "screenshot.png", "extension": "png", "size": 183_244,
                            "mime_type": "image/png", "width": 1600, "height": 900,
                            "has_preview_image": True, "create_at": 1, "mini_preview": "x" * 400}]},
}


def _chat(**info) -> FakeChat:
    c = FakeChat(names={HUMAN: "dembaca", STRANGER: "eve"}, trusted={HUMAN: "dembaca"})
    for fid, fi in info.items():
        c.files[fid] = fi
    return c


def _image(**kw) -> FileInfo:
    return FileInfo(**{"id": IMG, "name": "shot.png", "extension": "png", "size": 200_000,
                       "mime_type": "image/png", "has_preview_image": True,
                       "user_id": HUMAN, "post_id": "a" * 26, **kw})


async def _get(monkeypatch, c: FakeChat, fid: str) -> list:
    monkeypatch.setattr(server, "_get_client", lambda: c)
    return await server.get_file(fid)


@pytest.mark.asyncio
async def test_slim_post_names_its_files_short():
    """RT-6.23 step 1: id, name, type, size; Mattermost's other file keys stay out."""
    p = await slim.post(FakeChat(names={STRANGER: "eve"}), post_of(ATTACHED))
    assert p["files"] == [{"id": IMG, "name": "screenshot.png", "type": "png", "size": 183_244}]
    hint = json.dumps(p["files"], separators=(",", ":"))
    assert len(hint) < 90  # about 25 tokens per file
    bare = post_of({"id": "b" * 26, "file_ids": [IMG], "message": "x"})  # WebSocket without metadata
    assert (await slim.post(FakeChat(), bare))["files"] == [{"id": IMG}]
    assert "files" not in await slim.post(FakeChat(), post_of({"id": "b" * 26, "message": "x"}))


def test_a_push_names_the_files_as_one_attribute():
    """RT-6.23 step 1: the channel push carries `files` as a string attribute."""
    item = {"kind": "mention", "post": {"id": "p1", "message": "",
                                        "files": [{"id": IMG, "name": "shot.png", "size": 9},
                                                  {"id": TXT, "name": "log.txt"}]}}
    assert channel.notification(item)["meta"]["files"] == f"{IMG} shot.png; {TXT} log.txt"
    assert "files" not in channel.notification({"kind": "mention", "post": {"id": "p1"}})["meta"]


def test_a_digest_line_names_the_files_after_its_cut_text():
    """RT-6.23 step 1, RT-6.12 step 3: a digest line ends with the post's files,
    after the text's 300-character cut, so they are never cut off."""
    items = [{"post": {"id": "p1", "message": "a" * 400, "files": [{"id": IMG, "name": "shot.png"},
                                                                    {"id": TXT}]}},
             {"post": {"id": "p2", "message": "nothing attached"}}]
    lines = channel.digest(items, time.time())["content"].splitlines()
    assert lines[1].endswith(": " + "a" * 300 + f" · files: {IMG} shot.png; {TXT}")
    assert lines[2].endswith("): nothing attached")


def test_the_compaction_handoff_names_the_files():
    """RT-6.23, RT-6.7: an own post's files follow its cut text in the handoff."""
    me = "m" * 26
    text = turnend.handoff([{"user_id": me, "message": "b" * 700, "create_at": 1000,
                             "files": [{"id": IMG, "name": "shot.png"}]}], me)
    assert "] " + "b" * 600 + f" · files: {IMG} shot.png\n" in text


@pytest.mark.asyncio
async def test_an_invalid_file_id_is_refused(monkeypatch):
    """RT-6.23 error handling: an id that is no file id never reaches a read."""
    assert "invalid file id" in (await _get(monkeypatch, FakeChat(), "../x"))[0]


def test_file_info_is_read_from_mattermost_json():
    f = file_of(ATTACHED["metadata"]["files"][0])
    assert (f.id, f.extension, f.size, f.has_preview_image, f.user_id) == (IMG, "png", 183_244, True, STRANGER)


@pytest.mark.asyncio
async def test_a_bot_less_session_refuses_a_file_no_seen_post_named(monkeypatch):
    """RT-6.23 error handling, plan B gate 3: a session without a bot refuses a file id no
    seen post named (a DM's file too) and makes no Mattermost call for it."""
    from choirbus import nobot

    class _NoCall(FakeChat):
        async def file_info(self, file_id: str) -> FileInfo:
            raise AssertionError("no Mattermost call without a bot")

    c = _NoCall()
    c.token = None
    files._seen.pop(TXT, None)
    nobot.reset()
    nobot.hold(c)
    try:
        out = await _get(monkeypatch, c, TXT)
    finally:
        nobot.reset()
    assert json.loads(out[0])["refused"] == (
        f"file {TXT} was not named by a post this session saw (a post that carries only a "
        "file count names no ids: the bridge is older, or its file handler is not wired); "
        "no file is read from Mattermost")


def _bot_less_chat(cls: type) -> FakeChat:
    from choirbus import nobot
    c = cls()
    c.token = None
    nobot.reset()
    nobot.hold(c)
    return c


@pytest.mark.asyncio
async def test_a_bot_less_session_reads_a_file_a_persons_post_named(monkeypatch):
    """RT-6.23 step 2, plan B gate 3: a file id a person's post named, in a channel whose
    piece 8 is on, is served over the bridge: no Mattermost call at all."""
    from choirbus import nobot

    class _Serving(FakeChat):
        async def file_info(self, file_id: str) -> FileInfo:
            raise AssertionError("no Mattermost call without a bot")

        async def fetch_file(self, file_id: str):
            return files.Fetched({"id": file_id, "name": "plan.txt", "from_trusted_human": True})

    fid = "q" * 26
    files._seen.pop(fid, None)
    files.saw([FileInfo(id=fid)], "c1")  # what a person's post over NATS harvested
    try:
        out = await _get(monkeypatch, _bot_less_chat(_Serving), fid)
    finally:
        nobot.reset()
        files._seen.pop(fid, None)
    meta = json.loads(out[0])
    assert meta["name"] == "plan.txt" and meta["from_trusted_human"] is True


@pytest.mark.asyncio
async def test_a_bot_less_session_refuses_a_seen_file_nats_does_not_serve(monkeypatch):
    """RT-6.23 error handling, plan B gate 3: a seen file whose channel does not serve files
    over NATS (piece 8 off, or a DM) is refused without a bot, no Mattermost call."""
    from choirbus import nobot

    class _NoCall(FakeChat):
        async def file_info(self, file_id: str) -> FileInfo:
            raise AssertionError("no Mattermost call without a bot")

    files.saw([FileInfo(id=TXT)], "c1")
    try:
        out = await _get(monkeypatch, _bot_less_chat(_NoCall), TXT)
    finally:
        nobot.reset()
        files._seen.pop(TXT, None)
    assert json.loads(out[0])["refused"] == (
        f"file {TXT}: its channel does not serve files over NATS (a DM, or the bridge's file "
        "handler is not wired); no file is read from Mattermost")


@pytest.mark.asyncio
async def test_a_bridge_or_bus_failure_is_refused_with_its_error(monkeypatch):
    """RT-6.23 error handling: with piece 8 on, the port's error (the bridge away, the bus
    down) comes back as `refused` with its text, never an escaping exception."""
    from choirbus.nats_port import NatsPortError

    class _Down(FakeChat):
        async def fetch_file(self, file_id: str):
            raise NatsPortError("~home runs over NATS (plan B piece 8), but the bus is not up")

    out = await _get(monkeypatch, _Down(), TXT)
    assert json.loads(out[0])["refused"] == (
        "~home runs over NATS (plan B piece 8), but the bus is not up")
