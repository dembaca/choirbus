"""An answer to an open ask that its person took back (RT-6.11 step 3, #1660): what it does to the ask, whether
something of theirs still says the same, and whether an answer nobody heard may go with it. The words and the asks
file are asks'; the inbox tells it (`WebSocketInbox._on_withdrawal`), the server puts the ask back (`_note_withdrawn`).
"""

from __future__ import annotations

from collections.abc import Iterable

from . import asks
from .model import Reaction


@asks._whole_read
def counted(uid: str, who: tuple[str, str], word: asks.Word, counts: bool) -> None:
    """The answer of `who` (ask, person) to an open ask was handed over (RT-6.11 step 3): kept when it `counts` as judged then, never
    judged again by what holds later. One that does not count ends an older one of theirs that said something else;
    an older answer than the one kept changes nothing."""
    words = asks.last_words(uid, asks.COUNTED)
    old = words.get(who)
    if old is not None and word.at < old.at:
        return
    if counts:
        words[who] = word
    elif old is not None and old.answer != word.answer:
        del words[who]
    if words.get(who) != old:
        _write(uid, who[0], words)


@asks._whole_read
def standing(uid: str, ask: str, taken_by: str) -> tuple[bool, dict[str, asks.Word]]:
    """Whether the answer `taken_by` took back had counted, and the people whose counted answer to that ask stands,
    with it. Whether they may still approve is the caller's to ask."""
    words = asks.last_words(uid, asks.COUNTED)
    had = words.pop((ask, taken_by), None) is not None
    if had:
        _write(uid, ask, words)
    return had, {who: w for (pid, who), w in words.items() if pid == ask}


def _write(uid: str, ask: str, words: dict[tuple[str, str], asks.Word]) -> None:
    open_, seen = asks._read(uid)
    if ask in open_:
        asks._write(uid, open_, seen, counted=words)


@asks._whole_read
def reopened(uid: str, ask: str, stands: asks.Word | None = None) -> None:
    """The answer to an open ask was taken back (RT-6.11 step 3): it waits again, for the reminders, the queue
    behind it and the record on NATS, and has no chosen answer. Where another person's answer `stands`, the ask
    stays answered, and that one is the chosen answer."""
    open_, seen, whom = asks._read_all(uid)
    if ask in open_:
        done = asks._read_answered(uid)
        chosen = picked(asks.answers_of(uid, ask), stands.answer) if stands else ""
        asks._write(uid, open_, seen, whom, done if stands else done - {ask}, chosen={ask: chosen})


def lapse(uid: str, ask: str) -> bool:
    """RT-6.42 step 9a: whether the answer an open ask has lapses, since a later one there waits unjudged: the ask waits
    again, whoever's answers had counted. A no stands: it approves nothing."""
    words = asks.last_words(uid, asks.COUNTED)
    said = {w.answer for (pid, _), w in words.items() if pid == ask}
    if not asks.is_open(uid, ask) or ask not in asks._read_answered(uid) or said == {"no"}:
        return False
    _write(uid, ask, {who: w for who, w in words.items() if who[0] != ask})
    reopened(uid, ask)
    return True


def picked(posted: list[str], answer: str) -> str:
    """Which of the ask's `posted` answers a word says (RT-6.11): `choice n` the n-th, yes the go and no the other of
    exactly two; "" for none."""
    if answer in ("yes", "no"):
        return posted[0 if answer == "yes" else 1] if len(posted) == 2 else ""
    return dict(enumerate(posted, 1)).get(int(answer.removeprefix("choice ")), "")


def stands(last: asks.Word | None, taken: asks.Word, others: Iterable[Reaction],
           unheard: tuple[int, int] = (0, 0)) -> bool:
    """Whether a person's `last` word outlives the reaction that said `taken`, which they took back at
    `taken.at` (RT-6.11 step 3). It does when it is not that answer (none, another one, a newer one),
    when it came from the console (a chat reaction takes nothing of it), and while one of their `others`
    says the same: given before the withdrawal and after their last other answer (`last.since`). `unheard`: what
    the person said that the agent never heard (RT-6.65 step 4, backlog.Item.unheard): when the answer taken back was
    given, and when their latest one that said something else was. Either ends a `last` word before it that said
    something else, so no older yes comes back."""
    if last is None:
        return True
    given, other = unheard
    if last.answer != taken.answer:
        return last.at >= given
    if last.at < other:
        return False
    if last.via or last.at > taken.at:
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
