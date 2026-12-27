"""A bridge's copy is never its own original (RT-6.42 step 11, RT-6.63 step 5): a thread read by its bus id shows copies
under that id with Mattermost's author, and they are judged as copies. The same thread reads alike by either id.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import pytest
import test_copy_after_restart as rows
from test_copy_after_restart import BRIDGE_BOT, HELD_COPY, MY_BOT, SECRET, SIBLINGS_BOT, STRANGERS_BOT, TASK, asked, copy, mm, restarted, start  # noqa: F401
from test_foreign_unattested import BOB, STRANGER

from choirbus import foreignentry, foreignhold, foreignjudge, foreignview, nats_port, server
from choirbus.foreignentry import Held
from choirbus.model import Post

PLAIN = "nothing for anybody"
FILE = "f" * 26
BY_BOB = {"user": "z" * 26, "bot": False, "anchor": BOB, "props": {}}
ROOTS = {"its own": MY_BOT, "a stranger's": STRANGERS_BOT, "the bridge's bot": BRIDGE_BOT, "a sibling's": SIBLINGS_BOT}


def bus(n: int) -> str:
    return f"n1:home:{n}"


def reads_by_bus_id(h: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge reads a thread by its bus id (its signal names the piece)."""
    answer = h.p.port._history

    async def history(channel: str, *, nats_thread: str = "", thread: str = "", **kw: Any) -> Any:
        return await answer(channel, thread=mm(int(nats_thread.rsplit(":", 1)[1])) if nats_thread else thread, **kw)
    monkeypatch.setattr(h.p.port, "_history", history)
    monkeypatch.setattr(h.p.bus, "bridge_pieces", lambda _ch: frozenset({5, 6, nats_port.BUS_THREAD_PIECE}))
    if getattr(h.p.bus, "_nc", None) is None:
        monkeypatch.setattr(h.p.bus, "_nc", object(), raising=False)


async def thread(root: str) -> list[str]:
    """The texts of the thread by get_thread, `raw` alike."""
    lean, raw = [[p["message"] for p in json.loads(await server.get_thread(root, raw=r))["posts"]] for r in (False, True)]
    assert lean == raw
    return lean


def own_thread(root: str = MY_BOT, text: str = PLAIN, **stranger: Any) -> list[dict[str, Any]]:
    return [copy(7, root, text), copy(8, STRANGERS_BOT, SECRET, root_id=mm(7), **stranger),
            copy(9, SIBLINGS_BOT, PLAIN, root_id=mm(7)), copy(10, MY_BOT, PLAIN, root_id=mm(7)),
            copy(11, text=TASK, root_id=mm(7), **BY_BOB), copy(12, BRIDGE_BOT, SECRET, root_id=mm(7))]


@pytest.mark.parametrize("people", [(), (BOB,)], ids=["nobody approved", "bob approved"])
@pytest.mark.parametrize("text", [PLAIN, TASK], ids=["names nobody", "names the agent"])
@pytest.mark.parametrize("root", ROOTS.values(), ids=ROOTS.keys())
async def test_a_thread_reads_alike_by_either_id(restarted: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                 root: str, text: str, people: tuple[str, ...]) -> None:
    """Before the bridge's records of its bots are read, and after."""
    h = await restarted(*own_thread(root, text), record=people)
    reads_by_bus_id(h, monkeypatch)
    with monkeypatch.context() as unread:
        unread.setattr(h.p.bus, "_bot_records", {})
        before = await thread(mm(7))
        assert await thread(bus(7)) == before
    after = await thread(mm(7))
    assert await thread(bus(7)) == after
    assert before[1] == before[5] == after[5] == HELD_COPY
    assert after[2:4] == [PLAIN, PLAIN]  # the owner's other agent's and its own


@pytest.mark.parametrize("by", [mm, bus], ids=["Mattermost id", "bus id"])
async def test_copies_of_its_own_circle_are_read_once_the_bots_are_known(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, by: Any) -> None:  # noqa: F811
    """The next read after the bridge's records of its bots shows them: a hold for want of an author does not stay."""
    h = await restarted(*own_thread(), record=())
    reads_by_bus_id(h, monkeypatch)
    records = dict(h.p.bus._bot_records)
    monkeypatch.setattr(h.p.bus, "_bot_records", {})
    assert (await thread(by(7)))[2:4] == [HELD_COPY, HELD_COPY]  # the owner's other agent's and its own
    h.p.bus._bot_records.update(records)
    assert (await thread(by(7)))[2:4] == [PLAIN, PLAIN]


@pytest.mark.parametrize("read", [False, True], ids=["bots not read", "bots read"])
async def test_a_reply_in_the_agents_thread_is_held_with_its_file(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, read: bool) -> None:  # noqa: F811
    h = await restarted(*own_thread(file_ids=[FILE]), record=())
    reads_by_bus_id(h, monkeypatch)
    if not read:
        monkeypatch.setattr(h.p.bus, "_bot_records", {})
    assert (await thread(bus(7)))[1] == HELD_COPY
    assert "held back from you" in str(await server.get_file(FILE))


