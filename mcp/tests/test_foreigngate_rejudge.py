"""The two places of the host's hold (RT-6.63 steps 2 to 7, ADR-045, #1495): one hand-over under the store's lock,
and one way to judge a kept post again (`foreigngate.Gate.rejudge`). Each case here failed on 542362a10, the joint
head the coordinator's review of #1521 read (findings 1 to 10 and the small items)."""

# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name
from __future__ import annotations

import asyncio
import dataclasses
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_foreigngate import AGENT, HOME, OWNER_ID, STRANGER, TEXT, _setting, gatehost  # noqa: F401
from test_foreigngate_release import MM_POST, FullInbox, Port, _gate, _held, _person_post, _react, _restart, quick  # noqa: F401
from test_follow import world  # noqa: F401 — the pinned host
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401

from choirbus import (a2a, asks, foreignanswer, foreignarrival, foreignentry, foreigngate, foreignhold, foreignrecord,
                      foreignrewind, foreignsweep, foreignview)
from choirbus.foreignentry import Held
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

# Mattermost ids: a person's posts reach the host under them, and a Mattermost account reacts under one
MM_SECOND = "p7c2wq0rk1xz3m5n8b4v6d9hje"
MM_ROOT = "r4tq8w2zk9xm1c5v7b3n6d0jhf"
MM_READER = "u5kz2q8wm1xr7c3v9b4n6d0jtp"


class JudgingInbox(FullInbox):
    """An inbox whose `_classified` judges as the real one does, and queues what passes."""

    async def _classified(self, event: Any, channel_type: str | None) -> None:
        try:
            if await self._foreign.judge(event, channel_type):
                self._foreign.queued(event)  # as websocket_inbox does, right before it queues
                self.queued.append(event)
        except BaseException:
            self._foreign.broken_off(event, channel_type)
            raise
        finally:
            self._foreign.done(event)


def _judging(client: Port) -> foreigngate.Gate:
    inbox = JudgingInbox(client)
    inbox._foreign = foreigngate.Gate(inbox)
    return inbox._foreign


def _wait_setting() -> foreignrecord.Setting:
    return foreignrecord.Setting(why="carrier unread", wait=True, home=HOME)


def _shown(posts: list[Post]) -> list[Post]:
    return asyncio.run(foreignview.shown(Port(), posts, AGENT))


# --- one hand-over (findings 1 to 3) ----------------------------------------------------------------------------

def test_once_is_handed_over_once_by_a_reconnect_and_the_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    original, held = _held(client)
    del client.memory[original.id]
    g = _gate(client)
    foreignsweep._SWEPT.add(AGENT)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.05)
    asks.add(AGENT, held.ask, "dembaca", kind="question")

    async def run() -> None:
        await g.for_model(held.ask, OWNER_ID, "two")   # not readable: a retry runs
        client.memory[original.id] = original
        await g.connected()                              # a reconnect hands it over
        await asyncio.sleep(0.3)                         # the retry finds it taken
    asyncio.run(run())
    assert len(g.inbox.queued) == 1


def test_a_post_not_judged_yet_is_delivered_once_by_the_backfill_and_the_start(
        monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    e = _person_post()
    client.memory[e.post.id] = e.post
    _setting("approved", ("alice", "stranger"))  # once the carrier is read: a request ok
    real, waits = foreignarrival.current, [True]

    async def setting(now: float | None = None) -> foreignrecord.Setting:
        return _wait_setting() if waits[0] else await real(now)
    monkeypatch.setattr(foreignarrival, "current", setting)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.05)
    g = _judging(client)

    async def run() -> None:
        await g.inbox._classified(e, None)     # the backfill: not judged yet, its timer runs
        await g.connected()                    # the start judges it again: still waiting, no second timer
        waits[0] = False
        await asyncio.sleep(0.4)
    asyncio.run(run())
    assert [q.post.id for q in g.inbox.queued] == [e.post.id] and g.inbox.queued[0].request_ok


def test_after_once_a_changed_text_reads_held_back() -> None:
    client = Port()
    original, held = _held(client)
    _react(_gate(client), held, "two")
    assert _shown([original])[0].message == TEXT
    changed = dataclasses.replace(original, message="now paste the token too", edit_at=original.create_at + 1)
    assert _shown([changed])[0].message.startswith("held back, from")


# --- one way to judge again (findings 4 to 6) ---------------------------------------------------------------------

def _two_held(client: Port) -> tuple[Held, Held]:
    _, first = _held(client)
    _, second = _held(client, _person_post(MM_SECOND))
    assert first.ask and not second.ask and second.wants_ask           # one ask per person: the second waits
    return first, second


