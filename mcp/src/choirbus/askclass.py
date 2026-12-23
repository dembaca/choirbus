"""The class of an ask and its typed action (ADR-021 points 1 to 3, #1108; RT-6.11, RT-6.25).

An ask carries `class` (`approach`, `effect` or `host`), an `action` from its class's closed list,
and an `object` and a `scope` (what it acts on and how far it reaches), beside its free text. The
asking agent's own server sets the class: the agent declares it, the server **lifts** it by words of
a higher class (the floor, `askroute.FLOOR`, and the narrow words of `host` below) and never lowers
it; a declared `write` or `run` gives way to another action the ask asks for (#1379). A reader that meets a class or an action it does not know treats the ask as `host`.

Pure functions; the card (`natsbus.ask_card_v3`) and the signed approval (`approvals.py`) read these
words, and a test holds the lists together with ADR-021.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NamedTuple

from . import askwords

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
    "stop": ("effect", "run"),
    "plugin": ("host", "install"),
}
# A word that may mean something else (the "plugin docs"): it lifts, but not a specific action of `effect`.
DOUBTFUL = "plugin"
# The two actions of `effect` that say least: declared, they give way to another one the ask names.
WEAK = ("write", "run")
WORD_MAX = askwords.WORD_MAX
# The lift into `host` is narrow: only forms that are unambiguous. "key", "trust" and "settings" lift
# nothing on their own (the agent's declared class and action decide there). The German forms (#1379) stand
# behind the older ones, so that they name an action only where those name none.
HOST_WORDS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("sandbox", "sandbox", re.compile(r"\b(?:sandbox\w*|leav(?:e|ing) the sandbox)\b", re.I)),
    ("secret", "secret", re.compile(r"\b(?:secrets?|passwords?|credentials?|api[ -]?keys?|private keys?)\b", re.I)),
    ("login", "login", re.compile(r"\b(?:tokens?|log(?:s|ged|ging)?[ -]?in|logins?)\b", re.I)),
    ("install", "install", re.compile(r"\b(?:(?:un|re)?install\w*|installier\w*)\b", re.I)),
    ("permission", "permission", re.compile(r"\bpermission[ -]rules?\b", re.I)),
    ("secret", "secret", re.compile(r"\b(?:passw(?:orte?s?|örtern?)|kennw(?:orte?s?|örtern?)|zugangsdaten"
                                    r"|geheimnis(?:se[ns]?)?|api[ -]?schlüsseln?|private[mnrs]? schlüsseln?)\b", re.I)),
    # the agent's own login only: who else may log in is a question
    ("login", "login", re.compile(r"\b(?:mich|uns)\b[^.?!\n]{0,60}\b(?:anmelden|anzumelden|einloggen|einzuloggen)\b", re.I)),
    ("install", "install", re.compile(r"\bdeinstallier\w*\b", re.I)),
    ("permission", "permission", re.compile(r"\bberechtigungsregeln?\b", re.I)),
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


Named = tuple[askwords.Hit, ...]  # askroute.named: the floor's hits, those that ask for the act first


class Found(NamedTuple):
    """An action an ask names, the word that says so, and whether that word asks for the act."""
    cls: str
    action: str
    word: str
    asked: bool


def _host_words(*texts: str) -> list[Found]:
    return [Found("host", action, h.word, True) for name, action, rx in HOST_WORDS
            if (h := askwords.find(name, rx, *texts))]


def host_named(named: Named, *texts: str) -> list[Found]:
    """Every word of `host` the texts hold, wherever it stands: also one in a PR's title and a DOUBTFUL one,
    which lift no declared merge."""
    return [Found(*FLOOR_ACTION[h.name], h.word, h.asked) for h in named
            if FLOOR_ACTION.get(h.name, ("",))[0] == "host"] + _host_words(*texts)


def _found(declared: Typed, named: Named, *texts: str, titled: bool = False) -> list[Found]:
    """The actions an ask names: the floor's `install` first where it leads, the words of `host`, the
    floor's others. A DOUBTFUL word counts not against a specific declared action of `effect`, and no word
    of `host` against a declared merge where all of them stand in the PR's title (`titled`)."""
    specific = declared.cls == "effect" and declared.action not in WEAK
    floor = [Found(*FLOOR_ACTION[h.name], h.word, h.asked) for h in named
             if h.name in FLOOR_ACTION and not (specific and h.name == DOUBTFUL)]
    if titled and (declared.cls, declared.action) == ("effect", "merge"):
        return [f for f in floor if f.cls != "host"]
    host = _host_words(*texts)
    lead = 1 if named and named[0].name == "install" else 0
    return floor[:lead] + host + floor[lead:]


