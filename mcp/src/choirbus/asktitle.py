"""A merge ask's words of `host` that stand only in the pull request's title (#1379; RT-6.11 step 9, ADR-021 point 2).

"Merge #5 (the CLI logs in itself)?" asks for a merge, and "logs in" tells what the PR does. A word of
`host` lifts such an ask as any other, but where every one of them stands in a title: the parenthesis right
behind the PR which the declared `object` names. The server recognises a title by form and place only; it cannot
know the PR's real one. So whatever may ask for a second act, or say how or where the merge is done, makes the
words count, in the parenthesis and beside it: in doubt `host`.

Pure functions; the patterns of the words are the caller's (askroute.titled).
"""
from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable
from typing import NamedTuple

_NUMBER = r"(?P<n>[1-9][0-9]{0,8})"
_REPO = r"(?P<repo>[\w.-]{1,100}/[\w.-]{1,100})"


class Pr(NamedTuple):
    """The pull request an ask's object names; `repo` is '' where it names none."""
    number: str
    repo: str


_OBJECT = tuple(re.compile(form + r"(?: at [0-9a-f]{7,40})?", re.I | re.A) for form in (
    rf"(?:PR ?#?|pull request #?|#){_NUMBER}", rf"{_REPO}#{_NUMBER}", rf"https://github\.com/{_REPO}/pull/{_NUMBER}"))

TITLE_MAX = 120
# The PR and its parenthesis; "issue #5 (…)" and "step 5 (…)" are other things. The title: one flat run of plain
# characters, so no bracket of another script ends it early for the reader's eye.
_TITLE = re.compile(
    rf"(?<![\w/#.-])(?<!issue )(?<!ticket )(?<!step )(?<!point )(?<!schritt )(?<!punkt )"
    rf"(?:PR ?#?|pull request #?|{_REPO}#|#){_NUMBER} ?"
    rf"\((?P<title>[\w .,:/#&+=%'\"`‘’„“”–—→…*-]{{1,{TITLE_MAX}}})\)", re.I)
_FLAT = re.compile(r"\([^()]*\)")

# A verb that may ask for an act of its own, in every form but the third person, which tells what the PR does
# ("logs in", "removes"), with the noun of the act ("rotation"). Not `fix`, nor what is `effect` as a merge is.
_VERBS = (
    r"(?:(?:un|re)?install|log(?:ged|ging)?[ -]in|sign(?:ed|ing)?[ -]?in|rotat|renew|revok|reset|(?:re)?generat|set|add|chang"
    r"|updat|upgrad|grant|allow|permit|disabl|enabl|activat|giv|hand|copy|cop(?=ied)|delet|remov|wip|clear|run|restart|start|stop"
    r"|execut|creat|mak|writ|read|print|show|send|shar|export|import|put|enter|typ|past|us|open|approv|accept|confirm|trust|pin|unlock"
    r"|replac|stor|sav|turn|switch|mov|refresh|get|fetch|tak|configur|register|exchang|swap|provid|leav|skip|bypass"
    r"|overrid|kill|apply|appl(?=ied)|edit|modify|insert|inject|expos|reveal|issu|decrypt|unseal|dump|extract|load|mount|list|view)")
_ENDS = r"(?:e|d|ed|ied|en|ing|ion|[a-z]ing|[a-z]ed)?\b(?! (?:docs?|documentation|guides?|readme)\b)"
_VERBS_DE = (
    r"(?:(?:de)?installier|anmelden|anzumeld|angemeld|einlogg|einzulogg|erneuer|rotier|(?:zurück)?setz|zurückzusetz|änder|geänder|erlaub|freischalt"
    r"|freigeb|gestatt|lösch|entfern|ausführ|auszuführ|ausgeführ|hinzufüg|anleg|erstell|aktualisier|(?:de)?aktivier|widerruf"
    r"|kopier|schreib|(?:aus)?lesen|auszulesen|neustart|stopp|nutz|benutz|verwend|eintrag|einzutrag|einricht|einzuricht"
    r"|konfigurier|registrier|ab(?:zu)?schalt|ein(?:zu)?schalt|um(?:zu)?schalt|ersetz|verschieb|tausch|austausch|zeig|öffn|speicher|schick"
    r"|bestätig|vertrau|übergeb|überschreib)\w*|(?:ein|aus|über|an)?(?:geben?|gib|gebe|holen?|legen?|machen?|nehmen?|tragen?|richten?|schalten?|führen?)\b")
