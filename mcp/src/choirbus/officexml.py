"""The XML of an Office file's parts, told by local names (RT-6.23 step 5). Part of `ooxml`; runs in
the reader's own process only (`doctext`).

An Office program ignores what stands in a namespace it does not know, so a document can hold anything
there without a person seeing it. Such an element is passed over with all it holds, and an attribute
counts only where the format has it: neither can switch a mark off or stand for one of the format's own.
Of alternatives (`mc:AlternateContent`) the one an Office program shows is told, no other."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple
from xml.parsers import expat

from .docout import Refused

DEPTH_MAX = 256  # nested XML elements
Attrs = dict[str, str]
ON, OFF = ("1", "true", "on"), ("0", "false", "off")

_OPEN = "http://schemas.openxmlformats.org/"  # the usual, "transitional" files
_STRICT = "http://purl.oclc.org/ooxml/"
_MS = "http://schemas.microsoft.com/office/"
_ALTERNATIVES = _OPEN + "markup-compatibility/2006}"
_EITHER, _CHOICES = _ALTERNATIVES + "AlternateContent", (_ALTERNATIVES + "Choice", _ALTERNATIVES + "Fallback")
_WORD = (_OPEN + "wordprocessingml/2006/main", _STRICT + "wordprocessingml/main")

# The namespaces whose elements all count, with the formats that know them: w, x, p; - is the package's.
_KNOWN = {
    _WORD[0]: "w", _WORD[1]: "w",
    _OPEN + "spreadsheetml/2006/main": "x", _STRICT + "spreadsheetml/main": "x", _MS + "excel/2006/2": "x",  # 2007's beta
    _OPEN + "presentationml/2006/main": "p", _STRICT + "presentationml/main": "p",
    _OPEN + "drawingml/2006/wordprocessingDrawing": "w", _STRICT + "drawingml/wordprocessingDrawing": "w",
    _OPEN + "drawingml/2006/spreadsheetDrawing": "x", _STRICT + "drawingml/spreadsheetDrawing": "x",
    **{f"{_OPEN}drawingml/2006/{x}": "wxp" for x in ("main", "picture", "chart", "diagram", "lockedCanvas")},
    **{f"{_STRICT}drawingml/{x}": "wxp" for x in ("main", "picture", "chart", "diagram", "lockedCanvas")},
    _OPEN + "officeDocument/2006/math": "wxp", _STRICT + "officeDocument/math": "wxp",
    "urn:schemas-microsoft-com:vml": "wxp", "urn:schemas-microsoft-com:office:office": "wxp",
    "urn:schemas-microsoft-com:office:word": "w", "urn:schemas-microsoft-com:office:excel": "x",
    "urn:schemas-microsoft-com:office:powerpoint": "p",
    _OPEN + "package/2006/content-types": "-", _OPEN + "package/2006/relationships": "-",
}
# Microsoft's extensions: the formats that know them, and the few elements that count. The others are
# told without a name, since some are called like one of the format's own (x15:workbookPr).
_SYMBOLS = _MS + "word/2015/wordml/symex"
_EXTENSIONS = {
    _SYMBOLS: ("w", "symEx"),
    **{_MS + x: ("w", "") for x in ("word/2010/wordprocessingDrawing", "word/2012/wordprocessingDrawing", "word/2012/wordml",
                                    "word/2018/wordml")},
    **{_MS + x: ("w", "contentPart") for x in ("word/2010/wordml", "word/2010/wordprocessingInk")},
    **{_MS + f"word/2010/wordprocessing{x}": ("w", "wsp grpSp graphicFrame cNvPr contentPart")
       for x in ("Shape", "Group", "Canvas")},
    **{_MS + x: ("x", "") for x in (
        "excel/2006/main", "spreadsheetml/2009/9/ac", "spreadsheetml/2010/11/ac", "spreadsheetml/2010/11/main",
        "spreadsheetml/2011/1/ac", "spreadsheetml/2014/revision", "spreadsheetml/2018/calcfeatures")},
    _OPEN + "spreadsheetml/2006/main/v2": ("x", ""),
    _MS + "spreadsheetml/2009/9/main": ("x", "dataValidation"),
    _MS + "spreadsheetml/2018/threadedcomments": ("x", "text"),
    _MS + "excel/2010/spreadsheetDrawing": ("x", "contentPart"),
    **{_MS + f"powerpoint/{x}/main": ("p", "") for x in ("2012", "2015/09", "2018/8")},
    _MS + "powerpoint/2010/main": ("p", "contentPart"),
    **{_MS + x: ("wxp", "") for x in ("drawing/2012/main", "drawing/2014/main", "drawing/2016/SVG/main",
                                      "drawing/2017/decorative")},
    _MS + "drawing/2010/main": ("wxp", "compatExt"),
    _MS + "drawing/2010/slicer": ("wxp", "slicer"), _MS + "drawing/2012/timeslicer": ("wxp", "timeslicer"),
    _MS + "drawing/2014/chartex": ("wxp", "chart"), _MS + "drawing/2015/9/8/chartex": ("wxp", "chart"),
}


# Known, but no reason to choose an alternative: an emoji (w16se:symEx) names its character by a number,
# and the fallback has the character itself.
_UNREAD = {_SYMBOLS}

# The elements that count, by namespace; None: all.
_COUNT: dict[str, frozenset[str] | None] = {
    **dict.fromkeys(_KNOWN), **{x: frozenset(tags.split()) for x, (_, tags) in _EXTENSIONS.items()}}


class Xml:
    """What a part's elements are told to, by their local names; this one ignores them."""

    def start(self, tag: str, attrs: Attrs) -> None: ...

    def end(self, tag: str) -> None: ...

    def text(self, data: str) -> None: ...

    def unknown(self) -> None:
        """An element that was passed over held text."""


