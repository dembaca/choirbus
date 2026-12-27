"""The held request's text on the server's ask (ADR-045 point 4, RT-6.63 step 6, #1495): it stands in the ask's full
card, which the console reads, and in this process's memory; in no post, no record, no file of this host, no answer
of a tool and no log line, neither plain nor in base64."""

# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name
from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_ask_queue import _Bus, _Inbox
from test_foreigngate import AGENT, HOME, OWNER_ID, STRANGER, _setting, gatehost  # noqa: F401
from test_foreigngate_rejudge import _judging
from test_foreigngate_release import MM_POST, Port, _arrive, _gate, _person_post, _restart, quick  # noqa: F401
from test_follow import world  # noqa: F401 — the pinned host
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401
from test_natsbus import _unit_bus

from choirbus import (a2a, asks, askstate, channel, foreignarrival, foreignask, foreignentry, foreignform, foreigngate,
                      foreignhold, foreignmark, foreignopenask, foreignrecord, foreignslot, foreignsweep, foreignview,
                      nats_port, natsbus, server, slim, stats)
from choirbus.foreignslot import Slots
from choirbus.model import FileInfo, Post

MARKER = "drawnmarker7f3aq9zk"
ENTRY = foreignentry.key(AGENT, MM_POST)
REQUEST = f"Grüße! {MARKER} 😀\nwhere is it?"


def _forms(marker: str) -> set[str]:
    """The marker plain and as base64 has it inside a longer text, at each of the three offsets."""
    out = {marker}
    for pad in range(3):
        coded = base64.b64encode(b"\0" * pad + marker.encode()).decode().rstrip("=")
        out.add(coded[4 if pad else 0:-2])  # what stands before and after moves the first and last characters
    return out | {f.replace("+", "-").replace("/", "_") for f in out}


def _carries(raw: str | bytes, depth: int = 3) -> bool:
    """The marker in `raw`, plain or in base64, also where a base64 text holds another (a CARD line of asks-*.env)."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    if any(f in text for f in _forms(MARKER)):
        return True
    if not depth:
        return False
    for run in re.findall(r"[A-Za-z0-9+/_-]{24,}", text):
        run = run.replace("-", "+").replace("_", "/")
        run = run[:len(run) - len(run) % 4]
        if _carries(base64.b64decode(run), depth - 1):
            return True
    return False


def _files(tmp_path: Path) -> dict[str, bool]:
    return {str(p.relative_to(tmp_path)): _carries(p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file()}


def test_the_search_finds_the_marker_in_every_form() -> None:
    for lead in ("", "a", "ab", "abc"):
        inner = base64.urlsafe_b64encode((lead + REQUEST).encode()).decode().rstrip("=")
        assert _carries(inner)
        assert _carries("CARD=x " + base64.b64encode(json.dumps({"context": inner}).encode()).decode())
    assert not _carries(base64.b64encode(b"nothing of it in here, really").decode())


@pytest.fixture(autouse=True)
def forgotten() -> None:
    asks._whole.clear()


@pytest.fixture
def chat(gatehost: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> _Bus:
    """The host's own ask posted for real (server._post_foreign_ask), into a recording chat."""
    bus = _Bus()
    monkeypatch.setattr(server, "_get_client", lambda: bus)
    monkeypatch.setattr(server, "_get_inbox", _Inbox)
    monkeypatch.setattr(stats, "bot_id", lambda: AGENT)
    me = dataclasses.replace(bus.me, id=AGENT)

    async def self_me(_c: Any) -> Any:
        return me

    async def post_ask(_client: Any, ask: foreignsweep.Ask) -> str:
        return await server._post_foreign_ask(bus, ask)
    monkeypatch.setattr(server.identity, "self_me", self_me)
    monkeypatch.setattr(foreignsweep, "post_ask", post_ask)
    return bus


def _request(**kw: Any) -> Any:
    e = _person_post()
    e.post = dataclasses.replace(e.post, **({"message": REQUEST} | kw))
    return e


