"""What of a text is code beyond doubt, and how Mattermost reads the rest (RT-6.11 step 13, #1562).

The mention and link guards leave only unambiguous code as written; whatever might be read as
text is guarded, so one `@` too many rather than one too few. The bridge's copy is
services/bridge/internal/linkguard/code.go; tests/vectors/mentions.json holds both to it.

Mattermost has two parsers, the server's (mentions) and the webapp's, `marked` (what people
see, links included). Code is what both read as code.

Code is:
- a fence at line start, closed by the same character at least as long; one that nothing
  closes is none, since the webapp reads it as text where no line break ends the post;
- an indented fence, only if closed at its own indent with no less indented line before, and,
  from four spaces on, inside a list item;
- a code span within one line, with no link, `<…>`, address and no leftover or escaped
  backtick earlier in the same paragraph, none right behind what may start a URL, no `|`
  in it where the line may be a table's row, and no emphasis or strikethrough that opens
  before it and closes inside it.
A fence is in doubt where the parsers may see another block start: a tilde in its info, a
quote or a list that may hold it, a table, an HTML block or a long definition above it. A
line that closes a fence for one parser only ends the code before it. After either, no later
fence is trusted, and after an HTML block's start no span either. Indented code blocks are
not code here.
"""

from __future__ import annotations

import re
from html.entities import html5

_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)?")
# A fence line: no backtick may follow the run. [1] indent, [2] the run.
# The run and the rest are possessive: a long run before a backtick is tried once.
_OPEN = re.compile(r"([ \t]*)(`{3,}+|~{3,}+)[^`]*+")
# A fence right after a list marker: its block lives in the list item.
# `\d` and `\s` are ASCII only here, as in the bridge's patterns.
_IN_ITEM = re.compile(r"[ \t]*+(?:(?:[-+*]|\d{1,9}[.)])[ \t]++)++(?:`{3,}+|~{3,}+)[^`]*+", re.ASCII)
_ITEM = re.compile(r" {0,3}(?:[-+*]|(\d{1,9})[.)]) {1,4}(?=[^ \t])", re.ASCII)
# The same as the webapp reads a line (`_flat`): a fence, a quote, a list item, an HTML block.
_WEB_OPEN = re.compile(r" {0,3}(?:`{3,}+|~{3,}+)[^`~]*+")
_QUOTE = re.compile(r" *+(?:(?:[-+*]|\d++\.) ++)*+>", re.ASCII)
_MARKER = re.compile(r"( *+)(?:[-+*]|\d++\.) ", re.ASCII)
_HTML = re.compile(r" *+(?:(?:[-+*]|\d++\.|>) *+)*+<(!--|\w++(?!:/))", re.ASCII)
# The tags that start no HTML block for the webapp.
_INLINE = frozenset("a em strong small s cite q dfn abbr data time code var samp kbd sub sup i b u "
                    "mark ruby rt rp bdi bdo span br wbr ins del img".split())
# A line that may be a definition: it ends a list for the webapp.
_DEFINES = re.compile(r"[ \t\xa0]*+\[(?:[^\]]*+$|.*?\]:)")
# The webapp takes U+2424 as a line break and drops U+FFFC, the server neither: nothing from
# such a line on is beyond doubt.
_WEB_ODD = re.compile("[\u2424\ufffc]")
# What may take a later backtick: a link, a `<…>` form, an address.
_TAKES = re.compile(r"://|www\d{0,3}\.|<(?! )|\](?=[(\[])", re.I | re.ASCII)
# What the bridge's TrimSpace takes: Python's `str.strip` takes U+001C to U+001F too.
_SPACE = "".join(c for c in map(chr, range(0x3001)) if c.isspace() and not "\x1c" <= c <= "\x1f")
# A vertical tab or form feed: Mattermost cuts a paragraph that starts with one short at its
# end, which joins lines. The guards make each a space first.
_CUTS = str.maketrans("\v\f", "  ")
ESCAPABLE = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
REFERENCE = re.compile(r"&(#[0-9]{1,8}|#[xX][0-9a-fA-F]{1,8}|[a-zA-Z][a-zA-Z0-9]{0,31});")


