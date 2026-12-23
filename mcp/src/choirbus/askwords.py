"""How strongly a word of an ask names an act (#1379; RT-6.11 step 9, ADR-021 point 2).

"Merge PR 5" asks for a merge. "The merged branch", "the sync job", "the release notes" and "PR 5, which
removes the old flag" hold the same words and ask for nothing: they lift an ask's class all the same, but
name its action only where no word asks for one (`Hit.asked`). What is not recognised here counts as asked.

Pure functions over the patterns of askroute.FLOOR and askclass.HOST_WORDS.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

WORD_MAX = 40  # characters of the ask's own words in a line of the server's


class Hit(NamedTuple):
    """An action's name in the list that found it, the ask's word, and whether the word asks for the act."""
    name: str
    word: str
    asked: bool = True


# What stands behind a word that only names a thing: "sync job", "release notes", "Merge-Commit". A commit with
# its hash is an object ("merge commit 1a2b3c4"), and a "Merge-Go" asks for the merge.
_THING = re.compile(r"-(?!(?:go|ok|okay|freigabe)\b)\w|/\d|\s+(?:notes?|commits?(?!\s+`?[0-9a-f]{4})|jobs?|steps?|trains?|conflicts?|queues?|scripts?"
                    r"|candidates?|pipelines?|workflows?|keys?|plans?|buttons?|requests?)\b", re.I)
_THING_OF = ("merge", "deploy", "release")  # the verbs of the others take these nouns: "delete jobs", "push commits"
# A participle before its noun ("the released build"), or one that tells a state ("is merged.", "already merged").
_PARTICIPLE = re.compile(r"(?:ed|(?:licht|fernt)e[nmrs]?)$", re.I)
_PASSIVE = re.compile(r"\b(?:be|being|gets?|getting)\s+(?:\w+ly\s+|\w+\s+and\s+)?$", re.I)
_STATE = re.compile(r"\b(?:already|was|were|been|once|after|since)\s+$", re.I)
_IS = re.compile(r"\b(?:is|are|got)\s+$", re.I)
_CLOSES = re.compile(r"\s*(?:[.,;:!?)]|and\b|$)", re.I)
_NOUN = re.compile(r"\s+(?!(?:a|after|again|already|an|and|are|as|at|be|before|but|by|first|for|from|if|in|into|is|it|now"
                   r"|on|once|only|or|over|please|right|straight|that|the|then|this|to|today|tomorrow|tonight|too|unless"
                   r"|via|was|were|when|with|without|yet|und|oder|werden|wird)\b)[^\W\d]", re.I)
# "PR 5, which removes the flag", "PR 5 (removes the flag)": what the thing does, no act of the agent's.
_DOES = re.compile(r"(?:\b(?:that|which|who|PR(?:\s+#?\d+)?)\s+|#\d+\s+|[(:]\s*)$", re.I)
# "label it as ready to merge", "no merge", "you merge it": a text, or not the agent's; "with the next release": a time.
_NOT_ASKED = re.compile(r"\b(?:as ready (?:to|for)|no|kein(?:e|en)?|you)\s+$", re.I)
_WHEN = re.compile(r"\b(?:next|last|nächste[nmrs]?|letzte[nmrs]?)\s+$", re.I)
# "Run the deploy script", "Cut the next release", "Merge request 5 annehmen": who starts the thing asks for the act.
# Not "how to run the deploy script", nor the things nobody starts ("accept the release notes").
_STARTED = re.compile(
    r"(?:^|[.,;:?!(\n]\s*|(?<!how )\bto\s+|\b(?:I|we|and|then|now|please|ich|und|dann|bitte)\s+)"
    r"(?:run|start|trigger|press|cut|accept|kick\s?off|launch|starte|drücke)\s+"
    r"(?:(?:the|an?|this|that|our|den|die|das|diese[ns]?)\s+)?"
    r"(?:(?!(?:and|or|for|of|to|in|on|after|before|with|without|no|und|oder|für|mit|ohne|kein\w*)\b)[\w.]+\s+){0,2}$", re.I)
_STARTED_DE = re.compile(r"(?:(?!\b(?:und|oder|nicht)\b)[^.,;:?!()\n])*\b(?:starten|auslösen|auszulösen|drücken"
                         r"|annehmen|anzunehmen|ausführen|auszuführen)\b", re.I)
_NEVER_STARTED = re.compile(r"/|[ -](?:notes?|commits?|conflicts?|keys?|plans?)\b", re.I)
_CLAUSE = re.compile(r"[.,;:?!()\n]")
_BRANCH = re.compile(r"\b(?:fix|feat|feature|chore|docs|refactor|test)/$", re.I)


def _told(word: str, before: str, after: str) -> bool:
    """Whether a participle tells a state or stands before its noun."""
    if not _PARTICIPLE.search(word) or _PASSIVE.search(before):
        return False
    return bool(_NOUN.match(after) or _STATE.search(before) or (_IS.search(before) and _CLOSES.match(after)))


def _thing(name: str, after: str) -> bool:
    """Whether what follows makes the word part of a thing's name."""
    return bool(_THING.match(after)) and (name in _THING_OF or after[0] in "-/")