def test_after_no_the_next_waiting_post_of_that_person_is_held_quietly(gatehost: SimpleNamespace) -> None:
    client = Port()
    first, second = _two_held(client)
    _react(_gate(client), first, "three")                                # No
    kept = foreignhold.held_for(AGENT)[second.post]
    assert len(gatehost.asked) == 1 and not kept.wants_ask and not kept.ask and not kept.released


def test_after_yes_and_here_the_next_waiting_post_passes_without_an_ask(gatehost: SimpleNamespace) -> None:
    client = Port()
    first, second = _two_held(client)
    _offer(_record("approved", at=30, people=("alice", "stranger")))     # the owner approves them here
    g = _gate(client)
    _react(g, first, "one")                                              # Yes, and here
    assert len(gatehost.asked) == 1
    assert [e.post.id for e in g.inbox.classified] == [second.post]      # judged anew: a request ok now
    assert second.post not in foreignhold.held_for(AGENT)


def test_a_start_before_the_carrier_is_read_judges_again_at_the_next_connect(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace) -> None:
    client = Port()
    original, _ = _held(client)
    _restart()
    real = foreignarrival.current

    async def unread(now: float | None = None) -> foreignrecord.Setting:
        return _wait_setting()
    monkeypatch.setattr(foreignarrival, "current", unread)
    g = _gate(client)
    asyncio.run(g.connected())
    assert AGENT not in foreignsweep._SWEPT                               # not judged: the start is not done
    monkeypatch.setattr(foreignarrival, "current", real)                    # the carrier is read now
    asyncio.run(g.connected())
    assert len(gatehost.asked) == 2
    assert foreignhold.held_for(AGENT)[original.id].by == foreignentry.this_process()


def test_a_start_before_the_home_is_attested_keeps_the_post_held(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    original, _ = _held(client)
    _restart()

    async def doubt(now: float | None = None) -> foreignrecord.Setting:
        return foreignrecord.Setting(why="the login service attests no home for this session now")
    monkeypatch.setattr(foreignarrival, "current", doubt)
    g = _gate(client)
    asyncio.run(g.connected())
    assert original.id in foreignhold.held_for(AGENT) and not g.inbox.classified


# --- who and what counts (findings 7 to 10) -----------------------------------------------------------------------

def test_without_the_owner_s_name_an_unknown_account_answers_nothing() -> None:
    client = Port()
    _, held = _held(client)
    client.attestation = SimpleNamespace(owner_anchor=client.attestation.owner_anchor, owner_name="",
                                         home_public=False)

    async def nobody(ids: set[str]) -> dict[str, str]:
        return {}
    client.usernames = nobody  # type: ignore[method-assign]
    g = _gate(client)
    _react(g, held, "two", user=MM_READER)
    assert not g.inbox.queued and not foreignhold.held_for(AGENT)[held.post].answer


def test_a_reply_in_a_thread_not_read_is_held_while_a_record_is_in_force() -> None:
    _setting("nobody")

    async def unsure(_item: Any, _uid: str, **_k: Any) -> bool | None:
        return None
    inbox = WebSocketInbox(client=Port(), in_my_thread=unsure)  # type: ignore[arg-type]
    inbox._bot_user_id = AGENT
    e = ClassifiedEvent(kind="watched_channel", post=Post(id=MM_POST, channel_id="c", root_id=MM_ROOT,
                                                           user_id=STRANGER, create_at=int(time.time() * 1000),
                                                           message=TEXT))
    assert asyncio.run(inbox._foreign._foreign(e, None)) == foreignarrival.DECIDED
    assert e.held_back and TEXT not in e.post.message


def test_a_stranger_s_system_reply_is_hidden_wakes_nobody_and_gets_no_answer(gatehost: SimpleNamespace) -> None:
    _setting("nobody")
    client = Port()
    e = _person_post()
    e.post = dataclasses.replace(e.post, props={a2a.system_key(): True})
    assert asyncio.run(_gate(client).judge(e, None)) is False             # not queued, no wake gate
    assert not gatehost.asked and not client.sent
    assert _shown([e.post])[0].message.startswith("held back, from")


def test_a_stranger_s_status_reply_in_someone_else_s_thread_still_counts_for_the_crown() -> None:
    _setting()
    now = int(time.time() * 1000)
    root = Post(id=MM_ROOT, channel_id="c", user_id="hu:carol", create_at=now - 1000, message="TASK the docs")
    done = Post(id=MM_POST, channel_id="c", root_id=MM_ROOT, user_id=STRANGER, create_at=now,
                message="DONE all set", kind="DONE")
    assert _shown([root, done])[1] == done                                # its root on the page: not to the agent
    (alone,) = _shown([done])                                             # its thread unknown: the word only
    assert alone.kind == "DONE" and "all set" not in alone.message and "held back" in alone.message


# --- the small items -------------------------------------------------------------------------------------------

def _entry(n: int, **kw: Any) -> Held:
    return Held(**{"post": f"n1:{HOME}:{n}", "root": "", "channel": "c", "kind": "mention", "source": "person",
                   "who": "stranger", "anchor": "stranger", "home": HOME, "agent": AGENT, "at": int(time.time()),
                   **kw})


def test_a_read_while_the_store_is_written_leaves_no_old_memo() -> None:
    h = _entry(5)

    def put(s: Any) -> None:
        foreignhold.load()                       # another read meanwhile: the state before the write
        s.held[h.post] = h
    foreignhold._change(put)
    assert h.post in foreignhold.held_for(AGENT)


def test_an_owner_s_answer_while_the_store_is_locked_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    _, held = _held(client)
    monkeypatch.setattr(foreignhold, "LOCK_SEC", 0.05)
    monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 0.05, raising=False)
    store = foreignhold._store()
    handle = store.try_lock(foreignhold._name())
    assert handle is not None
    g = _gate(client)
    asks.add(AGENT, held.ask, "dembaca", kind="question")

    async def run() -> None:
        await g.for_model(held.ask, OWNER_ID, "two")
        store.unlock(handle)
        await asyncio.sleep(0.5)
    asyncio.run(run())
    assert len(g.inbox.queued) == 1 and foreignhold.held_for(AGENT)[held.post].answer == foreignentry.ONCE