def _indent(line: str) -> int:
    head = line[:len(line) - len(line.lstrip(" \t"))]
    return len(head) + 3 * head.count("\t")


def _flat(line: str) -> str:
    """`line` as the webapp reads its blanks."""
    return line.replace("\xa0", " ").replace("\t", "    ")


def _web_closes(line: str, run: str) -> bool:
    """`line` closes the fence `run` for the webapp."""
    flat = _flat(line)
    web = flat.lstrip(" ")
    return len(flat) - len(web) <= 3 and web.startswith(run) and not web[len(run):].lstrip("`~").strip(" ")


def _closes(line: str, run: str) -> bool | None:
    """`line` closes the fence `run`: True for both parsers, False for neither, None where
    they differ."""
    bare = line.lstrip(" \t")
    server = (_indent(line) <= 3 and bare.startswith(run)
              and not bare[len(run):].strip(_SPACE).strip(run[0]))
    return server if server == _web_closes(line, run) and not _WEB_ODD.search(line) else None


def _html(flat: str) -> bool:
    """The line may open an HTML block, which takes fence lines for the webapp."""
    m = _HTML.match(flat)
    return m is not None and m[1] not in _INLINE


# What may stand around words to emphasise or strike them: the webapp pairs it before it
# reads code, so a pair may close over a backtick.
_DELIMITERS = frozenset("*_~")


def _delimiter(line: str, i: int) -> tuple[int, tuple[str, ...], bool, bool]:
    """The run of `*`, `_` or `~` at i: its end, what it counts as (one or two of the mark),
    and whether it may open and close. `_` does neither inside a word; a single `~` is text."""
    mark = line[i]
    end = i + 1
    while end < len(line) and line[end] == mark:
        end += 1
    before, after = line[i - 1] if i else " ", line[end] if end < len(line) else " "
    sizes = (2,) if mark == "~" else (1, 2) if end - i > 2 else (end - i,)
    keys = tuple(mark * n for n in sizes if end - i >= n)
    opens = not (after.isspace() or mark == "_" and before.isalnum())
    closes = not (before.isspace() or mark == "_" and after.isalnum())
    return end, keys, opens, closes


def _escapes(text: str, i: int) -> bool:
    """The backslash at i takes the character after it."""
    return text[i] == "\\" and i + 1 < len(text) and text[i + 1] in ESCAPABLE


