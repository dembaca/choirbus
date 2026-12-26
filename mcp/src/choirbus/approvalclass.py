"""Which approval class an ask falls into and at which level an unsigned yes is enough for it (ADR-025's
amendment of 2026-12-23 "Signed approvals", points 4 to 6; RT-6.11 step 12, RT-6.56; #1379).

**Routine**, **Impact** and **Host** are the names of the console's page for this one setting. They are not
the class an ask declares (`askclass`: approach, effect, host) and change nothing of it: no ask is lifted,
refused or named otherwise because of a word in this file.

- **Routine** is a closed list of an action and its whole object, `scope` empty (`_FORMS`): filing or
  commenting on an issue, starting a CI run. Another act or a word for the host in the ask ends it.
- **Impact** is an `effect` ask with an action of IMPACT_ACTIONS that asks for no deletion, stop or restart
  beside it and holds no word for the host.
- **Host** is everything else, and every doubt.

A word for the host is one that lifts an ask to `host` or one of the wider list `_WIDER`, which only sorts
here. Everything the ask itself says is read for it, `where` too; not the context and the recommendation,
but behind a bare go-ahead (askroute.bare_go).

The words prove nothing: an agent may call an installation a merge in harmless words, and the yes then
approves a merge. Pure functions; the host's two decisions with them are in `waiver.py`.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from . import askclass, askroute, askwords, signedobj

ROUTINE, IMPACT, HOST = "routine", "impact", "host"
CLASSES = (ROUTINE, IMPACT, HOST)
LEVELS = signedobj.APPROVAL_LEVELS  # the strictest first
ALL, MOST, HOST_ONLY, OFF = LEVELS
# The approval classes an unsigned yes is enough for, per level; none for a level that is not here.
_ENOUGH: dict[str, tuple[str, ...]] = {ALL: (), MOST: (ROUTINE,), HOST_ONLY: (ROUTINE, IMPACT), OFF: CLASSES}
# `run`, `write` and `delete` may touch the person's machine, and the ask does not tell (point 5).
IMPACT_ACTIONS = frozenset({"merge", "tag", "release", "publish", "deploy", "push", "spend"})

# --- Routine: the forms (point 4) ---------------------------------------------------------------------
_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
_REPO = rf"{_NAME}(?:/{_NAME}){{0,3}}"
_REF = r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}"
_FORMS: dict[str, re.Pattern[str]] = {
    "write": re.compile(rf"new issue in {_REPO}|comment on issue {_REPO}#[1-9][0-9]{{0,9}}"),
    "run": re.compile(rf"CI run {_NAME} in {_REPO} at {_REF}"),
}
# What the server's list of acts (askroute.FLOOR) calls the act of a form itself: any other hit is another act.
_OWN_ACT: dict[str, frozenset[str]] = {"write": frozenset({"external write"}), "run": frozenset()}

# Under `run` and `delete`, so Host, also when an ask with another action asks for one beside it.
_ENDS = frozenset({"delete", "stop", "restart"})

# --- Host: the words (point 5) --------------------------------------------------------------------------
# The names in askroute.FLOOR that lift an ask to `host`, also where the word only holds the name.
_FLOOR_HOST = frozenset(name for name, (cls, _) in askclass.FLOOR_ACTION.items() if cls == "host")
# The wider list. It sorts Host from Impact and does nothing else; a hit too many costs one signature.
_WIDER: tuple[re.Pattern[str], ...] = tuple(re.compile(rx, re.I) for rx in (
    # the machine
    r"\b(?:\w*machines?|laptops?|computers?|workstations?|desktops?|macs?|macbooks?|macos|pcs?|devices?|hosts?|localhost"
    r"|local(?:ly)?|\w*maschinen?|\w*rechners?|\w*geräte?[ns]?|lokal\w*|betriebssystem\w*|operating system)\b",
    r"\b(?:disks?|hard drives?|file ?systems?|\w*festplatten?|\w*dateisysteme?|firewalls?|vpns?|bios|kernel)\b",
    r"\b(?:browsers?|screen ?locks?|\w*bildschirmsperren?|ruhezustand\w*|sleep mode|anti ?virus|virenscann\w*|(?:un)?mount(?:s|ed|ing)?"
    r"|folders?|director(?:y|ies)|\w*ordners?|\w*verzeichnis\w*)\b",
    # what runs with rights, by itself or at a start
    r"\b(?:sudo|doas|chmod|chown|chflags|launchctl|launchd|launch ?agents?|systemctl|systemd|crontabs?|cron|cron ?jobs?"
    r"|daemons?|autostart|login items?|reboot\w*|shut(?:ting)? ?down|(?:he)?runter(?:zu)?fahren|(?:as|als) root)\b",
    r"\b(?:shells?|terminals?|bash|zsh|homebrew|brew|registry editor|kill(?:ing|all)?|harness(?:es)?)\b",
    r"\b(?:commands?|\w*befehle?[ns]?|admin(?:istrator)?s?|remote access|fernzugriff\w*|apt|dns|trash|papierkorb\w*)\b",
    r"\b(?:git ?)?hooks?\b",
    # settings, trust, rights
    r"\b(?:settings?|preferences|dot ?files?|config(?:uration)? files?|env(?:ironment)? var(?:iable)?s?|\w*einstellung(?:en)?"
    r"|konfigurationsdatei(?:en)?|umgebungsvariablen?)\b",
    r"\b(?:trust\w*|\w*vertrau\w*|pins?|pinned|pinning|(?:an)?ge?pinnt|(?:an)?pinnen)\b",
    r"\b(?:permissions?|privileges?|\w*berechtig\w*|\w*rechten?|allow ?lists?|deny ?lists?)\b",
    r"\b(?:\w*keys?|key ?(?:chains?|rings?)|\w*schlüsseln?|schlüsselbund\w*|certificates?|zertifikate?[ns]?)\b",
    # a path at the machine, a file of the home, the bus's own names
    r"(?<![\w~])~[\w.-]*/|\$\{?HOME\b|%\w+%",
    r"(?<![\w.:/-])/(?:Users|home|root|etc|usr|opt|var|private|Library|Applications|System|s?bin|tmp|dev|Volumes)\b",
    r"(?<![\w/])\.(?:ssh|gnupg|aws|kube|docker|claude|codex|config|local|env|netrc|npmrc|pypirc|gitconfig|profile"
    r"|bash\w*|zsh\w*)\b|\b[A-Z]:\\",
    r"(?<![A-Za-z0-9])(?:CB|MM)_",
))
# Letters of Latin script that do not come apart into an ASCII letter and an accent.
_LATIN = frozenset("ßæœøđðłþ")


def enough(level: str, approval: str) -> bool:
    """Whether at `level` an unsigned yes is enough for the approval class; never for an unknown one."""
    return approval in _ENOUGH.get(level, ())


def stricter(a: str, b: str) -> str:
    """The stricter of two levels, `all` when either is unknown."""
    return LEVELS[min(LEVELS.index(a), LEVELS.index(b))] if a in LEVELS and b in LEVELS else ALL


def classify(declared: askclass.Typed, held: askclass.Typed | None, read: tuple[str, ...], said: tuple[str, ...]) -> str:
    """The approval class of an ask. `declared` is what the agent passed, `held` what the server made of it
    (askclass.resolve); `read` are the texts the server reads the class from (server._floor_texts: also what
    a bare go-ahead points at), `said` the need, the decision and the answers. In doubt HOST."""
    if held is None or held.cls != "effect":
        return HOST
    every = _variants((*read, *said, declared.object, declared.scope, held.object, held.scope))
    if every is None or _lifts(every):
        return HOST
    if _routine(declared, held):
        return ROUTINE if _only_the_form(held, (*read, *said)) else HOST
    return IMPACT if _impact(declared, held) and not (_wider(every) or _ends(every)) else HOST


def line(level: str, approval: str, held: askclass.Typed, ends: str = "") -> str:
    """What the host writes at an ask whose unsigned approval is enough (point 6). A Routine object names
    its act itself ("comment on issue …"); before an Impact one stands its action, behind it the scope, which
    the ask shows nowhere else. `ends`: the day the setting ends, where it ends soon (#1493); it stands before
    the ask's own words, which could name a day of their own."""
    enough_here = "Your approval here is enough" + (f" until {ends}" if ends else "")
    if level == OFF:
        return f"{enough_here}, without a signature."
    what = shown(held.object if approval == ROUTINE else f"{held.action} {held.object}")
    if scope := shown(held.scope):
        what += f" (scope: {scope})"  # bounded by itself, so that a long object cuts none of it
    return f"{enough_here}. It approves only: {what}"


def shown(text: str) -> str:
    """An ask's own words inside a line of the host's: one line, at most an action and an object long, no
    invisible character, no mention, no markup that could hide or restyle a part of it."""
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c for c in text)
    text = re.sub(r"[`*~|<>\[\]\\]|(?<!\w)_|_(?!\w)", " ", text)
    text = re.sub(r":(?=[\w+-]+:)|(?<!\w)@+", " ", text)  # an emoji's name, a mention
    text = " ".join(text.split())
    most = askclass.TEXT_MAX + 10
    return text if len(text) <= most else text[:most].rstrip() + "…"


