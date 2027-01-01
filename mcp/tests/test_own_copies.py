"""RT-6.63 step 5 after a restart: a bridge's copy by the bot the bridge's record names for the reading agent or
another agent of its owner is read back (#1612), and a request that names the agent by the bridge's bot name is
held back without that record (#1610). With no bot prefix read, a post that may name it by any legal prefix waits
for the prefix, at most one term (RT-6.63 step 4). What is not proven stays hidden.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
import test_copy_after_restart as copies
from test_copy_after_restart import (ALIAS, BOB, BRIDGE_BOT, HELD_COPY, MY_BOT, OWNER_ACCOUNT, PREFIX, SECRET,
                                     SIBLING, SIBLINGS_BOT, STRANGER, STRANGERS_BOT, TASK, Host, copy, mm)
from test_foreign_unattested import _there
from test_mandate import chat  # noqa: F401 — the fixture `chat`

from choirbus import foreignarrival, foreignentry, foreignhold, foreignnames, foreignopenask, foreignrecord, foreignsweep, foreignview, server, tasks
from choirbus.model import Refused
from choirbus.websocket_inbox import ClassifiedEvent

FOREIGN_BOT = "f" * 26  # a Mattermost bot in no record: no agent's, not the bridge's
GHOST, GHOSTS_BOT = "agent-" + "q" * 25, "g" * 26  # a bot record, no presence: its owner is unknown
start, asked, restarted = copies.start, copies.asked, copies.restarted  # the fixtures


async def bot_record(h: Host, agent: str, bot: str | None, *, left: int = 600) -> None:
    """The bridge's record of `agent`'s bot, `bot` None: it has none; `left` below 0: stale."""
    at = time.time()  # the record's place in the stream: after the one begin() wrote
    now = int(at)
    named = bot is not None
    await h.p.presence(f"bot.{agent}.v1", {"v": 1, "agent": agent, "bot": bot, "iat": now, "exp": now + left,
                                           "username": PREFIX + agent if named else None,
                                           "owner_account": OWNER_ACCOUNT if named else None}, at)


async def read(h: Host, post: str) -> str:
    """The post by list_recent and by get_thread, which agree."""
    got = await h.recent(post)
    assert got == await h.thread(post)
    return got


# --- #1612: the owner's own copies --------------------------------------------------------------------------------

@pytest.mark.parametrize("bot", [MY_BOT, SIBLINGS_BOT], ids=["the agent's own", "another of its owner's"])
async def test_a_copy_by_an_own_bot_is_read_back(restarted: Any, bot: str) -> None:
    h = await restarted(copy(7, user=bot), record=())
    assert await read(h, mm(7)) == TASK


@pytest.mark.parametrize("bot", [STRANGERS_BOT, BRIDGE_BOT, FOREIGN_BOT, GHOSTS_BOT],
                         ids=["a stranger's", "the bridge's", "an unknown bot", "an unknown owner"])
async def test_a_copy_not_proven_own_stays_hidden(restarted: Any, bot: str) -> None:
    h = await restarted(copy(7, user=bot), record=())
    await bot_record(h, GHOST, GHOSTS_BOT)
    assert await read(h, mm(7)) == HELD_COPY


@pytest.mark.parametrize("changed", [{"edit_at": 5}, {"from_webhook": True}], ids=["edited", "a webhook"])
async def test_an_own_bot_s_copy_changed_or_by_a_webhook_stays_hidden(restarted: Any, changed: dict[str, Any]) -> None:
    raw = copy(7, user=SIBLINGS_BOT)
    raw["props"] |= {"from_webhook": "true"} if "from_webhook" in changed else {}
    h = await restarted(raw | changed, record=())
    assert await read(h, mm(7)) == HELD_COPY


async def test_a_stale_bot_record_serves_reading_alone(restarted: Any) -> None:
    h = await restarted(copy(7, user=SIBLINGS_BOT), record=())
    await bot_record(h, SIBLING, SIBLINGS_BOT, left=-60)
    assert await read(h, mm(7)) == TASK
    assert h.events() == [] and h.posted == [] and await h.wake() == (False, "")
    assert mm(7) not in str(await h.tasks())


async def test_a_record_that_says_no_bot_cancels_the_proof(restarted: Any) -> None:
    h = await restarted(copy(7, user=SIBLINGS_BOT), record=())
    await bot_record(h, SIBLING, None)
    assert await read(h, mm(7)) == HELD_COPY


async def test_own_copies_in_an_own_thread_are_read_back(restarted: Any) -> None:
    h = await restarted(copy(1, user=MY_BOT), copy(2, user=SIBLINGS_BOT, root_id=mm(1)), record=())
    assert await h.thread(mm(1)) == TASK == await h.thread(mm(2), mm(1))


# --- #1642: the sender the bridge names in its history answer (ADR-046, RT-6.42 step 11) --------------------------

def said_by(sender: str, *posts: int) -> Any:
    """The answer's `copies` naming `sender` ("me": the reading agent) for the copies of `posts`."""
    return lambda p: {k: v for n in posts for k, v in copies.word(n, p.me if sender == "me" else sender).items()}