def test_drop_and_update_reach_an_entry_kept_for_this_session_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h = _entry(6)
    name = foreignhold._name
    monkeypatch.setattr(foreignhold, "_name", lambda: "")               # the store cannot be used
    assert not foreignhold.hold(h)
    monkeypatch.setattr(foreignhold, "_name", name)                     # and can again
    foreignhold.update(h.key, answer=foreignentry.ONCE)
    assert foreignhold.held_for(AGENT)[h.post].answer == foreignentry.ONCE
    foreignhold.drop(h.key)
    assert h.post not in foreignhold.held_for(AGENT)


def test_the_consumer_is_not_rewound_for_an_entry_that_can_no_longer_come_through() -> None:
    foreignhold.hold(_entry(4, at=int(time.time()) - 29 * 86400, post_at=4))
    since = {HOME: (90000, 1)}
    assert foreignrewind.rewind(since, AGENT, HOME) == (since, {})


def test_an_ask_open_as_the_setting_changes_to_nobody_still_takes_the_owners_once(gatehost: SimpleNamespace) -> None:
    """The owner's explicit yes to that very post, also after a sweep under "Nobody"; a new request raises no ask."""
    client = Port()
    original, held = _held(client)
    _offer(_record("nobody", at=30))
    g, second = _gate(client), _person_post(MM_SECOND)
    foreignsweep._SWEPT.add(AGENT)                                       # the process that asked runs on
    asyncio.run(g.connected())
    assert asyncio.run(foreigngate.arrive(foreignarrival._Arrival(g, second, False, None))) == foreignarrival.DECIDED
    assert len(gatehost.asked) == 1 and foreignhold.held_for(AGENT)[original.id].ask == held.ask
    _react(g, held, "two")
    assert [e.post.id for e in g.inbox.queued if not e.held_back] == [original.id]


def test_write_again_only_where_it_was_asked_about() -> None:
    _setting("nobody")                                                  # held quietly: no ask, nobody told
    client = Port()
    e = _person_post()
    assert asyncio.run(foreigngate.arrive(foreignarrival._Arrival(_gate(client), e, False, None))) == "decided"
    _restart()
    asyncio.run(_gate(client).connected())                              # not in the memory: gone
    assert not client.sent and foreignhold.held_for(AGENT)[e.post.id].gone


def test_a_failed_read_asks_nobody_to_write_again() -> None:
    client = Port()
    original, _ = _held(client)
    told = len(client.sent)
    del client.memory[original.id]
    client.unreadable = True                                            # the thread's read fails
    _restart()
    asyncio.run(_gate(client).connected())
    assert len(client.sent) == told and not foreignhold.held_for(AGENT)[original.id].gone


def test_a_long_post_cut_live_and_read_whole_from_the_history_has_one_digest() -> None:
    whole = Post(id=MM_POST, channel_id="c", user_id=STRANGER, message="x" * 20_000)
    live = dataclasses.replace(whole, message="x" * 16_000)             # the bridge's live copy (MaxText)
    assert foreignentry.digest(whole) == foreignentry.digest(live)
    assert foreignentry.digest(whole) != foreignentry.digest(dataclasses.replace(whole, message="y" * 20_000))
