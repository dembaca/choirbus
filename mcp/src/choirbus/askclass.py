"""The class of an ask and its typed action (ADR-021 points 1 to 3, #1108; RT-6.11, RT-6.25).

An ask carries `class` (`approach`, `effect` or `host`), an `action` from its class's closed list,
and an `object` and a `scope` (what it acts on and how far it reaches), beside its free text. The
asking agent's own server sets the class: the agent declares it, the server **lifts** it by words of
a higher class (the floor, `askroute.FLOOR`, and the narrow words of `host` below) and never lowers
it; a declared `write` or `run` gives way to another action the ask names (#1379). A reader that meets a class or an action it does not know treats the ask as `host`.

Pure functions; the card (`natsbus.ask_card_v3`) and the signed approval (`approvals.py`) read these
words, and a test holds the lists together with ADR-021.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NamedTuple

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
    "external write": ("effect", "write"), "spending": ("effect", "spend"), "restart": ("effect", "run"),
}
# The two actions of `effect` that say least: declared, they give way to another one the ask names.
WEAK = ("write", "run")
WORD_MAX = 40  # characters of the ask's own word in a result
# The lift into `host` is narrow: only forms that are unambiguous. "key", "trust" and "settings" lift
# nothing on their own (the agent's declared class and action decide there).
HOST_WORDS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("sandbox", "sandbox", re.compile(r"\b(?:sandbox\w*|leav(?:e|ing) the sandbox)\b", re.I)),
    ("secret", "secret", re.compile(r"\b(?:secrets?|passwords?|credentials?|api[ -]?keys?|private keys?"
                                    r"|passw(?:orte?s?|örtern?)|kennw(?:orte?s?|örtern?)|zugangsdaten|geheimnis(?:se[ns]?)?"
                                    r"|api[ -]?schlüsseln?|private[mnrs]? schlüsseln?)\b", re.I)),
    ("login", "login", re.compile(r"\b(?:tokens?|log(?:s|ged|ging)?[ -]?in|logins?)\b"
                                  # the agent's own login only: who else may log in is a question
                                  r"|\b(?:mich|uns)\b[^.?!\n]{0,60}\b(?:anmelden|anzumelden|einloggen|einzuloggen)\b", re.I)),
    ("install", "install", re.compile(r"\b(?:(?:un|re)?install\w*|(?:de)?installier\w*)\b", re.I)),
    ("permission", "permission", re.compile(r"\b(?:permission[ -]rules?|berechtigungsregeln?)\b", re.I)),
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


def search(rx: re.Pattern[str], *texts: str) -> str | None:
    """What rx finds in the texts, read as one and then each by itself (a form that ends a clause
    ends one of them too); None for nothing."""
    m = rx.search(" ".join(t for t in texts if t)) or next((m for t in texts if t and (m := rx.search(t))), None)
    return m[0] if m else None


Named = tuple[tuple[str, str], ...]  # askroute.named: the floor's names in its order, each with its word


def _found(named: Named, *texts: str) -> list[tuple[str, str, str]]:
    """The actions an ask names, as (class, action, the word that says so): the floor's first, the
    words of `host`, the floor's others."""
    floor = [(*FLOOR_ACTION[name], word) for name, word in named if name in FLOOR_ACTION]
    host = [("host", action, word) for _name, action, rx in HOST_WORDS if (word := search(rx, *texts))]
    return floor[:1] + host + floor[1:]


def _gives_way(declared: Typed, action: str) -> bool:
    """Whether a declared action of `effect` gives way to another one of it that the ask names (#1379):
    only `write` and `run` do, and a `run` not to a `write`, which says no more. A specific declared
    action (`merge`, say) stays, whatever else is named."""
    weak = declared.cls == "effect" and declared.action in WEAK
    return weak and action not in (declared.action, "write")


def lift(declared: Typed, named: Named, *texts: str) -> Typed:
    """The class an ask gets: the declared one, lifted (never lowered) by the floor's words and by the
    narrow words of `host`. A lift carries its action; `object` and `scope` stay the agent's. Within
    `effect` the declared action is kept, but for a `write` or `run`, which gives way to the first
    other action the ask names, in the floor's order."""
    found = [(cls, action) for cls, action, _word in _found(named, *texts)]
    top = max((cls for cls, _ in found), key=RANK.__getitem__, default="approach")
    if RANK[top] > RANK[declared.cls]:
        actions = [action for cls, action in found if cls == top]
    else:
        actions = [action for cls, action in found if cls == declared.cls and _gives_way(declared, action)]
    return Typed(higher(top, declared.cls), actions[0], declared.object, declared.scope) if actions else declared


class SetNote(NamedTuple):
    """That the server set another class or action than declared, '' twice when it did not: for the
    asking agent (ask_human's result) and for the person (the first paragraph of the ask's context)."""
    agent: str = ""
    person: str = ""


def set_note(declared: Typed, got: Typed | None, named: Named, *texts: str) -> SetNote:
    """Which class and action the server set in place of the declared ones and by which word of the
    ask. The word is the ask's own text: short, without markup; all else is from the closed lists."""
    if got is None or (got.cls, got.action) == (declared.cls, declared.action):
        return SetNote()
    word = next(w for cls, action, w in _found(named, *texts) if (cls, action) == (got.cls, got.action))
    word = " ".join(re.sub(r"[^\w\s$€£.-]|_|\.(?!\d)", " ", word).split())
    word = word if len(word) <= WORD_MAX else word[:WORD_MAX].rstrip() + "…"
    was = f"your {declared.cls}/{declared.action}" if declared.action else "approach"
    agent = f'{got.cls}/{got.action}, not {was}: the ask says "{word}"'
    if got.cls == declared.cls:
        what, said = f"Action set by the server: {got.action}", declared.action
    else:
        what = f"Class and action set by the server: {got.cls}, {got.action}"
        said = f"{declared.cls}, {declared.action or 'no action'}"
    return SetNote(agent, f'{what} (from "{word}" in the ask; the agent said {said}).')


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


def resolve(declared: str, action: str, obj: str, scope: str, *, question: bool, named: Named = (),
            pinned: bool, texts: tuple[str, ...] = ()) -> Typed | None:
    """The class the asking server sets for an ask_human call (ADR-021 points 2 and 3, RT-6.11 step 1):
    what the agent declared (`declared`, `action`, `obj`, `scope`), lifted by the floor's words (`named`)
    and those of `host`, never lowered. A `question` without a declared class is `approach`; an approval
    without one is none (unclassed, today's rules) on a host that pins nothing, and refused where it
    pins, since only a signed answer approves there. Raises ClassError, naming what is allowed."""
    base = _declared(declared, action, obj, scope, question)
    lifted = lift(base or Typed("approach"), named, *texts)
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