@pytest.mark.parametrize("sender", ["me", SIBLING], ids=["the agent's own", "another of its owner's"])
async def test_after_a_restart_a_copy_under_the_shared_bot_is_read_back_by_the_named_sender(
        restarted: Any, sender: str) -> None:
    """#1642: an agent without a bot of its own. The bridge copies its posts under the shared bot, which no
    record names; the history answer names the sender, and `list_recent` and `get_thread` read the copy back.
    Reading only: it wakes nobody and is no task."""
    h = await restarted(copy(7, user=BRIDGE_BOT), record=(), said=said_by(sender, 7))
    assert await read(h, mm(7)) == TASK
    assert h.events() == [] and h.posted == [] and await h.wake() == (False, "")
    assert mm(7) not in str(await h.tasks())
    await other_passes(h)


WORDS = {
    "no word": {},
    "an empty sender": {mm(7): {"of": "n1:home:7", "sender": ""}},
    "a stranger": {mm(7): {"of": "n1:home:7", "sender": STRANGER, "at": 5}},
    "an agent of an unknown owner": {mm(7): {"of": "n1:home:7", "sender": GHOST, "at": 5}},
    "another post named": {mm(8): {"of": "n1:home:7", "sender": SIBLING, "at": 5}},
}


@pytest.mark.parametrize("said", [None, *WORDS.values()], ids=["an older bridge", *WORDS])
async def test_a_copy_under_the_shared_bot_without_the_bridge_s_word_for_an_own_sender_stays_hidden(
        restarted: Any, said: dict[str, Any] | None) -> None:
    h = await restarted(copy(7, user=BRIDGE_BOT), record=(), said=said)
    assert await read(h, mm(7)) == HELD_COPY


@pytest.mark.parametrize("changed", [{"edit_at": 5}, {"from_webhook": True}], ids=["edited", "a webhook"])
async def test_a_named_copy_changed_or_by_a_webhook_stays_hidden(restarted: Any, changed: dict[str, Any]) -> None:
    raw = copy(7, user=BRIDGE_BOT)
    raw["props"] |= {"from_webhook": "true"} if "from_webhook" in changed else {}
    h = await restarted(raw | changed, record=(), said=said_by(SIBLING, 7))
    assert await read(h, mm(7)) == HELD_COPY


async def test_named_copies_in_an_own_thread_are_read_back(restarted: Any) -> None:
    """The agent's own later replies under the shared bot, in its own thread (the gap #1612 left)."""
    h = await restarted(copy(1, user=BRIDGE_BOT), copy(2, user=BRIDGE_BOT, root_id=mm(1)), record=(),
                        said=said_by("me", 1, 2))
    assert await h.thread(mm(1)) == TASK == await h.thread(mm(2), mm(1))