class _Scan:
    def __init__(self, text: str) -> None:
        self.text = text
        found = [m for m in _LINE.finditer(text) if m.end() > m.start()]
        self.starts = [m.start() for m in found]
        self.lines = [m.group(0).rstrip("\r\n") for m in found]
        self.piped = ["|" in line for line in self.lines]  # looked for once: a line has many spans
        self.out: list[tuple[int, int]] = []
        self.no_fence = False  # a fence line was in doubt: no later one is trusted
        self.in_item = False  # a list item holds a fence: no indented one until the item ends
        self.tainted = False  # the paragraph holds what may take a backtick
        self.open: set[str] = set()  # the emphasis and strikethrough the paragraph has open
        # what may hold a later fence for the webapp: a quote; a list, by its markers' indent
        self.quoted = False
        self.marker = -1
        self.raw = False  # an HTML block may run from here on, over empty lines too
        self.bracket = -1  # the next `]` found, each looked for once
        # by where a list item's text starts: its last line, and the least indent after it
        self.items: dict[int, tuple[int, int]] = {}
        self.noted = 0  # the lines `items` holds

    def run(self) -> list[tuple[int, int]]:
        i = 0
        while i < len(self.lines):
            i = self._line(i)
        return self.out

    def _line(self, i: int) -> int:
        line = self.lines[i]
        if not line.strip(" \t"):
            # the webapp goes on with a paragraph over a line of blanks
            self.tainted = self.raw or self.tainted and bool(line)
            if not line:
                self.open.clear()
            return i + 1
        if line[0] not in " \t":
            self.in_item = False
        flat = _flat(line)
        self._held(i, flat)
        m = _OPEN.fullmatch(line)
        if not m and _WEB_OPEN.fullmatch(flat):
            self.no_fence = True
        if m and not self.no_fence:
            last = None if self._disputed(i, m) else self._closing(i, m[1], m[2])
            if last is not None:
                return self._fence(i, last)
            self.no_fence = True
        elif _IN_ITEM.fullmatch(line):
            self.in_item = True
        self._spans(i)
        return i + 1

    def _held(self, i: int, flat: str) -> None:
        """Note what the line opens that may hold a later fence for the webapp."""
        if i and not self.lines[i - 1] and not flat.startswith(" "):
            self.quoted, self.marker = False, -1
        self.quoted = self.quoted or bool(_QUOTE.match(flat))
        if m := _MARKER.match(flat):
            self.marker = max(self.marker, len(m[1]))
        if _html(flat) or _WEB_ODD.search(flat):
            self.raw = self.tainted = True
        if self.raw or self._long_label(i, flat):
            self.no_fence = True

    def _long_label(self, i: int, flat: str) -> bool:
        """A definition whose label runs over lines, which takes them for the webapp."""
        if not flat.lstrip(" ").startswith("[") or "]" in flat:
            return False
        if self.bracket < self.starts[i]:
            found = self.text.find("]", self.starts[i])
            self.bracket = len(self.text) if found < 0 else found
        return self.text.startswith("]:", self.bracket)

    def _disputed(self, i: int, m: re.Match[str]) -> bool:
        """The parsers may not both start a block at this fence line."""
        line = self.lines[i]
        if "~" in line[m.end(2):] or self.quoted or len(m[1]) <= self.marker:
            return True
        return bool(i) and self.piped[i] and self.piped[i - 1]  # a table's row

    def _closing(self, i: int, head: str, run: str) -> int | None:
        return self._indented(i, head, run) if head else self._top(i, run)

    def _fence(self, first: int, last: int) -> int:
        end = self.starts[last] + len(self.lines[last])
        self.out.append((self.starts[first], end))
        self.tainted = False
        self.open.clear()
        return last + 1

    def _top(self, i: int, run: str) -> int | None:
        """The last line of a fence at line start: its closing one, or the one before a line
        that closes it for one parser only; None where the webapp finds no closing line."""
        for j in range(i + 1, len(self.lines)):
            shut = _closes(self.lines[j], run)
            if shut is None:
                self.no_fence = True
                later = (self.lines[k] for k in range(j, len(self.lines)))
                return j - 1 if any(_web_closes(line, run) for line in later) else None
            if shut:
                return j
        return None

    def _indented(self, i: int, head: str, run: str) -> int | None:
        """The closing line of an indented fence, None where it is in doubt."""
        width = len(head)
        if self._in_doubt(i, head):
            return None
        for j in range(i + 1, len(self.lines)):
            line = self.lines[j]
            if _WEB_ODD.search(line) or self.marker >= 0 and _DEFINES.match(line):
                return None
            if not line.strip(" \t"):
                continue
            at = _indent(line)
            if at < width:
                return None
            shut = at <= width + 3 and _closes(line.lstrip(" \t"), run)
            if shut is not False:
                return j if shut and at == width else None
        return None

    def _in_doubt(self, i: int, head: str) -> bool:
        """An indented fence on line i that is not trusted whatever follows."""
        if self.in_item or "\t" in head:
            return True
        return len(head) > 3 and not self._item_holds(i, len(head))

    def _item_holds(self, i: int, width: int) -> bool:
        """A list item above holds line i, its text at most three spaces left of `width`."""
        self._note(i)
        near = max((line, at, low) for at, (line, low) in self.items.items() if at <= width) if any(
            at <= width for at in self.items) else None
        if not near:
            return False
        _, at, low = near
        return width - at <= 3 and min(low, width) >= at

    def _note(self, upto: int) -> None:
        """Take the lines before `upto` into `items`, each once: a walk back from every
        fence would read a long list again and again."""
        for j in range(self.noted, upto):
            line = self.lines[j]
            if not line.strip(" \t"):
                continue
            indent = _indent(line)
            self.items = {at: (seen, min(low, indent)) for at, (seen, low) in self.items.items()}
            if at := self._item_text(j):
                self.items[at] = (j, 1 << 30)
        self.noted = max(self.noted, upto)

    def _item_text(self, j: int) -> int:
        """Where the text of the list item on line j starts, 0 where none starts there.
        "2." does not interrupt a paragraph, so it may be one of its lines."""
        m = _ITEM.match(self.lines[j])
        if not m:
            return 0
        in_paragraph = bool(j and self.lines[j - 1].strip(" \t"))
        return 0 if m[1] not in (None, "1") and in_paragraph else m.end()

    def _spans(self, i: int) -> None:
        line = self.lines[i]
        j, url = 0, False  # url: what may start a URL, which takes a backtick, up to here
        while j < len(line):
            if _escapes(line, j):
                # `\<` is no escape for the webapp
                self.tainted = self.tainted or line[j + 1] == "`" or bool(_TAKES.match(line, j + 1))
                url = url or line[j + 1] in ":/"
                j += 2
            elif line[j] == "`":
                self.tainted = self.tainted or url
                j, url = self._span(i, j), False
            elif line[j] in _DELIMITERS:
                j = self._emphasis(line, j)
            else:
                self.tainted = self.tainted or bool(_TAKES.match(line, j))
                url = line[j] not in " \t" and (url or line[j] in ":/")
                j += 1

    def _span(self, i: int, j: int) -> int:
        """The backtick run at j: a span where one closes it on the line, else a leftover."""
        start, line = self.starts[i], self.lines[i]
        n = len(line) - j - len(line[j:].lstrip("`"))
        close = None if self.tainted else re.compile(rf"(?<!`)`{{{n}}}(?!`)").search(line, j + n)
        if not close or self._celled(i, line[j:close.end()]) or self._swallowed(line, j + n, close.start()):
            self.tainted = True
            return j + n
        self.out.append((start + j, start + close.end()))
        return close.end()

    def _emphasis(self, line: str, j: int) -> int:
        """Note what the run at j outside code opens or closes; where it ends."""
        end, keys, opens, closes = _delimiter(line, j)
        for key in keys:
            if closes and key in self.open:
                self.open.discard(key)
            elif opens:
                self.open.add(key)
        return end

    def _swallowed(self, line: str, j: int, shut: int) -> bool:
        """What the paragraph has open closes between j and shut, inside what would be a code
        span: it takes the span's opening backtick."""
        while self.open and j < shut:
            if line[j] in _DELIMITERS:
                j, keys, _, closes = _delimiter(line, j)
                if closes and self.open.intersection(keys):
                    return True
            else:
                j += 1
        return False

    def _celled(self, i: int, span: str) -> bool:
        """A table's row, which the webapp splits at each `|`, may hold the span."""
        return "|" in span and any(self.piped[max(i - 1, 0):i] + self.piped[i + 1:i + 2])


