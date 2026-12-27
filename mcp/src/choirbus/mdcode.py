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
  in it where the line may be a table's row, and ending before the closer of any emphasis
  or strikethrough open where it starts, paired as the webapp pairs them.
A fence is in doubt where the parsers may see another block start: a tilde in its info, a
quote or a list that may hold it, a table, an HTML block or a long definition above it. A
line that closes a fence for one parser only ends the code before it. After either, no later
fence is trusted, and after an HTML block's start no span either. Indented code blocks are
not code here.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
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


# Emphasis and strikethrough as the webapp pairs them, which it does before it reads code: at
# each opener, the first closer under the same conditions, inside whatever is open already.
# (`marked`'s rules `strong`, `em` and `del`; a `_` opens only at the start of a word.)
_DELIMITERS = frozenset("*_~")
_WS = r"\s\ufeff"  # what the webapp takes as a blank
_PUNCT = r"!\"#$%&'()*+,\-./:;<=>?@\[^_{|}~"
_AFTER_UNDERSCORE = rf"(?!_|[^{_WS}{_PUNCT}])"
# a closer by kind: its length, what it is with what stands before it, and what may follow
_CLOSERS = {
    "**": (2, r"\*\*", r"(?!\*)"),
    "__": (2, r"__", r"(?!_)"),
    "~~": (2, rf"(?<![{_WS}])~~", ""),
    "_solid": (1, rf"(?<![{_WS}_])_", _AFTER_UNDERSCORE),
    "_any": (1, rf"(?<![{_WS}])_", _AFTER_UNDERSCORE),
    "*solid": (1, rf"(?<![{_WS}*])\*", r"(?!\*)"),
    "*any": (1, rf"(?<![{_WS}])\*", r"(?!\*)"),
}
_BEFORE = {kind: re.compile(before) for kind, (_, before, _) in _CLOSERS.items()}
_EMPTY_LINE = re.compile(r"(?:\A|\n|\r(?!\n))(?=\r?\n|\r)")
# what an opener of one `*` or `_` may stand before, per rule: the rule's closer kind and the
# characters that rule refuses there
_EM = {"*": (("*solid", '"<'), ("*any", '*"<')), "_": (("_solid", ""), ("_any", "_"))}
_SINGLE_REFUSES = {"*": '*"<', "_": "_"}


def _blank(char: str) -> bool:
    return not char or char.isspace() or char == "\ufeff"


class _Emphasis:
    """What is open at the position the scan of a text has reached: a code span must end
    before the closer of the innermost one."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.open: list[tuple[int, int]] = []  # the closers, as (start, end), innermost last
        self.skip = 0  # an opener or closer goes on up to here
        self.token = 0  # where the last token ended
        self.found: dict[str, list[int]] = {}
        self.empty: list[int] | None = None

    def clear(self) -> None:
        self.open.clear()

    def reach(self, i: int) -> None:
        """Leave what has closed before i."""
        while self.open and i >= self.open[-1][0]:
            self.skip = self.token = self.open.pop()[1]

    def holds(self, end: int) -> bool:
        """A span that ends at `end` is inside all that is open."""
        return not self.open or end <= self.open[-1][0]

    def at(self, i: int) -> None:
        """The mark at i, outside code: note what it opens."""
        self.reach(i)
        if i < self.skip or not (found := self._opened(i)):
            return
        closer, size = found
        self.open.append(closer)
        self.skip = self.token = i + size

    def _bound(self, i: int) -> int:
        """Where what may close at i ends: the innermost closer, else the paragraph."""
        if self.open:
            return self.open[-1][0]
        if self.empty is None:
            self.empty = [m.end() for m in _EMPTY_LINE.finditer(self.text)]
        k = bisect_right(self.empty, i)
        return self.empty[k] if k < len(self.empty) else len(self.text)

    def _first(self, kind: str, i: int) -> tuple[int, int] | None:
        """The first closer of `kind` behind an opener at i and its first character. At the
        bound nothing follows, so what may follow is not asked there."""
        size, before, after = _CLOSERS[kind]
        if kind not in self.found:
            self.found[kind] = [m.start() for m in re.finditer(f"(?={before}{after})", self.text)]
        positions, low, last = self.found[kind], i + 3, self._bound(i) - size
        k = bisect_left(positions, low)
        if k < len(positions) and positions[k] <= last:
            return positions[k], positions[k] + size
        return (last, last + size) if last >= low and _BEFORE[kind].match(self.text, last) else None

    def _opened(self, i: int) -> tuple[tuple[int, int], int] | None:
        """The closer of what opens at i and the length of the opener."""
        mark = self.text[i]
        if mark == "_" and i != self.token and i and (self.text[i - 1].isascii() and (
                self.text[i - 1].isalnum() or self.text[i - 1] == "_")):
            return None
        double = self.text.startswith(mark * 2, i)
        if mark == "~":
            strikes = double and not _blank(self.text[i + 2:i + 3])
            closer = self._first("~~", i) if strikes else None
            return (closer, 2) if closer else None
        if double and (closer := self._first(mark * 2, i)):
            return closer, 2
        closer = self._emphasised(i, mark)
        return (closer, 1) if closer else None

    def _emphasised(self, i: int, mark: str) -> tuple[int, int] | None:
        """The closer of an emphasis with one mark at i."""
        first = self.text[i + 1:i + 2]
        if _blank(first):
            return None
        end = i + 3
        if first not in _SINGLE_REFUSES[mark] and self.text.startswith(mark, i + 2) and (
                end <= (bound := self._bound(i))) and (end == bound or self.text[end:end + 1] != mark):
            return i + 2, end
        for kind, refused in _EM[mark]:
            if first not in refused and (closer := self._first(kind, i)):
                return closer
        return None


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
        self.emphasis = _Emphasis(text)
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
        self.emphasis.clear()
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
                self.emphasis.token = self.starts[i] + j
            elif line[j] == "`":
                self.tainted = self.tainted or url
                j, url = self._span(i, j), False
            elif line[j] in _DELIMITERS and not self.tainted:
                self.emphasis.at(self.starts[i] + j)
                url = url or line[j] in ":/"
                j += 1
            else:
                self.tainted = self.tainted or bool(_TAKES.match(line, j))
                url = line[j] not in " \t" and (url or line[j] in ":/")
                j += 1

    def _span(self, i: int, j: int) -> int:
        """The backtick run at j: a span where one closes it on the line, else a leftover."""
        start, line = self.starts[i], self.lines[i]
        n = len(line) - j - len(line[j:].lstrip("`"))
        close = None if self.tainted else re.compile(rf"(?<!`)`{{{n}}}(?!`)").search(line, j + n)
        self.emphasis.reach(start + j)
        if not close or self._celled(i, line[j:close.end()]) or not self.emphasis.holds(start + close.end()):
            self.tainted = True
            return j + n
        self.out.append((start + j, start + close.end()))
        self.emphasis.token = start + close.end()
        return close.end()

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