async def test_a_note_line_reads_as_the_bridge_s_and_is_never_read_back(restarted: Any) -> None:
    """ADR-046: a note line the bridge named stays held where it was, said to be the bridge's; a word that
    names no note leaves it by an author the host cannot name."""
    note = copy(7, user=BRIDGE_BOT)
    h = await restarted(note, record=(), said={}, notes={mm(7): "n1:home:7"})
    assert await read(h, mm(7)) == "held back, from " + foreignview.NOTE_WHO
    assert h.events() == [] and await h.wake() == (False, "") and mm(7) not in str(await h.tasks())


@pytest.mark.parametrize("sender", ["me", SIBLING], ids=["the agent's own", "another of its owner's"])
@pytest.mark.parametrize("says_none", [False, True], ids=["no bot record", "records that say no bot"])
async def test_an_agent_without_a_bot_of_its_own_reads_back_with_and_without_bot_records(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, says_none: bool, sender: str) -> None:
    """#1612: neither the reading agent nor the other of its owner has a bot: the bridge has no record of one, or
    records that say there is none. The bridge's word alone reads the thread back, by `list_recent` and
    `get_thread`."""
    async def records(p: Any, now: float, alias: bool) -> None:
        await copies._own_record(p, now, alias)
        await p.attested(now, SIBLING, copies.ME)
        await p.presence("bridge.home.v1", {"v": 1, "home": "home", "people": True, "iat": int(now),
                                            "exp": int(now) + 180, "bot_prefix": PREFIX, "pieces": [5, 6]}, now)
        for agent in (p.me, SIBLING) if says_none else ():
            await bot_record(SimpleNamespace(p=p), agent, None)  # type: ignore[arg-type]
    monkeypatch.setattr(copies, "_records", records)
    h = await restarted(copy(1, user=BRIDGE_BOT), copy(2, user=BRIDGE_BOT, root_id=mm(1)), record=(),
                        said=said_by(sender, 1, 2))
    assert await read(h, mm(1)) == TASK
    assert await h.thread(mm(2), mm(1)) == TASK == await h.recent(mm(2))
    assert h.p.bus.bot_record(h.p.me) is None or h.p.bus.bot_record(h.p.me).bot is None


FILE = "f" * 26  # the copy's file


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """get_file's fetches: a file not held is asked of the bridge, which is not there."""
    asked_for: list[str] = []

    async def fetch(_client: Any, file_id: str, **_kw: Any) -> Any:
        asked_for.append(file_id)
        raise Refused("no bridge here")
    monkeypatch.setattr(server.files, "fetch", fetch)
    return asked_for


async def file_refused(h: Host) -> bool:
    """get_file refuses the copy's file as a held post's (RT-6.63 step 5)."""
    return "held back from you" in str((await server.get_file(FILE))[0])


async def other_passes(h: Host) -> None:
    """The passes that go by hidden(): the unread count (/v1/wake), coordinator("tasks"), and shown() as the
    stall check and /v1/posts call it; the copy is none of theirs."""
    client = h.p.inbox.client
    assert await h.wake() == (False, "") and mm(7) not in str(await h.tasks())
    page = await foreignview.shown(client, await client.posts_after(tasks.since_ms()), h.p.me)
    assert [p.message for p in page if p.id == mm(7)] == [HELD_COPY]


@pytest.mark.parametrize("bot", [MY_BOT, SIBLINGS_BOT], ids=["the agent's own", "another of its owner's"])
async def test_an_own_copy_s_file_stays_free_after_the_other_passes(restarted: Any, fetched: list[str], bot: str) -> None:
    """RT-6.63 step 5 (#1612): read back, its file can be fetched; a pass for the unread count, the tasks or the
    stall check keeps the post hidden there and does not take the file back."""
    h = await restarted(copy(7, user=bot, file_ids=[FILE]), record=())
    assert await read(h, mm(7)) == TASK and not await file_refused(h)
    await other_passes(h)
    assert not await file_refused(h) and fetched == [FILE, FILE]
    assert await read(h, mm(7)) == TASK and not await file_refused(h)