def _asked(chat: _Bus, e: Any | None = None) -> tuple[Port, natsbus.OpenAsk]:
    _setting()
    client, e = Port(), e or _request()
    client.memory[e.post.id] = e.post
    assert _arrive(_gate(client), e) == foreignarrival.DECIDED
    (ask,) = server._open_asks()
    return client, ask


def _mark(ask: natsbus.OpenAsk) -> foreignmark.Mark:
    m = foreignmark.read_mark(json.loads(natsbus.encode_ask_card(ask)))
    assert m is not None
    return m


# --- where it stands -------------------------------------------------------------------------------------------

def test_the_full_card_shows_the_request_as_it_was_held(chat: _Bus) -> None:
    _, ask = _asked(chat, _request(files=(FileInfo(id="f" * 26),)))
    m = _mark(ask)
    assert (m.text, m.cut, m.files) == (REQUEST, False, 1) and natsbus.card_whole(ask)
    held = foreignhold.held_for(AGENT)[MM_POST]
    assert held.ask == ask.mm and held.digest == foreignentry.digest(_request(files=(FileInfo(id="f" * 26),)).post)


def test_a_persons_post_the_bridge_cut_is_cut_on_the_card(chat: _Bus) -> None:
    _, ask = _asked(chat, _request(message="x" * foreignentry.TEXT_MAX))
    assert _mark(ask).cut and len(_mark(ask).text) == foreignmark.TEXT_MAX


# --- where it does not ------------------------------------------------------------------------------------------

def test_no_file_of_this_host_holds_the_text(chat: _Bus, tmp_path: Path) -> None:
    _asked(chat)
    got = _files(tmp_path)
    assert any(Path(p).name.startswith("asks-") for p in got) and any("foreign_held" in p for p in got)
    assert not [p for p, found in got.items() if found]
    asks.answered(AGENT, server._open_asks()[0].mm, time.time())                 # every later write of the file too
    assert not [p for p, found in _files(tmp_path).items() if found]


def test_the_post_in_mattermost_holds_no_text(chat: _Bus) -> None:
    _asked(chat)
    (posted,) = chat.posted
    assert posted["props"]["attachments"] and not _carries(json.dumps(posted, ensure_ascii=False))
    assert foreignmark.MARK_PREFIX not in json.dumps(posted)


def test_the_ask_record_and_its_states_hold_no_text_and_name_the_card_cut(chat: _Bus) -> None:
    _, ask = _asked(chat)
    ask = dataclasses.replace(ask, mm=f"n1:{HOME}:9", human="-")
    body = natsbus.encode_ask_record((ask,), int(time.time()), home=HOME)
    assert not _carries(body) and natsbus.record_cuts(body) == {ask.mm}          # answered from the full card only
    assert not _carries(natsbus.ask_card_bytes(ask))
    state = askstate.AskState(ask.mm, ask.kind, ask.answered, not ask.full, askstate.plain_no(ask.answers))
    assert not _carries(askstate.encode([state], int(time.time())))


