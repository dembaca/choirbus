"""What of a text is code beyond doubt, and how Mattermost reads the rest (RT-6.11 step 13, #1562).

The mention and link guards leave only unambiguous code as written; whatever might be read as
text is guarded, so one `@` too many rather than one too few. The bridge's copy is
services/bridge/internal/linkguard/code.go; tests/vectors/mentions.json holds both to it.

Code is:
- a fence at line start, closed by the same character at least as long, else to the end;
- an indented fence, only if closed at its own indent with no less indented line before, and,
  from four spaces on, inside a list item;
- a code span within one line, with no link, `<…>`, address and no leftover or escaped
  backtick earlier in the same paragraph.
Indented code blocks are not code here.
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
# What may take a later backtick: a link, a `<…>` form, an address.
_TAKES = re.compile(r"://|www\d{0,3}\.|<(?=\S)|\](?=[(\[])", re.I | re.ASCII)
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


def _closes(line: str, run: str) -> bool:
    """`line`, its indent cut, closes the fence `run` as Mattermost reads it."""
    if not line.startswith(run):
        return False
    return not line[len(run):].strip(_SPACE).strip(run[0])


def _escapes(text: str, i: int) -> bool:
    """The backslash at i takes the character after it."""
    return text[i] == "\\" and i + 1 < len(text) and text[i + 1] in ESCAPABLE


class _Scan:
    def __init__(self, text: str) -> None:
        self.text = text
        found = [m for m in _LINE.finditer(text) if m.end() > m.start()]
        self.starts = [m.start() for m in found]
        self.lines = [m.group(0).rstrip("\r\n") for m in found]
        self.out: list[tuple[int, int]] = []
        self.no_fence = False  # a fence line was in doubt: no later one is trusted
        self.in_item = False  # a list item holds a fence: no indented one until the item ends
        self.tainted = False  # the paragraph holds what may take a backtick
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
            self.tainted = False
            return i + 1
        if line[0] not in " \t":
            self.in_item = False
        m = _OPEN.fullmatch(line)
        if m and not self.no_fence:
            last = self._indented(i, m[1], m[2]) if m[1] else self._top(i, m[2])
            if last is not None:
                return self._fence(i, last)
            self.no_fence = True
        elif _IN_ITEM.fullmatch(line):
            self.in_item = True
        self._spans(self.starts[i], line)
        return i + 1

    def _fence(self, first: int, last: int) -> int:
        end = self.starts[last] + len(self.lines[last]) if last < len(self.lines) else len(self.text)
        self.out.append((self.starts[first], end))
        self.tainted = False
        return last + 1

    def _top(self, i: int, run: str) -> int:
        """The closing line of a fence at line start, len(lines) for none."""
        for j in range(i + 1, len(self.lines)):
            if _indent(self.lines[j]) <= 3 and _closes(self.lines[j].lstrip(" \t"), run):
                return j
        return len(self.lines)

    def _indented(self, i: int, head: str, run: str) -> int | None:
        """The closing line of an indented fence, None where it is in doubt."""
        width = len(head)
        if self._in_doubt(i, head):
            return None
        for j in range(i + 1, len(self.lines)):
            if not self.lines[j].strip(" \t"):
                continue
            at = _indent(self.lines[j])
            if at < width:
                return None
            if at <= width + 3 and _closes(self.lines[j].lstrip(" \t"), run):
                return j if at == width else None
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

    def _spans(self, start: int, line: str) -> None:
        j = 0
        while j < len(line):
            if _escapes(line, j):
                self.tainted = self.tainted or line[j + 1] == "`"
                j += 2
            elif line[j] == "`":
                j = self._span(start, line, j)
            else:
                self.tainted = self.tainted or bool(_TAKES.match(line, j))
                j += 1

    def _span(self, start: int, line: str, j: int) -> int:
        """The backtick run at j: a span where one closes it on the line, else a leftover."""
        n = len(line) - j - len(line[j:].lstrip("`"))
        close = None if self.tainted else re.compile(rf"(?<!`)`{{{n}}}(?!`)").search(line, j + n)
        if not close:
            self.tainted = True
            return j + n
        self.out.append((start + j, start + close.end()))
        return close.end()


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
