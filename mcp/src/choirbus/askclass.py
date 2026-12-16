"""The class of an ask and its typed action (ADR-021 points 1 to 3, #1108; RT-6.11, RT-6.25).

An ask carries `class` (`approach`, `effect` or `host`), an `action` from its class's closed list,
and an `object` and a `scope` (what it acts on and how far it reaches), beside its free text. The
asking agent's own server sets the class: the agent declares it, the server **lifts** it by words of
a higher class (the floor, `askroute.FLOOR`, and the narrow words of `host` below) and never lowers
it. A reader that meets a class or an action it does not know treats the ask as `host`.

Pure functions; the card (`natsbus.ask_card_v3`) and the signed approval (`approvals.py`) read these
words, and a test holds the lists together with ADR-021.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

CLASSES = ("approach", "effect", "host")  # lowest first: the higher one counts when an ask touches two
RANK = {c: i for i, c in enumerate(CLASSES)}
ACTIONS: dict[str, tuple[str, ...]] = {
    "host": ("tool", "run", "sandbox", "secret", "login", "install", "trust", "permission", "settings"),
    "effect": ("merge", "tag", "release", "publish", "deploy", "push", "delete", "write", "spend", "run"),
    "approach": (),
}
TEXT_MAX = 200  # characters of an `object` or a `scope`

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


class ClassError(ValueError):
    """A class or an action the server refuses; the text names what is allowed."""


@dataclass(frozen=True)
class Typed:
    """An ask's class and typed action, as the server holds them and the card carries them."""

    cls: str
    action: str = ""
    object: str = ""
    scope: str = ""


def check(cls: str, action: str) -> None:
    """Refuses a class that is none of the three, and an action not on its class's list (an
    `approach` has none), naming the list (ADR-021 point 3)."""
    if cls not in RANK:
        raise ClassError(f"class is one of {', '.join(CLASSES)}")
    if action not in ACTIONS[cls] and (action or ACTIONS[cls]):
        listed = ", ".join(ACTIONS[cls]) or "none (an approach ask names no action)"
        raise ClassError(f"action {action!r} is not on the list of class {cls}: {listed}")


def known(cls: str, action: str) -> bool:
    """Whether a reader knows this class and action; a reader that does not treats the ask as `host`."""
    try:
        check(cls, action)
    except ClassError:
        return False
    return True


def higher(a: str, b: str) -> str:
    """The higher of two classes; one a reader does not know counts as `host`."""
    ra, rb = RANK.get(a, RANK["host"]), RANK.get(b, RANK["host"])
    return CLASSES[max(ra, rb)]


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


def _declared(declared: str, action: str, obj: str, scope: str, question: bool) -> Typed | None:
    """What the agent declared, checked: its Typed, `approach` for a question without a class, None
    for an approval without one. Raises ClassError."""
    from .natsbus import card_text  # the card's own normalisation, so the approval binds what the card shows

    cls, action = declared.strip().lower(), action.strip().lower()
    obj, scope = card_text(obj, 10**6) or "", card_text(scope, 10**6) or ""
    _check_declared(cls, action, obj, scope)
    if not cls:
        return Typed("approach") if question else None
    return Typed(cls, action, obj, scope)


def _check_declared(cls: str, action: str, obj: str, scope: str) -> None:
    if len(obj) > TEXT_MAX or len(scope) > TEXT_MAX:
        raise ClassError(f"object and scope are at most {TEXT_MAX} characters")
    if cls and cls not in RANK:
        raise ClassError(f"ask_class is one of {', '.join(CLASSES)}")
    if (action or obj or scope) and cls in ("", "approach"):
        raise ClassError("action, object and scope need ask_class effect or host; an approach ask names none")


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