def _started(m: re.Match[str], before: str, after: str) -> bool:
    """Whether a verb that starts the named thing stands beside it."""
    if _NEVER_STARTED.match(after):
        return False
    lead = before if m.start() <= len(before) else "…" + before  # a cut text begins no clause
    return bool(_STARTED.search(lead) or _STARTED_DE.match(after))


def _asks(name: str, m: re.Match[str]) -> bool:
    """Whether a hit asks for the act; in doubt it does."""
    word, before, after = m[0], m.string[max(0, m.start() - 40):m.start()], m.string[m.end():m.end() + 40]
    if any((_BRANCH.search(before), _NOT_ASKED.search(before), _told(word, before, after),
            word.split()[0].endswith("s") and _DOES.search(before))):
        return False
    return not (_thing(name, after) or _WHEN.search(before)) or (name in _THING_OF and _started(m, before, after))


def readings(texts: tuple[str, ...]) -> tuple[str, ...]:
    """The texts as they are read: as one, and then each by itself (a form that ends a clause ends one of
    them too)."""
    return (" ".join(t for t in texts if t), *(t for t in texts if t))


def _matches(rx: re.Pattern[str], texts: tuple[str, ...]) -> Iterator[re.Match[str]]:
    for text in readings(texts):
        yield from rx.finditer(text)


def _best(name: str, rx: re.Pattern[str], texts: tuple[str, ...]) -> tuple[re.Match[str], bool] | None:
    """The first match that asks for the act, else the first one at all."""
    first = None
    for m in _matches(rx, texts):
        if _asks(name, m):
            return m, True
        first = first or m
    return (first, False) if first else None


def find(name: str, rx: re.Pattern[str], *texts: str) -> Hit | None:
    """What rx finds in the texts, None for nothing."""
    best = _best(name, rx, texts)
    return Hit(name, best[0][0], best[1]) if best else None


def phrase(name: str, rx: re.Pattern[str], *texts: str) -> str:
    """The words around a hit that asks for the act ("delete the old branch"), plain and short; '' for none."""
    best = _best(name, rx, texts)
    if best is None or not best[1]:
        return ""
    m = best[0]
    rest = _CLAUSE.split(m.string[m.end():m.end() + WORD_MAX + 1])[0]
    # a German verb stands last: "den alten Branch löschen"
    lead = [] if rest.strip() else _CLAUSE.split(m.string[max(0, m.start() - WORD_MAX):m.start()])[-1].split()[-3:]
    return plain(" ".join([*lead, m[0] + rest]))


def plain(words: str) -> str:
    """The ask's own words as the server repeats them: one short run without markup or a mention."""
    words = " ".join(re.sub(r"[^\w\s$€£.-]|_|\.(?!\d)", " ", words).split())
    return words if len(words) <= WORD_MAX else words[:WORD_MAX].rstrip() + "…"
