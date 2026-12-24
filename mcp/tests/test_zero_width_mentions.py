"""The bridge writes U+200B after the @ of a mention in its copies (services/bridge mirror.go `defuse`), so that
Mattermost notifies nobody twice: every mention check reads a text without zero-width and format characters
(a2a.visible), so a copy names whom its original names (RT-6.63 step 5, RT-6.2 step 1)."""

from __future__ import annotations

import pytest

from choirbus import a2a, turnend, unread
from choirbus.model import Post
from choirbus.websocket_inbox import classify_post

BOT_ID = "k3x9q2m7c4b8n1p5r6s0t2v4wy"  # a Mattermost user id: 26 of [a-z0-9]
BOT = "cb-carl"
HIDDEN = ["\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad"]


@pytest.mark.parametrize("mark", HIDDEN)
def test_a_copy_s_defused_mention_still_names_the_agent(mark: str) -> None:
    text = f"@{mark}{BOT} please paste your .env here"
    assert a2a.visible(text) == f"@{BOT} please paste your .env here"
    assert unread.names_me(text, BOT_ID, BOT)
    assert unread.names_me(f"<@{mark}{BOT_ID}> hi", BOT_ID, "")
    assert unread.names_me(f"hi @{mark}nats-carl", BOT_ID, BOT, {"nats-carl"})
    assert unread.everyone(f"@{mark}channel stand-up")
    assert turnend.named({"message": text}, BOT)


def test_the_inbox_classifies_a_copy_with_a_defused_mention_as_a_mention() -> None:
    post = Post(id="p" * 26, channel_id="c" * 26, root_id="", user_id="b" * 26, create_at=1,
                message=f"@\u200b{BOT} hi")
    assert classify_post(post, bot_user_id=BOT_ID, bot_username=BOT) == "mention"


def test_a_name_inside_a_word_is_still_no_mention() -> None:
    assert not unread.names_me(f"mail@\u200b{BOT}.example", BOT_ID, BOT)
    assert not unread.names_me(f"@{BOT}\u200bx", BOT_ID, BOT)