class Each(Xml):
    """Calls back at each element's start: enough for the parts that only list things."""

    def __init__(self, see: Callable[[str, Attrs], None]) -> None:
        self._see = see

    def start(self, tag: str, attrs: Attrs) -> None:
        self._see(tag, attrs)


@dataclass
class _Alternatives:
    told: bool = False  # one of them was
    unread: bool = False  # one that was not held text


class _Rules(NamedTuple):
    """How the elements of a part are read, by the namespace of its first one."""

    spaces: dict[str, frozenset[str] | None]  # those its format knows; None: all their elements count
    relationships: str  # the prefix of a relationship's attribute


def _formats(space: str) -> str:
    return _KNOWN.get(space) or _EXTENSIONS.get(space, ("",))[0]


@lru_cache(64)
def _rules(first: str) -> _Rules:
    strict = first.startswith(_STRICT)
    other = _OPEN if strict else _STRICT  # a file is one or the other
    formats = set(_formats(first))
    if not formats:
        raise ValueError("a part of an unknown namespace")
    relationships = _STRICT + "officeDocument/relationships" if strict else _OPEN + "officeDocument/2006/relationships"
    known = [x for x in _COUNT if formats & set(_formats(x)) and not x.startswith(other)]
    return _Rules({x: _COUNT[x] for x in known}, relationships + "}")