@pytest.mark.parametrize("bot", [STRANGERS_BOT, BRIDGE_BOT, FOREIGN_BOT], ids=["a stranger's", "the bridge's", "an unknown bot"])
async def test_a_copy_s_file_not_proven_own_is_refused_on_every_pass(restarted: Any, fetched: list[str], bot: str) -> None:
    """RT-6.63 step 5: the same order for a copy not proven own; its file is refused throughout."""
    h = await restarted(copy(7, user=bot, file_ids=[FILE]), record=())
    assert await read(h, mm(7)) == HELD_COPY and await file_refused(h)
    await other_passes(h)
    assert await file_refused(h)
    assert await read(h, mm(7)) == HELD_COPY and await file_refused(h) and fetched == []


async def test_an_own_copy_s_file_is_free_before_it_is_read_and_held_once_edited(restarted: Any, fetched: list[str]) -> None:
    """RT-6.63 step 5: the other passes alone do not refuse a proven own copy's file; the proof gone (the copy
    edited), every pass refuses it again."""
    h = await restarted(copy(7, user=MY_BOT, file_ids=[FILE]), record=())
    await other_passes(h)
    assert not await file_refused(h)
    h.history[0]["edit_at"] = 5
    await other_passes(h)
    assert await file_refused(h) and await read(h, mm(7)) == HELD_COPY and await file_refused(h)


# --- #1610: named by the bridge's bot name, no bot record -----------------------------------------------------------

async def handed(h: Host, post: str, *, held: bool = True) -> dict[str, Any]:
    """What the inbox hands on of `post`, waited for and then given time to settle, so a second event of it shows;
    `held` False: only once it is no longer held back."""
    def there() -> bool:
        return any(e.post.id == post and (held or not e.held_back) for e in h.events())
    await _there(there, f"{post} handed on" + ("" if held else ", no longer held back"),
                 lambda: [(e.post.id, e.held_back) for e in h.events()])
    [item] = [i for i in await h.items() if i["post"]["id"] == post and (held or not i.get("held_back"))]
    return item


async def says(h: Host, text: str) -> tuple[dict[str, Any], str]:
    """A stranger's post live over NATS: what the inbox hands on of it and what the agent reads."""
    post = await h.remembers(STRANGER, 9, f"{text} {SECRET}")
    item = await handed(h, post)
    return item, await h.recent(post)


@pytest.mark.parametrize("named", ["alias", "nats name"])
async def test_the_bot_name_of_the_known_prefix_is_held_without_a_record(restarted: Any, named: str) -> None:
    h = await restarted(record=())
    await bot_record(h, h.p.me, None)
    item, text = await says(h, f"@{PREFIX}{ALIAS if named == 'alias' else h.p.me}")
    assert item["held_back"] and SECRET not in text + item["post"]["message"]


async def test_the_bot_name_of_the_known_prefix_is_a_mention_without_a_record(restarted: Any) -> None:
    h = await restarted()
    await bot_record(h, h.p.me, None)
    item, text = await says(h, f"@{PREFIX}{ALIAS}")
    assert item["kind"] == "mention" and await server._push_addressed(item) and SECRET in text


async def test_another_prefix_names_nobody_while_the_prefix_is_known(restarted: Any) -> None:
    h = await restarted(record=())
    item, text = await says(h, f"@zz-{ALIAS}")
    assert not item.get("held_back") and SECRET in text


@pytest.fixture(autouse=True)
def no_prefix_term() -> None:
    """Each test starts with no term running for a prefix not read (foreignnames keeps it per process)."""
    foreignnames._NO_PREFIX.clear()
    foreignnames._HELD_BY_TAIL.clear()
    foreignview.reset()


async def no_prefix(restarted: Any, record: tuple[str, ...] | None = (), *, past_the_term: bool = False,
                    monkeypatch: pytest.MonkeyPatch | None = None) -> Host:
    """A process that read no bridge's bot prefix; `past_the_term`: the 15 minutes for it are over."""
    h = await restarted(record=record)
    h.p.bus._bridge_prefix.clear()
    if past_the_term:
        assert monkeypatch is not None
        monkeypatch.setattr(foreignrecord, "WAIT_SEC", 0)
    return h


