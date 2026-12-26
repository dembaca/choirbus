"""RT-6.14 step 3, #1586: task rows over a read that mixes the bridge's copies with NATS posts,
the bots named by the bridge's bot records (ChatPort.bot_agents)."""

import pytest
from fakes import FakeChat
from test_tasks import ABOT, BOT, P, _copy

from choirbus import server, tasks

LEIT_NATS, A_NATS = "leitv7ozpdpqxvg62zset4u6v", "aaaat47kkgetju6sbt5cop4ie"  # NATS names


@pytest.fixture
def mixed_read():
    """RT-6.14 step 3, #1586: a thread older than the session's memory, read back as the bridge's
    copies (a Mattermost root, the agents' bridge bots as authors) and, for its newest posts, as
    the NATS originals the memory still holds. The roster's bots know the crown's bot only:
    agent-a is not on the roster now (renewing, its membership not yet announced again)."""
    tasks.note_agents({"cb-leit": LEIT_NATS}, ["cb-"], {"cb-leit": LEIT_NATS})
    root = "j1ck33nrk3f95xadrutmtuhaao"
    posts = [_copy(root, BOT, "\U0001F451 `TASK` · #1317 · @cb-a", "n1:dev:35000", at=0),
             _copy("m2", ABOT, "`ACK` · on it", "n1:dev:35003", root=root, at=1),
             _copy("m3", ABOT, "`PROGRESS` · step 2", "n1:dev:35010", root=root, at=2)]
    yield root, posts
    tasks.note_agents({})


@pytest.mark.parametrize("done", [
    ("the assignee's DONE over NATS, in the NATS root's thread",
     lambda root: P("n1:dev:38200", A_NATS, "`DONE` · merged", root="n1:dev:35000", at=3)),
    ("the requester's DONE by its bridge bot without the copy prop",
     lambda root: P("m9", BOT, "\U0001F451 `DONE` · merged", root=root, at=3)),
])
async def test_a_done_closes_a_task_whose_older_posts_are_copies(mixed_read, done):
    """RT-6.14 step 3, #1586: the bridge's bot records name the agents' bots, so a copy is its
    agent's also while the agent is off the roster, and a post by an agent's bridge bot is its
    agent's also without the copy prop. Before, the copied ACK took the task for the bot's name
    (`agent: cb-a`), the assignee's DONE over NATS (its NATS name) or the requester's bot's DONE
    without the prop (the bot's name) matched neither the assignee nor the requester, and the
    task, long merged, stayed `active` in coordinator("tasks") and the stall hint."""
    root, posts = mixed_read
    _name, make = done
    chat = FakeChat(names={BOT: "cb-leit", ABOT: "cb-a"})
    chat.bot_records = {BOT: LEIT_NATS, ABOT: A_NATS}  # type: ignore[attr-defined]
    [row] = await server._tasks(chat, [*posts, make(root)], {BOT: "cb-leit", ABOT: "cb-a"})
    assert (row["task"], row["by"], row["agent"], row["status"]) == (root, LEIT_NATS, A_NATS, "done")