# --- the parts ------------------------------------------------------------------------------------------

def _routine(declared: askclass.Typed, held: askclass.Typed) -> bool:
    """Exactly as declared (the server set nothing, the card's normalisation changed nothing), no scope,
    and the whole object one of the action's forms."""
    form = _FORMS.get(held.action)
    return form is not None and declared == held and not held.scope and form.fullmatch(held.object) is not None


def _impact(declared: askclass.Typed, held: askclass.Typed) -> bool:
    """One of the listed actions, which the server did not put in place of a declared `write` or `run`."""
    return held.action in IMPACT_ACTIONS and declared.action not in askclass.WEAK


Texts = tuple[tuple[str, ...], ...]


def _only_the_form(held: askclass.Typed, texts: tuple[str, ...]) -> bool:
    """Whether the texts name no other act and hold no word of the wider list. The object, a fixed form of
    nothing but names ("comment on issue org/settings#5"), is not read for the wider list."""
    beside = _variants(t for t in texts if t != held.object)
    return not _other_act(held.action, _variants(texts)) and beside is not None and not _wider(beside)


def _other_act(action: str, read: Texts | None) -> bool:
    """Whether the texts name another act than the form's own, asked for or only by its name."""
    own = _OWN_ACT[action]
    return read is None or any(name not in own and askwords.find(name, rx, *texts)
                               for name, rx in askroute.FLOOR for texts in read)


