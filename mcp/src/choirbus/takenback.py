"""An answer to an open ask that its person took back (RT-6.11 step 3, #1660): what it does to the ask, whether
something of theirs still says the same, and whether an answer nobody heard may go with it. The words and the asks
file are asks'; the inbox tells it (`WebSocketInbox._on_withdrawal`), the server puts the ask back (`_note_withdrawn`).
"""

from __future__ import annotations

from collections.abc import Iterable

from . import asks
from .model import Reaction


def reopened(uid: str, post_id: str, *, waits: bool = True) -> None:
    """The answer to an open ask was taken back (RT-6.11 step 3): it waits again, for the reminders, the
    queue behind it and the record on NATS, and has no chosen answer; without `waits` (another person's
    other answer stands) only the chosen one goes."""
    open_, seen, whom = asks._read_all(uid)
    if post_id in open_:
        done = asks._read_answered(uid)
        asks._write(uid, open_, seen, whom, done - {post_id} if waits else done, chosen={post_id: ""})


def answered_by(uid: str, post_id: str) -> dict[str, str]:
    """The people whose last word on that open ask is an answer, and which (RT-6.11 step 3), only a signed one
    where an unsigned yes approves nothing (wants_signature). Whether they may approve is the caller's to ask."""
    signed = asks.wants_signature(uid, post_id)
    return {who: w.answer for (ask, who), w in asks.last_words(uid).items()
            if ask == post_id and w.answer != asks.WITHDRAWN and (w.signed or not signed)}


def stands(last: asks.Word | None, taken: asks.Word, others: Iterable[Reaction]) -> bool:
    """Whether a person's `last` word outlives the reaction that said `taken`, which they took back at
    `taken.at` (RT-6.11 step 3). It does when it is not that answer (none, another one, a newer one),
    when it came from the console (a chat reaction takes nothing of it), and while one of their `others`
    says the same: given before the withdrawal and after their last other answer (`last.since`)."""
    if last is None or any((last.via, last.answer != taken.answer, last.at > taken.at)):
        return True
    words = [asks.word_of(r.emoji_name, r.create_at) for r in others]
    return any(w.answer == taken.answer and last.since < w.at <= taken.at for w in words if w is not None)


def may_go_unheard(uid: str, ask: str, before: asks.Word | None, taken: asks.Word) -> bool:
    """Whether an answer that only waits in the queue may go together with its withdrawal (RT-6.11 step
    3). Not when the person's word `before` it is an answer that approves something, or is that same answer:
    the agent then hears the withdrawal, or the older yes would stand again."""
    if before is None or before.answer == asks.WITHDRAWN:
        return True
    return before.answer == "no" != taken.answer and asks._plain_no(asks.answers_of(uid, ask))