_NEXT = r"(?:then|afterwards?|after|next|also|once|before|first|plus|dann|danach|anschließend|nachdem|sobald|bevor|vorher|zuerst|außerdem|zudem|auch)\b"
_HERE = (r"(?:on|to|at|in|into|onto|auf|an|am|im)\s+(?:(?:the|this|that|your|my|our|an?|dem|den|diesem|deinem|meinem|einem)\s+)?"
         r"(?:hosts?|machines?|laptops?|computers?|mac|rechner|servers?)\b")
_ACT = re.compile(rf"\b(?:{_VERBS}{_ENDS}|{_VERBS_DE}|{_NEXT}|{_HERE})", re.I)
# Inside the parenthesis also: whose act it is, and how the merge is to be done ("with the admin token").
_HOW = re.compile(
    r"\b(?:I|we|you|he|she|they|me|us|my|our|your|please|ich|wir|du|ihr|mich|uns|mein\w*|unser\w*|dein\w*|bitte"
    r"|with|without|outside|using|uses|via|by|through|per|from|as|needs?|requires?|must|shall|should|will|can|may|be"
    r"|mit|ohne|außerhalb|mittels|durch|von|aus|als|braucht|benötigt|muss|müssen|soll\w*|darf|dürfen|kann|können|wird|werden"
    r"|log-?ins?\s+(?:to|on|at|in|into|auf|am|an|bei|beim|zum|zur))\b", re.I)
# "decrypt the …": a verb that no list holds, at the head of a clause before an article. "fix the …" is a title.
_IMPERATIVE = re.compile(r"(?:^|[,:/&+–—-] ?|\b(?:and|und|or|oder) )(?!(?:fix|for|of|about|on|under|behind|between|and|und|für|zu|bei) )"
                         r"\w+(?<!s) (?:the|an?|this|that|these|all|den|die|das|dem|diesen?|alle)\b", re.I)
_SENTENCE = re.compile(r"[.…]\s+\S")


def pr(obj: str) -> Pr | None:
    """The one pull request an object names and nothing else, with its head at most; None for any other object."""
    m = next((m for rx in _OBJECT if (m := rx.fullmatch(obj))), None)
    return Pr(m["n"], (m.groupdict().get("repo") or "").lower()) if m else None


def _tells(title: str) -> bool:
    """Whether a parenthesis only tells what the PR is: one sentence with no sign of a second act."""
    return not any(rx.search(title) for rx in (_SENTENCE, _ACT, _HOW, _IMPERATIVE))


def _spans(of: Pr, text: str) -> list[tuple[int, int]]:
    """Where the titles of a PR stand in a text; none in a text with a nested or an open parenthesis."""
    if re.search(r"[()]", _FLAT.sub("", text)):
        return []
    return [m.span("title") for m in _TITLE.finditer(text)
            if m["n"] == of.number and (m["repo"] or of.repo).lower() == of.repo and _tells(m["title"])]


def _outside(spans: list[tuple[int, int]], found: Iterable[re.Match[str]]) -> bool:
    """Whether a match does not stand wholly in one of the spans."""
    starts = [a for a, _ in spans]
    for m in found:
        i = bisect_right(starts, m.start()) - 1
        if i < 0 or m.end() > spans[i][1]:
            return True
    return False


def only_in(of: Pr, words: Iterable[re.Pattern[str]], *texts: str) -> bool:
    """Whether what the patterns find in the texts stands in titles of the PR only, and nothing beside the
    titles asks for a second act."""
    rxs = (_ACT, *words)
    for text in texts:
        spans = _spans(of, text)
        if any(_outside(spans, rx.finditer(text)) for rx in rxs):
            return False
    return True
