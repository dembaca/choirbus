"""The reaction the bridge's bot puts on an ask for a console answer (RT-6.42 step 14, #1620)
is display only: no judgment of an ask's reactions counts it, not even read as a reaction."""
from __future__ import annotations

import pytest

from choirbus import a2a, nats_port, tasks
from choirbus.model import Post, Reaction

BRIDGE, ALICE = "b" * 26, "a" * 26
NAMES = {BRIDGE: "choirbus-bridge", ALICE: "alice"}
TRUSTED = {ALICE}
ASK = Post(id="p" * 26, user_id="agent-a", create_at=1)

# every choice on every count of answers, with what the bridge shows for it
# (services/bridge/internal/mirror/answer_reaction.go, reactionFor)
SHOWN = [("go", 0, "+1"), ("no", 0, "-1"), ("go", 2, "+1"), ("no", 2, "-1"),
         ("A", 3, "one"), ("B", 3, "two"), ("C", 3, "three"), ("D", 4, "four")]


@pytest.mark.parametrize(("choice", "answers", "emoji"), SHOWN)
def test_the_bridge_shows_what_the_console_answer_reads_as(choice: str, answers: int,
                                                           emoji: str) -> None:
    assert nats_port.console_emoji(choice, answers) == emoji


@pytest.mark.parametrize("emoji", sorted({emoji for _, _, emoji in SHOWN}))
def test_the_bridges_reaction_answers_and_settles_nothing(emoji: str) -> None:
    shown = [Reaction(user_id=BRIDGE, post_id=ASK.id, emoji_name=emoji, create_at=2)]

    assert tasks.answering(shown, NAMES, "alice", TRUSTED) == []
    assert not tasks.said_no(shown, NAMES, "alice", TRUSTED)
    assert not tasks.ask_answered(ASK, [ASK], shown, NAMES, "alice", TRUSTED)
    assert not a2a.is_done(emoji)  # the ✅ stays the agent's
    assert not tasks.resolved(shown, NAMES, asker=ASK.user_id)
    # the person's own answer beside it counts, once
    own = Reaction(user_id=ALICE, post_id=ASK.id, emoji_name=emoji, create_at=3)
    assert tasks.answering([*shown, own], NAMES, "alice", TRUSTED) == [own]