async def waits(h: Host, text: str) -> str:
    """A stranger's post that waits: not handed on, not readable, nobody asked."""
    post = await h.remembers(STRANGER, 9, f"{text} {SECRET}")
    await _there(lambda: (kept := foreignhold.held_for(h.p.me).get(post)) and kept.later, f"{post} kept to be judged later",
                 lambda: foreignhold.held_for(h.p.me))
    assert [i for i in await h.items() if i["post"]["id"] == post] == [] and SECRET not in await h.recent(post)
    assert foreignhold.held_for(h.p.me)[post].later
    return post


async def prefix_read(h: Host, post: str) -> tuple[dict[str, Any], str]:
    """The bridge's signal names its prefix; the waiting post is judged again on its timer (RETRY_SEC)."""
    h.p.bus._bridge_prefix["home"] = PREFIX
    item = await handed(h, post)
    return item, await h.recent(post)


async def test_with_no_prefix_known_the_tail_holds_the_post_back(
        restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Past the term (RT-6.63 step 4); within it the post waits (the tests below)."""
    h = await no_prefix(restarted, past_the_term=True, monkeypatch=monkeypatch)
    item, text = await says(h, f"@zz-{ALIAS}.")
    assert item["held_back"] and SECRET not in text + item["post"]["message"]


@pytest.mark.parametrize("record", [None, (BOB,)], ids=["as today", "a request ok"])
async def test_the_tail_alone_wakes_nobody(restarted: Any, monkeypatch: pytest.MonkeyPatch,
                                           record: tuple[str, ...] | None) -> None:
    """Past the term a request ok goes on without a wake; within it it waits for the prefix (below)."""
    h = await no_prefix(restarted, record, past_the_term=True, monkeypatch=monkeypatch)
    item, text = await says(h, f"@zz-{ALIAS}")
    assert item["kind"] != "mention" and not await server._push_addressed(item) and SECRET in text
    assert bool(item.get("request_ok")) is (record is not None)


# --- RT-6.63 step 4: no bot prefix read, the post waits for it, at most one term ------------------------------------

@pytest.mark.parametrize("record", [(), (BOB,)], ids=["a stranger", "a request ok"])
async def test_with_no_prefix_known_the_tail_waits_for_the_signal(
        restarted: Any, asked: list[str], record: tuple[str, ...]) -> None:
    h = await no_prefix(restarted, record)
    await waits(h, f"@zz-{ALIAS}")
    assert asked == [] and await h.wake() == (False, "")


@pytest.mark.parametrize("record", [(), (BOB,)], ids=["a stranger", "a request ok"])
async def test_a_waiting_tail_is_a_mention_once_its_prefix_is_read(
        restarted: Any, asked: list[str], record: tuple[str, ...]) -> None:
    h = await no_prefix(restarted, record)
    item, text = await prefix_read(h, await waits(h, f"@{PREFIX}{ALIAS}"))
    if record:
        assert item["kind"] == "mention" and item["request_ok"] and await server._push_addressed(item)
        assert SECRET in text
    else:
        await _there(lambda: asked, "the ask to the owner")
        assert item["held_back"] and SECRET not in text + item["post"]["message"] and len(asked) == 1
        assert foreignhold.held_for(h.p.me)[item["post"]["id"]].kind == "mention"
    assert foreignnames._NO_PREFIX == {}


async def test_a_waiting_tail_of_another_prefix_goes_on_once_the_prefix_is_read(
        restarted: Any, asked: list[str]) -> None:
    h = await no_prefix(restarted)
    item, text = await prefix_read(h, await waits(h, f"@zz-{ALIAS}"))
    assert not item.get("held_back") and not item.get("request_ok") and item["kind"] != "mention"
    assert SECRET in text and asked == [] and not await server._push_addressed(item)


async def test_past_the_term_the_tail_is_held_and_wakes_nobody(
        restarted: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    h = await no_prefix(restarted)
    post = await waits(h, f"@zz-{ALIAS}")
    monkeypatch.setattr(foreignrecord, "WAIT_SEC", 0)
    item = await handed(h, post)
    await _there(lambda: asked, "the ask to the owner")
    assert item["held_back"] and item["kind"] != "mention" and not await server._push_addressed(item)
    assert SECRET not in await h.recent(post) + item["post"]["message"] and len(asked) == 1


@pytest.mark.parametrize("prefix", ["cb_", "cb.", "bot"])
async def test_a_prefix_without_a_hyphen_is_held_while_no_prefix_is_known(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, prefix: str) -> None:
    """Any prefix a bridge may have (natsbus.BOT_PREFIX_RE): the text is not readable while it waits, nor past
    the term; by get_thread as by list_recent."""
    h = await no_prefix(restarted)
    post = await waits(h, f"@{prefix}{ALIAS}")
    assert SECRET not in await h.thread(post)
    monkeypatch.setattr(foreignrecord, "WAIT_SEC", 0)
    item = await handed(h, post)
    assert item["held_back"] and SECRET not in await read(h, post) + item["post"]["message"]


@pytest.mark.parametrize("text", [f"@{ALIAS}x", f"@zz-{ALIAS}-two", f"@zz-{ALIAS}9", "@9" + ALIAS],
                         ids=["a longer name", "a hyphen after it", "a digit after it", "no legal prefix"])
async def test_a_handle_that_is_not_a_prefix_and_the_name_does_not_wait(restarted: Any, text: str) -> None:
    h = await no_prefix(restarted)
    item, read_back = await says(h, text)
    assert not item.get("held_back") and SECRET in read_back and foreignhold.held_for(h.p.me) == {}


async def test_what_the_setting_lets_through_as_today_does_not_wait(restarted: Any, asked: list[str]) -> None:
    """No record: today's rule, with no wait, also with no prefix known (RT-6.63 step 4)."""
    h = await no_prefix(restarted, None)
    item, text = await says(h, f"@zz-{ALIAS}")
    assert not item.get("held_back") and SECRET in text and asked == []
    assert foreignhold.held_for(h.p.me) == {} and foreignnames._NO_PREFIX == {}


async def test_a_verdict_as_today_does_not_wait_for_the_prefix(restarted: Any) -> None:
    """The setting in force says "as today" of the post (this host's owner not read): it goes on, as for a name
    not read (foreignnames.unsure)."""
    h = await no_prefix(restarted)
    post = SimpleNamespace(id="n1:home:9", message=f"@zz-{ALIAS} {SECRET}")
    arrival: Any = SimpleNamespace(client=h.p.inbox.client, me=h.p.me, mine=False, gate=h.p.inbox._foreign,
                                   event=SimpleNamespace(kind="watched_channel", post=post))
    today, held = foreignarrival._Verdict(foreignrecord.AS_TODAY), foreignarrival._Verdict("hold")
    assert foreignnames.tail(arrival, today) is today
    assert foreignnames.tail(arrival, held).got == foreignarrival.LATER


@pytest.mark.parametrize("named", ["its prefix", "another prefix"])
async def test_a_tail_held_past_the_term_is_judged_by_a_prefix_read_later(
        restarted: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch, named: str) -> None:
    """Held past the term, then the bridge's signal comes: another prefix names nobody and the post is freed; its
    own prefix keeps it held, and the owner's "Once" hands it over as a mention that wakes (RT-6.63 steps 4, 7)."""
    h = await no_prefix(restarted, past_the_term=True, monkeypatch=monkeypatch)
    item, _ = await says(h, f"@{PREFIX if named == 'its prefix' else 'zz-'}{ALIAS}")
    post = item["post"]["id"]
    await _there(lambda: asked, "the ask to the owner")
    assert item["held_back"] and item["kind"] != "mention" and len(asked) == 1
    h.p.bus._bridge_prefix["home"] = PREFIX
    if named == "another prefix":
        freed = await handed(h, post, held=False)
        assert SECRET in await h.recent(post) and freed["kind"] != "mention" and not freed.get("request_ok")
        return
    gate = h.p.inbox._foreign  # judged again by the prefix, and that is over: only then does "still held" say something
    await _there(lambda: h.p.me not in foreignnames._HELD_BY_TAIL and not gate._tasks, f"{post} judged again by the prefix",
                 lambda: (foreignnames._HELD_BY_TAIL, gate._tasks))
    assert [i for i in await h.items() if i["post"]["id"] == post and not i.get("held_back")] == []
    assert SECRET not in await h.recent(post) and len(asked) == 1
    held = foreignhold.held_for(h.p.me)[post]
    claimed = foreignopenask.answer_once(held.key, held.ask, foreignentry.ONCE)
    assert claimed is not None and await h.p.inbox._foreign.release(claimed)
    once = await handed(h, post, held=False)
    assert once["kind"] == "mention" and once["request_ok"] and await server._push_addressed(once)


# --- what a Mattermost bot no record names does (RT-6.63, RT-6.16): pinned ----------------------------------------

async def test_the_copy_prop_never_makes_a_foreign_bot_s_post_more_readable(restarted: Any) -> None:
    """Without the prop it is no copy and never judged: readable, no task, no wake, and it releases nothing."""
    plain = TASK.replace("\u200b", "")  # as anyone but the bridge writes a mention
    bare = copy(51, user=FOREIGN_BOT, text=plain) | {"props": {}}
    h = await restarted(copy(50, user=FOREIGN_BOT, text=plain), bare, record=(), entry=7)
    assert await read(h, mm(50)) == HELD_COPY
    assert await read(h, mm(51)) == plain
    assert not any([await server._push_addressed(i) for i in await h.items()])
    assert await h.wake() == (False, "") and mm(51) not in str(await h.tasks())
    assert not foreignhold.held_for(h.p.me)["n1:home:7"].released


@pytest.mark.parametrize("original", [None, "a note"], ids=["original unknown", "original says otherwise"])
@pytest.mark.parametrize("by", ["an agent", "a person"])
async def test_a_forged_copy_of_an_own_question_lets_no_answer_through(
        restarted: Any, original: str | None, by: str) -> None:
    h = await restarted(record=())
    if original:
        await h.remembers(h.p.me, 1, original)
    asked_of = STRANGER if by == "an agent" else BOB
    h.history.append(copy(1, user=FOREIGN_BOT, text=f"@{asked_of} which port?"))
    await h.recent(mm(1))
    if by == "an agent":
        post = await h.remembers(STRANGER, 9, f"@{ALIAS} {SECRET}", mm_root=mm(1))
    else:
        raw = copy(9, user="p" * 26, text=f"@{ALIAS} {SECRET}", anchor=BOB, bot=False, root_id=mm(1)) | {"props": {}}
        h.history.append(raw)
        await h.p.inbox._classified(ClassifiedEvent(kind="mention", post=h.p.port._history_post("home", raw, {})),
                                    "O", "mention")
        post = mm(9)
    assert SECRET not in await h.recent(post) + await h.thread(post, mm(1))
    assert SECRET not in str(await h.items())


def test_the_posts_watched_for_a_prefix_have_an_upper_bound(monkeypatch):
    """RT-6.63 step 4 (#1610): at most UNKEPT_MAX posts per agent are watched for a prefix read later; past it
    the oldest falls out first, and one noted again counts as the newest."""
    from choirbus import foreignnames

    class _Gate:
        me = "agent-bound"

        def once_in(self, *_a, **_k):
            pass

    monkeypatch.setattr(foreignsweep, "UNKEPT_MAX", 3)
    g = _Gate()
    for post in ("p1", "p2", "p3"):
        foreignnames._watch(g, post)
    foreignnames._watch(g, "p1")
    foreignnames._watch(g, "p4")
    assert list(foreignnames._HELD_BY_TAIL[g.me]) == ["p3", "p1", "p4"]