@pytest.mark.asyncio
async def test_what_the_agent_reads_holds_no_text(chat: _Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    _setting()
    monkeypatch.setattr(server.hostjoin, "sandboxed", lambda *_a: True)       # test_follow's takes no argument
    e = _request()
    assert await foreigngate.arrive(foreignarrival._Arrival(_gate(Port()), e, False, None)) == foreignarrival.DECIDED
    item = {"kind": "mention", "post": {"message": e.post.message}, "gated": e.gated, **server._foreign_marks(e)}
    assert not _carries(json.dumps(channel.digest([item], 0), ensure_ascii=False))
    (posted,) = chat.posted
    own = Post(id=server._open_asks()[0].mm, channel_id="c", user_id=AGENT, create_at=1, message=posted["message"],
               kind=a2a.ASK, props=posted["props"])
    assert a2a.ask_card(own) and not _carries(json.dumps(a2a.ask_card(own)))     # `ask_card` read back
    assert not _carries(json.dumps(await slim.posts(chat, [own]), default=str))
    assert not _carries(json.dumps(asks.card(AGENT, own.id)))
    assert not _carries(json.dumps(await foreignrecord.info(), default=str))
    assert not _carries(await server.bus_info())
    for view in ("who", "tasks"):
        assert not _carries(await server.coordinator(view))
    assert not _carries(repr(await foreignview.shown(Port(), [_request().post], AGENT)))


def test_no_log_line_and_no_error_holds_the_text(chat: _Bus, monkeypatch: pytest.MonkeyPatch,
                                                 caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    _asked(chat)

    async def refused(_client: Any, ask: foreignsweep.Ask) -> str:
        raise RuntimeError(f"refused: {ask.context}")                             # an error that quotes all it got
    monkeypatch.setattr(foreignsweep, "post_ask", refused)
    e = _request(id="q" * 26, user_id="hu:zoe")
    assert _arrive(_gate(Port()), e) == foreignarrival.DECIDED
    assert "no ask for post" in caplog.text and not _carries(caplog.text)
    assert not _carries(repr(foreignmark.with_text(foreignmark.Mark("agent", "a", "h", "n1:h:1"), REQUEST, 0)))


def test_a_short_ask_with_a_mark_counts_as_cut_in_the_record_too() -> None:
    """So an answer by the record's hash alone, which shows neither the mark nor the text, never counts."""
    for text in ("short", ""):
        mark = foreignmark.with_text(foreignmark.Mark("agent", "a", "h", "n1:h:1"), text, 0)
        ask = natsbus.OpenAsk(mm="n1:h:2", kind="question", human="-", title="May I?", asked=1, cls="approach",
                              context=f"why\n{foreignmark.mark_line(mark)}", scope=foreignmark.MARK_SCOPE)
        assert natsbus.card_cut(ask) and not natsbus.card_cut(dataclasses.replace(ask, context="why"))


# --- the process ends ------------------------------------------------------------------------------------------

def _new_process() -> None:
    _restart()
    asks._whole.clear()


def test_after_a_restart_the_old_ask_gives_no_card_and_no_hash_and_a_new_one_shows_the_text(chat: _Bus) -> None:
    client, first = _asked(chat)
    _new_process()
    (stale,) = server._open_asks()
    assert stale.mm == first.mm and _mark(stale).text == "" and not stale.full and not natsbus.card_whole(stale)
    assert natsbus.card_cut(stale)                                               # no hash of the record counts either
    asyncio.run(_judging(client).connected())
    (anew,) = server._open_asks()                                                # the old ask closed
    assert anew.mm != first.mm and _mark(anew).text == REQUEST and natsbus.card_whole(anew)


def _console(ask: natsbus.OpenAsk) -> str:
    """The hash a console answers with, from the full card the asking process published."""
    return hashlib.sha256(natsbus.encode_ask_card(ask)).hexdigest()


def _counts(card: str, ask: natsbus.OpenAsk) -> bool:
    """Whether an answer with that hash counts for the ask as this process knows it (NatsPort._card_mismatch)."""
    port = SimpleNamespace(_live=lambda: None)
    got = nats_port.NatsPort._card_mismatch(port, ask, card, natsbus.clean_ask(ask).cut,  # type: ignore[arg-type]
                                            natsbus.ask_card_sha256(ask), natsbus.ask_card_sha256_v3(ask))
    return got == ""


@pytest.mark.parametrize("restarts", [1, 2, 3])
def test_after_each_restart_once_from_the_console_delivers_exactly_once(chat: _Bus, restarts: int) -> None:
    """Every new process asks anew: only the one that asked knows the text, so only its card's hash counts."""
    client, ask = _asked(chat)
    g = _gate(client)
    for _ in range(restarts):
        old = _console(ask)
        _new_process()
        g = _judging(client)
        asyncio.run(g.connected())
        (ask,) = server._open_asks()
        assert not _counts(old, ask)                                             # the earlier card's answer is void
    assert len(chat.posted) == 1 + restarts and _mark(ask).text == REQUEST and _counts(_console(ask), ask)
    for _ in range(2):                                                           # a reconnect asks nothing anew
        asyncio.run(g.connected())
    assert len(chat.posted) == 1 + restarts
    _answer_once(g, ask.mm)
    _answer_once(g, ask.mm)
    assert [e.post.message for e in g.inbox.queued] == [REQUEST] and not server._open_asks()
    g.inbox.queued.clear()
    asyncio.run(g.connected())
    assert not g.inbox.queued


def test_a_restart_after_24_hours_asks_nothing_anew(chat: _Bus) -> None:
    client, _ = _asked(chat)
    at = foreignhold.held_for(AGENT)[MM_POST].at
    foreignhold.update(ENTRY, at=at - foreignentry.HELD_SEC)                     # the hours count from the hold
    _new_process()
    asyncio.run(_judging(client).connected())
    assert len(chat.posted) == 1


class _Process:
    """One of two processes of the same agent alive at once: its own mark, memory and sweep, the store shared."""

    def __init__(self, client: Port, name: str) -> None:
        self.name, self.g = name, _judging(client)
        self.asked: set[str] = set()
        self.whole: dict[str, str] = {}
        self.slots = Slots()
        self.swept: set[str] = set()

    def run(self, monkeypatch: pytest.MonkeyPatch, job: Any) -> Any:
        with monkeypatch.context() as m:
            m.setattr(foreignentry, "_process", self.name)
            m.setattr(foreignentry, "_asked_here", self.asked)
            m.setattr(foreignslot, "slots", self.slots)
            m.setattr(asks, "_whole", self.whole)
            m.setattr(foreignsweep, "_SWEPT", self.swept)
            foreignhold._forget()
            return job()


def test_two_processes_of_one_agent_do_not_close_each_others_asks_in_turn(
        chat: _Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one that starts later takes the ask over, once; the earlier one never takes it back. An answer from the
    console counts in the process that asked last alone, so it is delivered once."""
    _setting()
    client, e = Port(), _request()
    client.memory[MM_POST] = e.post
    a, b = _Process(client, "a"), _Process(client, "b")
    arrival = foreignarrival._Arrival(a.g, e, False, None)
    a.run(monkeypatch, lambda: asyncio.run(foreigngate.arrive(arrival)))
    b.run(monkeypatch, lambda: asyncio.run(b.g.connected()))
    assert len(chat.posted) == 2 and foreignhold.held_for(AGENT)[MM_POST].by == "b"
    for _ in range(3):
        for p in (a, b):
            p.swept.clear()                                                      # even where its sweep runs again
            p.run(monkeypatch, lambda p=p: asyncio.run(p.g.connected()))
            p.run(monkeypatch, lambda p=p: asyncio.run(p.g.rejudge(MM_POST, start=True)))
    assert len(chat.posted) == 2 and foreignhold.held_for(AGENT)[MM_POST].by == "b"
    (seen_by_b,) = b.run(monkeypatch, server._open_asks)
    (seen_by_a,) = a.run(monkeypatch, server._open_asks)
    card = b.run(monkeypatch, lambda: _console(seen_by_b))
    assert _counts(card, seen_by_b) and not _counts(card, seen_by_a)


@pytest.mark.parametrize("theirs", ["n1:x:other", foreignentry.RESERVED])
def test_an_ask_whose_slot_another_process_took_meanwhile_is_closed(
        chat: _Bus, monkeypatch: pytest.MonkeyPatch, theirs: str) -> None:
    """Two processes that start at once: the later one's ask stays, the earlier one closes its own."""
    _setting()
    client, e = Port(), _request()
    client.memory[MM_POST] = e.post
    send, sent = foreignsweep.post_ask, []

    async def taken(*args: Any) -> str:
        assert foreignopenask.clear_ask(ENTRY, foreignentry.RESERVED, wants_ask=True)
        foreignhold.update(ENTRY, ask=theirs, by="other")
        sent.append(await send(*args))
        return sent[-1]
    monkeypatch.setattr(foreignsweep, "post_ask", taken)
    asyncio.run(foreigngate.arrive(foreignarrival._Arrival(_judging(client), e, False, None)))
    kept = foreignhold.held_for(AGENT)[MM_POST]
    assert (kept.ask, kept.by) == (theirs, "other")
    assert not server._open_asks() and (sent[0], "white_check_mark") in client.marked


def test_an_entry_of_a_post_never_edited_takes_no_more_room(chat: _Bus) -> None:
    _asked(chat)
    held = foreignhold.held_for(AGENT)[MM_POST]
    assert "edit_at" not in foreignform._entry_json(held)
    assert foreignform._entry_json(dataclasses.replace(held, edit_at=5))["edit_at"] == 5


def test_an_entry_an_earlier_build_marked_asked_anew_is_read_and_asked_anew() -> None:
    raw = {**foreignform._entry_json(foreignentry.Held(post=MM_POST, root="", channel="c", kind="mention",
                                                       source="person", who="s", anchor="s", home=HOME, agent=AGENT,
                                                       at=int(time.time()), ask="n1:x:1", by="earlier")),
           "reasked": True}
    held = foreignform._held_one(raw)
    assert held is not None and held.reaskable(time.time())
    assert not dataclasses.replace(held, by=foreignentry.this_process()).reaskable(time.time())


def test_only_the_process_that_asked_publishes_the_full_card(chat: _Bus) -> None:
    """Another process of the same session (or its next one) never puts the shortened card over the whole one."""
    _asked(chat)
    bus, _ = _unit_bus()
    sent: list[bytes] = []

    async def publish(_subject: str, body: bytes, **_kw: Any) -> None:
        sent.append(body)
    bus._publish = publish                                                       # type: ignore[method-assign]
    bus.ask_source = lambda: [dataclasses.replace(a, mm="n1:home:7") for a in server._open_asks()]
    whole = dict(asks._whole)
    asks._whole.clear()
    assert asyncio.run(bus.publish_cards()) == 0 and not sent
    asks._whole.update(whole)
    assert asyncio.run(bus.publish_cards()) == 1 and _carries(sent[0])
    assert natsbus.ask_card_bytes_v3(bus.ask_source()[0]) == sent[0]              # the hash an answer must carry


def test_the_text_leaves_the_memory_with_its_ask(chat: _Bus) -> None:
    _, ask = _asked(chat)
    assert list(asks._whole) == [ask.mm]
    asks.resolve(AGENT, ask.mm)
    assert not asks._whole
    context = foreignask.ask_texts(foreignhold.held_for(AGENT)[MM_POST], foreignrecord.Setting(), _request().post)[1]
    for n in range(asks.WHOLE_MAX + 5):
        asks.add(AGENT, f"n1:home:{n}", card={"context": context}, typed={"class": "approach",
                                                                          "scope": asks.FOREIGN_SCOPE})
    assert len(asks._whole) == asks.WHOLE_MAX and f"n1:home:{asks.WHOLE_MAX + 4}" in asks._whole


def test_an_agents_own_ask_is_kept_whole_in_its_file(tmp_path: Path) -> None:
    line = foreignmark.mark_line(foreignmark.with_text(foreignmark.Mark("agent", "a", "h", "n1:h:1"), REQUEST, 0))
    for scope in ("", "a scope"):
        asks.add(AGENT, "n1:home:1", card={"context": f"mine\n{line}"}, typed={"class": "approach", "scope": scope})
        assert asks.card(AGENT, "n1:home:1")["context"] == f"mine\n{line}" and not asks._whole


def test_a_mark_that_does_not_read_is_not_stored_either() -> None:
    assert foreignmark.stored_context(f"why\n{foreignmark.MARK_PREFIX}{MARKER}") == "why"
    assert foreignmark.stored_context("why\nand how") == "why\nand how"


# --- a direct message -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("over", [
    {"kind": "dm"},                                        # a person's DM with a Mattermost id
    {"kind": "dm", "post": "n1:@dm:12"},
    {"kind": "mention", "post": "n1:@dm:12"},              # a DM that names the agent is classified a mention
    {"kind": "mention", "channel": "a-group"},             # a DM or a group message under a Mattermost id
    {"kind": "mention", "channel": ""},                    # not known
], ids=["dm", "nats dm", "nats dm with a mention", "group", "no channel"])
def test_a_private_post_keeps_its_text_off_the_card(chat: _Bus, over: dict[str, str]) -> None:
    e = _request(id=over.get("post", MM_POST), channel_id=over.get("channel", "c"),
                 files=(FileInfo(id="f" * 26),), user_id=STRANGER)
    e.kind = over["kind"]
    _setting()
    client = Port()
    client.memory[e.post.id] = e.post
    a = foreignarrival._Arrival(_gate(client), e, True, None)
    assert asyncio.run(foreigngate.arrive(a)) == foreignarrival.DECIDED
    (ask,) = server._open_asks()
    m = _mark(ask)
    assert (m.text, m.cut, m.files) == ("", False, 0) and not _carries(natsbus.encode_ask_card(ask))
    _new_process()
    asyncio.run(_judging(client).connected())                                    # asked anew after a restart: the same
    (ask,) = server._open_asks()
    assert not _carries(natsbus.encode_ask_card(ask)) and _mark(ask).files == 0


def test_an_inbox_that_does_not_know_its_channels_yet_shows_no_text(chat: _Bus) -> None:
    _setting()
    g, e = _gate(Port()), _request()
    g.inbox.watched_channel_ids = set()
    assert asyncio.run(foreigngate.arrive(foreignarrival._Arrival(g, e, False, None))) == foreignarrival.DECIDED
    assert _mark(server._open_asks()[0]).text == ""


# --- an edit ----------------------------------------------------------------------------------------------------

def _answer_once(g: foreigngate.Gate, ask: str) -> None:
    asyncio.run(g.for_model(ask, OWNER_ID, "two"))


def test_after_an_edit_the_new_ask_shows_the_new_text_and_once_releases_exactly_that(chat: _Bus) -> None:
    client, first = _asked(chat)
    edited = dataclasses.replace(client.memory[MM_POST], message="edited: " + REQUEST,
                                 edit_at=(int(time.time()) + 5) * 1000)
    client.memory[MM_POST] = edited
    g = _judging(client)
    _answer_once(g, first.mm)                                                    # void: it showed the old text
    assert not g.inbox.queued
    (anew,) = server._open_asks()
    assert anew.mm != first.mm and _mark(anew).text == edited.message
    _answer_once(g, anew.mm)
    (released,) = g.inbox.queued
    assert released.post == edited and released.request_ok


def test_an_edit_seen_only_as_it_is_asked_anew_is_what_the_entry_compares(chat: _Bus) -> None:
    """The text shown and the digest come from one read, also where nobody saw the edit before (a restart)."""
    client, _ = _asked(chat)
    edited = dataclasses.replace(client.memory[MM_POST], message="edited: " + REQUEST,
                                 edit_at=(int(time.time()) + 5) * 1000)
    client.memory[MM_POST] = edited
    _new_process()
    g = _judging(client)
    asyncio.run(g.connected())
    (anew,) = server._open_asks()
    assert _mark(anew).text == edited.message
    assert foreignhold.held_for(AGENT)[MM_POST].digest == foreignentry.digest(edited)
    _answer_once(g, anew.mm)
    assert [e.post for e in g.inbox.queued] == [edited]


def test_a_post_that_is_gone_is_asked_about_no_more(chat: _Bus) -> None:
    client, _ = _asked(chat)
    client.memory.clear()
    _new_process()
    asyncio.run(_judging(client).connected())
    assert not server._open_asks() and len(chat.posted) == 1                      # no ask without the post
    assert foreignhold.held_for(AGENT)[MM_POST].gone
