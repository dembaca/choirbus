"""The ask class rules as they were before #1379 (0.131.0), frozen: test_ask_words.py runs them beside
today's and fails when an ask ends lower than it did. Copied word for word from askroute.py and
askclass.py; never edit or "fix" this file. Its Typed, ranks and refusals are the package's own, which
#1379 leaves alone."""
from __future__ import annotations

import re

from choirbus.askclass import ACTIONS, RANK, ClassError, Typed, _declared, check

_FORGE_VERBS = (r"(?:(?:re)?open(?:s|ed|ing)?\s+(?:a|an|the|new|up|it)\b|creat\w*"
                r"|fil(?:e|ed|ing)\b|rais\w*|submit\w*|clos(?:e|es|ed|ing)\b|comment\w*"
                r"|post(?:s|ed|ing)?\b|edit\w*|updat\w*|label\w*)")
_FORGE = (r"(?:issues?|PRs?|pull[ -]requests?|merge[ -]requests?|MRs?|tickets?|jira|github"
          r"|gitlab)")
_SEND_VERBS = (r"(?:send\w*|sent|post(?:s|ed|ing)?|writ\w*|repl(?:y|ies|ied)|notif\w*"
               r"|e-?mail\w*|messag\w*)")
_OUTSIDE = (r"(?:slack|teams|e-?mails?|mails?|customers?|upstream|external\w*"
            r"|mailing[ -]lists?)")
FLOOR: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("merge", re.compile(r"\bmerg(?:e|es|ed|ing)\b", re.I)),
    ("deploy", re.compile(r"\b(?:deploy\w*|roll(?:s|ed|ing)?[ -]?out|ausroll\w*)\b", re.I)),
    ("release", re.compile(r"\b(?:releas(?:e|es|ed|ing)|tag(?:ged|ging)?|publish\w*"
                           r"|veröffentlich\w*)\b", re.I)),
    ("install", re.compile(r"\b(?:(?:un|re)?install\w*|installier\w*)\b", re.I)),
    ("delete", re.compile(r"\b(?:delet\w*|remov\w*|destroy\w*|wip(?:e|es|ed|ing)\b|purg\w*"
                          r"|lösch\w*|entfern\w*)|\brm\s+-", re.I)),
    ("push", re.compile(r"\bpush(?:ed|ing)?\b", re.I)),
    ("external write", re.compile(rf"\b{_FORGE_VERBS}[^.?!\n]{{0,40}}?\b{_FORGE}\b", re.I)),
    ("external write", re.compile(rf"\b{_SEND_VERBS}\b[^.?!\n]{{0,40}}?\b{_OUTSIDE}\b", re.I)),
    ("spending", re.compile(r"\b(?:spen[dt]\w*|pa(?:y|ys|ying|id|yment\w*)\b|purchas\w*"
                            r"|buy\w*|bought|subscri\w*|invoic\w*|bezahl\w*|kauf\w*)"
                            r"|[$€£]\s?\d|\d\s?(?:[€$£]|(?:EUR|USD|CHF)\b)", re.I)),
)


def floor(*texts: str) -> str | None:
    """The first action with effect the texts name (FLOOR), None for none."""
    text = " ".join(t for t in texts if t)
    return next((name for name, rx in FLOOR if rx.search(text)), None)


def decided(need: str, decision: str, answers: list[str],
            asked: str = "") -> tuple[str, ...]:
    """What the floor reads (step 1, RT-6.11): what a human's answer picks and
    reacts to. The decision, the answers and `asked`, the need's questions
    (server._asked: its sentences ending in ?, without code, quotes and URLs);
    all of need without a decision, when it is the question itself. Its other
    sentences beside a decision are the situation, like context: they may tell
    what is merged, released or installed."""
    if not decision.strip():
        return (need, " ".join(answers))
    return (decision, asked, " ".join(answers))


# The floor's word (askroute.FLOOR) names an action of a class: the word that lifted names the action.
FLOOR_ACTION: dict[str, tuple[str, str]] = {
    "merge": ("effect", "merge"), "deploy": ("effect", "deploy"), "release": ("effect", "release"),
    "install": ("host", "install"), "delete": ("effect", "delete"), "push": ("effect", "push"),
    "external write": ("effect", "write"), "spending": ("effect", "spend"),
}
# The lift into `host` is narrow: only forms that are unambiguous. "key", "trust" and "settings" lift
# nothing on their own (the agent's declared class and action decide there).
HOST_WORDS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("sandbox", "sandbox", re.compile(r"\b(?:sandbox\w*|leav(?:e|ing) the sandbox)\b", re.I)),
    ("secret", "secret", re.compile(r"\b(?:secrets?|passwords?|credentials?|api[ -]?keys?|private keys?)\b", re.I)),
    ("login", "login", re.compile(r"\b(?:tokens?|log(?:s|ged|ging)?[ -]?in|logins?)\b", re.I)),
    ("install", "install", re.compile(r"\b(?:(?:un|re)?install\w*|installier\w*)\b", re.I)),
    ("permission", "permission", re.compile(r"\bpermission[ -]rules?\b", re.I)),
)


def lift(declared: Typed, floor_word: str | None, *texts: str) -> Typed:
    """The class an ask gets: the declared one, lifted (never lowered) by the floor's word and by the
    narrow words of `host`. A lift carries its action; `object` and `scope` stay the agent's. An
    action the declared class already named is kept when the lifted class is the same."""
    out = declared
    candidates: list[tuple[str, str]] = []
    if floor_word and floor_word in FLOOR_ACTION:
        candidates.append(FLOOR_ACTION[floor_word])
    text = " ".join(t for t in texts if t)
    candidates += [("host", action) for _word, action, rx in HOST_WORDS if rx.search(text)]
    for cls, action in candidates:
        if RANK[cls] > RANK[out.cls]:
            out = Typed(cls, action, out.object, out.scope)
    return out


def resolve(declared: str, action: str, obj: str, scope: str, *, question: bool, floor_word: str | None,
            pinned: bool, texts: tuple[str, ...] = ()) -> Typed | None:
    """The class the asking server sets for an ask_human call (ADR-021 points 2 and 3, RT-6.11 step 1):
    what the agent declared (`declared`, `action`, `obj`, `scope`), lifted by the floor's word and the
    words of `host`, never lowered. A `question` without a declared class is `approach`; an approval
    without one is none (unclassed, today's rules) on a host that pins nothing, and refused where it
    pins, since only a signed answer approves there. Raises ClassError, naming what is allowed."""
    base = _declared(declared, action, obj, scope, question)
    lifted = lift(base or Typed("approach"), floor_word, *texts)
    if lifted.cls == "approach" and base is not None and not question:
        raise ClassError("ask_class approach is for a question (kind=question); an approval names effect or host")
    if lifted.cls == "approach":
        if base is None and pinned:
            raise ClassError("on a host that pins keys an approval names ask_class (effect or host) and its action "
                             f"(effect: {', '.join(ACTIONS['effect'])}; host: {', '.join(ACTIONS['host'])})")
        return base
    check(lifted.cls, lifted.action)
    if not lifted.action:
        raise ClassError(f"class {lifted.cls} needs an action: {', '.join(ACTIONS[lifted.cls])}")
    return lifted