async def test_the_rest_of_the_page_is_judged(restarted: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                              caplog: pytest.LogCaptureFixture) -> None:
    """A stranger's released post beside a held copy reads as released, one not released as held."""
    caplog.set_level(logging.INFO)
    h = await restarted(*own_thread(), copy(13, text=TASK, root_id=mm(7), **BY_BOB), record=())
    reads_by_bus_id(h, monkeypatch)
    entry = foreignhold.held_for(h.p.me)[mm(11)]  # its person said "Once" to the reply as it came over the bus
    came = Post(id=mm(11), root_id=bus(7), user_id=f"hu:{BOB}", message=TASK)
    foreignhold.update(entry.key, answer=foreignentry.ONCE, **foreignentry.as_read(came))
    got = await thread(bus(7))
    assert got == [PLAIN, HELD_COPY, PLAIN, PLAIN, TASK, HELD_COPY, f"held back, from {BOB}"]
    assert "not judged" not in caplog.text


@pytest.mark.parametrize("root,held", [(STRANGERS_BOT, 0), (MY_BOT, 1)], ids=["names the agent", "in its thread"])
async def test_an_author_the_host_cannot_name_holds_that_post_alone(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,  # noqa: F811
        root: str, held: int) -> None:
    """No item is judged without an author, whatever stands for the original."""
    caplog.set_level(logging.INFO)
    h = await restarted(*own_thread(root, TASK), record=(BOB,))
    reads_by_bus_id(h, monkeypatch)
    items: list[foreignjudge.Item] = []
    verdicts = foreignjudge.verdicts

    async def seen(j: Any, got: list[foreignjudge.Item]) -> dict[str, str]:
        items.extend(got)
        return await verdicts(j, got)
    monkeypatch.setattr(foreignjudge, "verdicts", seen)
    monkeypatch.setattr(foreignview, "original", lambda _client, post, _page=(): post)
    got = await thread(bus(7))
    assert got[held] == HELD_COPY and got[4] == TASK
    assert items and all(i.author is not None for i in items)
    assert "not judged" not in caplog.text


async def test_reading_by_a_bus_id_changes_no_other_read(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    h = await restarted(*own_thread(text=TASK), record=())
    reads_by_bus_id(h, monkeypatch)

    async def others() -> list[Any]:
        client = h.p.inbox.client
        return [json.loads(await server.list_recent("home")), (await h.tasks()).get("tasks"), await h.wake(),
                len(h.events()), [client.known_post(bus(n)) for n in range(7, 13)],
                await server._in_my_thread({"post": {"id": mm(8), "root_id": mm(7)}}, h.p.me, copies_unsure=True)]
    await others()
    before = await others()
    await thread(bus(7))
    assert await others() == before


@pytest.mark.parametrize("answer,edited", [(foreignentry.ONCE, 0), (foreignentry.ONCE, 1), (foreignentry.NO, 0)],
                         ids=["released", "released and edited", "refused"])
@pytest.mark.parametrize("written,text", [(SECRET, SECRET), (TASK.replace("\u200b", ""), TASK)],
                         ids=["names nobody", "names the agent"])
async def test_a_kept_entry_decides_alike_by_either_id(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, written: str, text: str,  # noqa: F811
        answer: str, edited: int) -> None:
    """The entry keeps the post as its author wrote it, the bridge writes a mention its own way."""
    at = int(time.time() * 1000)
    h = await restarted(*own_thread(text=PLAIN, message=text, edit_at=edited and at), record=())
    reads_by_bus_id(h, monkeypatch)
    post = Post(id=bus(8), root_id=bus(7), user_id=STRANGER, message=written)
    foreignhold.hold(Held(post=bus(8), root=bus(7), channel=rows.WORK, kind="mention", source="agent", who=STRANGER, anchor=BOB,
                          home="home", agent=h.p.me, at=at // 1000, answer=answer, **foreignentry.as_read(post)))
    shown = text if answer == foreignentry.ONCE and not edited else f"held back, from {STRANGER}"
    assert (await thread(mm(7)))[1] == shown
    assert (await thread(bus(7)))[1] == shown


async def test_a_copy_on_the_page_is_no_original(restarted: Any) -> None:  # noqa: F811
    h = await restarted(record=())
    client, props = h.p.inbox.client, copy(7)["props"]
    shown = Post(id=bus(7), user_id=STRANGERS_BOT, message=PLAIN, props=props)
    assert foreignview.original(client, shown, [shown]) is None
    post = Post(id=bus(7), user_id=STRANGER, message=PLAIN)
    assert foreignview.original(client, shown, [shown, post]) == post


async def test_the_log_names_where_a_judgement_failed_and_no_content(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    caplog.set_level(logging.INFO)
    h = await restarted(*own_thread(text=TASK), record=(BOB,))
    reads_by_bus_id(h, monkeypatch)

    async def fails(*_a: Any) -> Any:
        raise ValueError(SECRET)
    monkeypatch.setattr(foreignjudge, "verdicts", fails)
    assert (await thread(bus(7)))[1] == HELD_COPY
    [line, *_] = [r.getMessage() for r in caplog.records if "not judged" in r.getMessage()]
    assert "ValueError at test_copy_by_bus_id.py:" in line and SECRET not in line
