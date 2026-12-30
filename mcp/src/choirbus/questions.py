"""The bus word `ANSWER` (RT-6.14 step 2, ADR-014's amendment of 2026-12-28, #1787): what the server
remembers of a person's last post in each thread, a console remark (RT-6.11 step 14) included, so that it sets
the word on the agent's first answer to it and knows whether the coordinator still has to read that answer.

In memory and bounded: a question the server did not see arrive, or one from before a restart, is not known
and its answer stays a plain reply. The word proves nothing: anyone can write it."""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import a2a, departed, tasks
from .model import Post
from .natsbus import is_nats_user

MAX_THREADS = 1000  # as the bridge keeps for its answer card (mirror.MaxAnswerThreads)

# The words of posts that are work, not an answer to a person: they use no answer up, by the rule of the
# bridge's answer card (mirror.noAnswer; tests/vectors/bus-words.json holds both to one list).
WORK = frozenset({"ACK", "PROGRESS", "WAITING", "HELLO", "IDLE", "BYE", "TASK", "DELEGATE", "HANDOVER",
                  "ASSIGNMENTS", "CANCEL"})
# A post that starts, after a 👑 and its bus word, with an @-mention (mirror.leadingMention).
_LEADING_MENTION = re.compile(r"\s*(?:\U0001F451\s*)?(?:`?[A-Z]{2,11}`?[\s:·—–-]*)?@([A-Za-z0-9][A-Za-z0-9._-]*)")


@dataclass
class Question:
    """A person's last post in a thread."""

    asker: str  # the person's username
    to_agent: bool  # it named an agent that was awake then, or stands in the thread of one
    answered: bool = False  # by this agent
    remark: str = ""  # the id of the console remark it is (RT-6.11 step 14), "" for a post


@dataclass
class _Thread:
    root: Post | None  # a person's root as it arrived: its text says whom it names
    question: Question | None


class Questions:
    """A person's last post per thread, by the thread's root as the agent answers it."""

    def __init__(self, most: int = MAX_THREADS) -> None:
        self._most = most
        self._threads: OrderedDict[str, _Thread] = OrderedDict()

    def arrived(self, post: Post, question: Question | None) -> Callable[[], None]:
        """A person's post; `question` None: not seen in time, so nothing here is answered by a word. What it returns
        takes the post back: the thread is as it was before (handover.undo)."""
        old = self._threads.pop(post.thread, None)
        root = old.root if post.root_id and old is not None else None if post.root_id else post
        self._threads[post.thread] = _Thread(root, question)
        while len(self._threads) > self._most:
            self._threads.popitem(last=False)

        def back() -> None:
            self._threads.pop(post.thread, None)
            if old is not None:
                self._threads[post.thread] = old
        return back

    def root(self, root_id: str) -> Post | None:
        got = self._threads.get(root_id)
        return got.root if got is not None else None

    def of(self, root_id: str) -> Question | None:
        got = self._threads.get(root_id)
        return got.question if got is not None else None


def named_awake(message: str, here: Mapping[str, str]) -> set[str]:
    """The agents a text @-mentions that are awake: `here`, every name of theirs -> their id."""
    return {here[n] for n in tasks.mentions(message) if n in here}


def thread_agents(root: Post | None, replies: Sequence[Post], here: Mapping[str, str]) -> set[str]:
    """The awake agents whose thread it is (RT-6.6 step 5, gate.other_agents_thread), from the posts at hand:
    one that posted the root; one a person's root names and that has posted since; one a reply by an awake
    agent forwards it to, once it has posted after that reply."""
    awake = set(here.values())
    last = {p.user_id.lower(): p.create_at for p in sorted(replies, key=lambda p: p.create_at)}
    found: set[str] = set()
    if root is not None and root.user_id.lower() in awake:
        found.add(root.user_id.lower())
    elif root is not None and not is_nats_user(root.user_id):
        found |= named_awake(root.message, here) & set(last)
    for p in replies:
        if (by := p.user_id.lower()) in awake:
            found |= {b for b in named_awake(p.message, here) - {by} if last.get(b, 0) > p.create_at}
    return found


def _to_other(message: str, asker: str) -> bool:
    """The post starts with an @-mention of someone else than the person who asked."""
    m = _LEADING_MENTION.match(message)
    return m is not None and m[1].rstrip(".").lower() != asker.lower()


def takes_word(question: Question | None, message: str, me: str, own: Collection[str]) -> bool:
    """Whether the server puts `ANSWER` before this reply: the agent's first answer to a person's last post,
    without a bus word and naming no other agent."""
    if question is None or question.answered or not message.strip():
        return False
    return (a2a.kind_of({"message": message}) is None and not departed.mentioned(message, me, own)
            and not _to_other(message, question.asker))


def to_crown(question: Question | None, message: str, here: bool, me: str, own: Collection[str]) -> bool:
    """Whether an `ANSWER` goes without its intent, so that it wakes the coordinator too: unless the question
    went to an awake agent, or the coordinator itself answers (`here`: it posts under the crown). One that
    names another agent goes without it as well: it wakes that agent as a plain reply does."""
    if a2a.word(message) != a2a.ANSWER:
        return False
    if departed.mentioned(message, me, own):
        return True
    return not here and not (question is not None and question.to_agent)


def with_remark(question: Question | None, props: dict[str, Any] | None) -> dict[str, Any] | None:
    """The reply's props with the console remark it follows (`answers_remark`): this host took it, so the
    bridge's answer card may name its person (RT-6.36 step 10)."""
    if question is None or not question.remark:
        return props
    return {**(props or {}), f"{a2a.user_prefix()}answers_remark": question.remark}


def used(question: Question | None, message: str) -> None:
    """The reply is out: it was this agent's answer, by the answer card's rule (mirror.answered)."""
    if question is not None and a2a.word(message) not in WORK and not _to_other(message, question.asker):
        question.answered = True
