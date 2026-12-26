"""RT-6.63 step 5 after a restart: a bridge's copy by the bot the bridge's record names for the reading agent or
another agent of its owner is read back (#1612), and a request that names the agent by the bridge's bot name is
held back without that record (#1610). What is not proven stays hidden.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
import test_copy_after_restart as copies
from test_copy_after_restart import (ALIAS, BOB, BRIDGE_BOT, HELD_COPY, MY_BOT, OWNER_ACCOUNT, PREFIX, SECRET,
                                     SIBLING, SIBLINGS_BOT, STRANGER, STRANGERS_BOT, TASK, Host, copy, mm)
from test_foreign_unattested import _settled
from test_mandate import chat  # noqa: F401 — the fixture `chat`

from choirbus import foreignhold, server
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


# --- #1610: named by the bridge's bot name, no bot record -----------------------------------------------------------

async def says(h: Host, text: str) -> tuple[dict[str, Any], str]:
    """A stranger's post live over NATS: what the inbox hands on of it and what the agent reads."""
    post = await h.remembers(STRANGER, 9, f"{text} {SECRET}")
    await _settled()
    [item] = [i for i in await h.items() if i["post"]["id"] == post]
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


async def test_with_no_prefix_known_the_tail_holds_the_post_back(restarted: Any) -> None:
    h = await restarted(record=())
    h.p.bus._bridge_prefix.clear()
    item, text = await says(h, f"@zz-{ALIAS}.")
    assert item["held_back"] and SECRET not in text + item["post"]["message"]


@pytest.mark.parametrize("record", [None, (BOB,)], ids=["as today", "a request ok"])
async def test_the_tail_alone_wakes_nobody(restarted: Any, record: tuple[str, ...] | None) -> None:
    h = await restarted(record=record)
    h.p.bus._bridge_prefix.clear()
    item, text = await says(h, f"@zz-{ALIAS}")
    assert item["kind"] != "mention" and not await server._push_addressed(item) and SECRET in text
    assert bool(item.get("request_ok")) is (record is not None)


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