def _lifts(every: Texts) -> bool:
    """Whether a word stands there that lifts an ask to `host`, also one that only holds the name."""
    rules = [(name, rx) for name, _action, rx in askclass.HOST_WORDS]
    rules += [(name, rx) for name, rx in askroute.FLOOR if name in _FLOOR_HOST]
    return any(askwords.find(name, rx, *texts) for name, rx in rules for texts in every)


def _wider(every: Texts) -> bool:
    """Whether a word of the wider list stands there, which only sorts Host from Impact."""
    return any(rx.search(t) for rx in _WIDER for texts in every for t in texts)


def _ends(every: Texts) -> bool:
    """Whether the texts ask for a deletion, a stop or a restart; one only told of ("the deleted file", "which
    removes the old flag") is none (askwords)."""
    hits = (askwords.find(name, rx, *texts) for name, rx in askroute.FLOOR if name in _ENDS for texts in every)
    return any(h is not None and h.asked for h in hits)


def _variants(texts: Iterable[str]) -> Texts | None:
    """The texts as the word lists read them: as they stand, without markup and `_`, and without accents, so
    that `**`, an invisible character or an accent inside a word hides none. None for a letter of another
    script, which can look like a Latin one: such an ask cannot be judged."""
    plain = tuple(_plain(t) for t in texts if t.strip())
    bare = tuple(re.sub(r"[*`~\\]", "", t).replace("_", " ") for t in plain)
    folded = tuple(_fold(t) for t in bare)
    return None if any(map(_foreign, "".join(folded))) else (plain, bare, folded)


def _foreign(c: str) -> bool:
    return c.isalpha() and not c.isascii() and c.lower() not in _LATIN


def _plain(text: str) -> str:
    """Compatibility forms made plain, invisible characters and loose accents out, one space between words."""
    text = unicodedata.normalize("NFKC", text)
    return " ".join("".join(c for c in text if unicodedata.category(c) not in ("Cf", "Mn", "Me")).split())


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