def _gives_way(declared: Typed, to: Found) -> bool:
    """Whether a declared action of `effect` gives way to another one of it that the ask asks for (#1379):
    only `write` and `run` do, and a `run` not to a `write`, which says no more. A specific declared
    action (`merge`, say) stays, whatever else is named."""
    weak = to.cls == declared.cls == "effect" and declared.action in WEAK
    return weak and to.asked and to.action not in (declared.action, "write")


def _setter(declared: Typed, named: Named, *texts: str, titled: bool = False) -> Found | None:
    """The word of the ask that sets its class or action in place of the declared one, None for none:
    the first of a higher class, or within `effect` the first a declared `write` or `run` gives way to."""
    found = _found(declared, named, *texts, titled=titled)
    top = max((f.cls for f in found), key=RANK.__getitem__, default="approach")
    if RANK[top] > RANK[declared.cls]:
        return next(f for f in found if f.cls == top)
    return next((f for f in found if _gives_way(declared, f)), None)


def lift(declared: Typed, named: Named, *texts: str, titled: bool = False) -> Typed:
    """The class an ask gets: the declared one, lifted (never lowered) by the floor's words and by the
    narrow words of `host`. A lift carries its action; `object` and `scope` stay the agent's. Within
    `effect` the declared action is kept, but for a `write` or `run`, which gives way to another action
    the ask asks for. Of several the first counts: words that ask for an act before those that only
    hold its name (askwords), then in the floor's order. `titled` (askroute.titled): the words of `host`
    stand in the title of the PR a declared merge names, and lift it not."""
    by = _setter(declared, named, *texts, titled=titled)
    return Typed(by.cls, by.action, declared.object, declared.scope) if by else declared


class SetNote(NamedTuple):
    """That the server set another class or action than declared, '' twice when it did not: for the
    asking agent (ask_human's result) and for the person (the first paragraph of the ask's context)."""
    agent: str = ""
    person: str = ""


def set_note(declared: Typed, named: Named, *texts: str, titled: bool = False) -> SetNote:
    """Which class and action the server set in place of the declared ones and by which word of the
    ask. The word is the ask's own text: short, without markup; all else is from the closed lists."""
    got = _setter(declared, named, *texts, titled=titled)
    if got is None:
        return SetNote()
    word = askwords.plain(got.word)
    was = f"your {declared.cls}/{declared.action}" if declared.action else "approach"
    agent = f'{got.cls}/{got.action}, not {was}: the ask says "{word}"'
    if got.cls == declared.cls:
        what, said = f"Action set by the server: {got.action}", declared.action
    else:
        what = f"Class and action set by the server: {got.cls}, {got.action}"
        said = f"{declared.cls}, {declared.action or 'no action'}"
    return SetNote(agent, f'{what} (from "{word}" in the ask; the agent said {said}).')


def delete_note(delete: str, action: str) -> str:
    """For the person: that the ask also asks for a delete (`delete`, its words) beside its action, which
    is what the card and a signed approval name; '' for no delete, or when it is the action."""
    if not delete or action == "delete":
        return ""
    return (f'The ask also names a delete ("{delete}"), which stands only in its text'
            + (f"; the ask's action is {action}." if action else "."))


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
            pinned: bool, texts: tuple[str, ...] = (), titled: bool = False) -> Typed | None:
    """The class the asking server sets for an ask_human call (ADR-021 points 2 and 3, RT-6.11 step 1):
    what the agent declared (`declared`, `action`, `obj`, `scope`), lifted by the floor's words (`named`)
    and those of `host`, never lowered. A `question` without a declared class is `approach`; an approval
    without one is none (unclassed, today's rules) on a host that pins nothing, and refused where it
    pins, since only a signed answer approves there. Raises ClassError, naming what is allowed."""
    base = _declared(declared, action, obj, scope, question)
    lifted = lift(base or Typed("approach"), named, *texts, titled=titled)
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