def code_ranges(text: str) -> list[tuple[int, int]]:
    """The code of `text` as (start, end), in order, none overlapping."""
    return _Scan(text).run()


_BARE_CR = re.compile(r"\r(?!\n)")


def spaced(text: str) -> str:
    """`text` without what makes Mattermost cut a paragraph short (`_CUTS`), and a bare
    carriage return, which ends a line for Mattermost, as a line break."""
    return _BARE_CR.sub("\n", text.translate(_CUTS))


def reference(ref: str) -> str:
    """The character reference `&…;` as Mattermost reads it, itself where it names none."""
    m = REFERENCE.fullmatch(ref)
    if not m:
        return ref
    if not m[1].startswith("#"):
        return html5.get(m[1] + ";", ref)
    n = int(m[1][2:], 16) if m[1][1] in "xX" else int(m[1][1:])
    return chr(n) if 0 < n < 0x110000 and not 0xD800 <= n < 0xE000 else "\ufffd"


def seen(text: str) -> tuple[str, list[int]]:
    """`text` with its references and escapes read, and for each character of it where its
    spelling starts in `text` (one entry more: the end)."""
    out: list[str] = []
    at: list[int] = []
    i = 0
    while i < len(text):
        char, size = text[i], 1
        if _escapes(text, i):
            char, size = text[i + 1], 2
        elif char == "&" and (m := REFERENCE.match(text, i)) and (read := reference(m[0])) != m[0]:
            char, size = read, len(m[0])
        out.append(char)
        at += [i] * len(char)
        i += size
    return "".join(out), at + [len(text)]