class _Reader:
    """Tells one part's elements to `to`."""

    def __init__(self, to: Xml) -> None:
        self._to = to
        self._depth = 0
        self._passed = 0  # how deep in an element that is passed over,
        self._held = False  # whether it holds text,
        self._choice = False  # and whether it is an alternative not chosen
        self._rules: _Rules | None = None
        self._names: dict[str, str | None] = {}
        self._prefixes: dict[str | None, list[str]] = {}
        self._around: list[_Alternatives] = []

    def start(self, tag: str, raw: Attrs) -> None:
        self._depth += 1
        if self._depth > DEPTH_MAX:
            raise Refused("its XML is nested too deep")
        name = None if self._passed else self._name(tag, raw)
        if name is None:
            self._pass(tag)
        else:
            self._to.start(name, self._attrs(tag, raw))

    def _pass(self, tag: str) -> None:
        if not self._passed:
            self._held, self._choice = False, bool(self._around) and tag in _CHOICES
        self._held |= tag == _SYMBOLS + "}symEx"  # a character, though not as text
        self._passed += 1

    def end(self, tag: str) -> None:
        self._depth -= 1
        if self._passed:
            self._passed -= 1
            self._over()
            return
        if tag == _EITHER:
            self._unread(self._around.pop())
        self._to.end(self._names.get(tag) or "")

    def _over(self) -> None:
        """What was passed over may end here: one that is not a mere alternative and held text is told of."""
        if self._passed or not self._held:
            return
        if self._choice:
            self._around[-1].unread = True
        else:
            self._to.unknown()

    def _unread(self, ended: _Alternatives) -> None:
        """Alternatives none of which was told: their text stands nowhere else."""
        if ended.unread and not ended.told:
            self._to.unknown()

    def text(self, data: str) -> None:
        if not self._passed:
            self._to.text(data)
        elif not self._held:
            self._held = bool(data.strip())

    def declare(self, prefix: str | None, space: str | None) -> None:
        self._prefixes.setdefault(prefix, []).append(space or "")

    def undeclare(self, prefix: str | None) -> None:
        self._prefixes[prefix].pop()

    def _name(self, tag: str, raw: Attrs) -> str | None:
        """The element's local name, "" for one that means nothing here, None to pass it over."""
        if tag.startswith(_ALTERNATIVES):
            return self._alternative(tag.rpartition("}")[2], raw)
        if tag not in self._names:
            self._names[tag] = self._told(*tag.rpartition("}")[::2])
        return self._names[tag]

    def _told(self, space: str, local: str) -> str | None:
        if self._rules is None:
            self._rules = _rules(space)
        if space not in self._rules.spaces:
            return None
        tags = self._rules.spaces[space]
        return local if tags is None or local in tags else ""

    def _alternative(self, local: str, raw: Attrs) -> str | None:
        """The first choice whose needs the format knows is told, else the fallback."""
        if self._rules is None:
            raise ValueError("a part that begins with alternatives")
        if local == "AlternateContent":
            self._around.append(_Alternatives())
            return ""
        if not self._undecided() or not self._fits(local, raw):
            return None
        self._around[-1].told = True
        return ""

    def _undecided(self) -> bool:
        return bool(self._around) and not self._around[-1].told

    def _fits(self, local: str, raw: Attrs) -> bool:
        needs = raw.get("Requires", "").split()
        return local == "Fallback" or (bool(needs) and all(map(self._knows, needs)))

    def _knows(self, prefix: str) -> bool:
        space = (self._prefixes.get(prefix) or [""])[-1]
        return self._rules is not None and space in self._rules.spaces and space not in _UNREAD

    def _attrs(self, tag: str, raw: Attrs) -> Attrs:
        """The attributes the format has, a relationship's as `r:<name>`. Word's own are qualified,
        those of every other namespace are not; the same name written the other way is no attribute."""
        space = tag.rpartition("}")[0]
        own = space + "}" if space in _WORD else ""
        links = self._rules.relationships if self._rules else ""
        out = {}
        for name, value in raw.items():
            before, brace, local = name.rpartition("}")
            if before + brace == own:
                out[local] = value
            elif before + brace == links:
                out["r:" + local] = value
        return out


def _dtd(*_: object) -> None:
    raise Refused("its XML has a DTD")


def parse(data: bytes, to: Xml, final: bool = True) -> None:
    """Tell one XML part to `to`, or its beginning when these are not its final bytes. A DTD is refused as it
    begins, before any entity is declared."""
    parser, reader = expat.ParserCreate(namespace_separator="}"), _Reader(to)
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = _dtd
    parser.StartNamespaceDeclHandler, parser.EndNamespaceDeclHandler = reader.declare, reader.undeclare
    parser.StartElementHandler, parser.EndElementHandler = reader.start, reader.end
    parser.CharacterDataHandler = reader.text
    parser.Parse(data, final)


class _Found(Exception):
    """The first element is there: no need to read on."""


class _Root(Xml):
    """The first element's attributes."""

    def __init__(self) -> None:
        self.attrs: Attrs | None = None

    def start(self, tag: str, attrs: Attrs) -> None:
        self.attrs = attrs
        raise _Found


def root(data: bytes, final: bool) -> Attrs | None:
    """The attributes of a part's first element, None when it does not come in these bytes."""
    first = _Root()
    try:
        parse(data, first, final)
    except _Found:
        pass
    return first.attrs


def whole(text: str | None, other: int) -> int:
    """A number the file states, `other` when it is none."""
    try:
        return int(text or "")
    except ValueError:
        return other


def real(text: str | None, other: float) -> float:
    try:
        return float(text or "")
    except ValueError:
        return other
