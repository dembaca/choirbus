"""What a document's reader hands back (RT-6.23 step 5): the text up to a limit, what was left
out, and the refusals. The reader's own process (`doctext`) uses it; the server only its words."""

from __future__ import annotations

import re

# A document's text is cut after this many characters: about 10k tokens, some 15 to 20 pages of
# prose. Twice a text file's (files.TEXT_MAX), since the rest cannot be asked for, and well under
# the 25,000 tokens at which Claude Code cuts a tool's result.
CHARS_MAX = 40_000
MEMORY_EXIT = 3  # the exit code of a reader that ended itself over its memory
TOO_LARGE = "it needs more memory than reading a file may take"


# Why a type is not read, told by the file's name before its bytes are asked for, else by its content.
OLD_BINARY = "an old binary Office file (.doc, .xls, .ppt); saved as .docx, .xlsx or .pptx it can be read"
MACROS = "a macro-enabled Office file (.docm, .xlsm, .pptm); saved without macros it can be read"
XLSB = "a binary Excel file (.xlsb); saved as .xlsx it can be read"


class Refused(Exception):
    """The document is not read; the text says why, in words of ours, never the document's."""


class Missing(Refused):
    """A part the file names is not there. The rest of the file may be fine."""


class Full(Exception):
    """The output's limit is reached: the reader stops here."""


NUMBERS_MAX = 20  # hidden sheets or slides named in the note
_BREAKS = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def one_line(text: str) -> str:
    """A string of the document for a line of ours: with a line break it could begin one itself."""
    return _BREAKS.sub(" ", text)


class Out:
    """The text so far. `where` is the place being read, for the note of a cut."""

    def __init__(self, limit: int = CHARS_MAX) -> None:
        self.left = limit
        self.where = ""
        self.notes: list[str] = []
        self.broken = False  # some of the file could not be read
        self._parts: list[str] = []
        self._head = ""
        self._missing: list[str] = []
        self._hidden = ""
        self._marked: dict[str, int] = {}
        self._unknown = 0
        self._lost: dict[str, tuple[int, int]] = {}

    def line(self, text: str) -> None:
        """Add one line (or several); raises Full once the limit is reached."""
        if self._head:
            text, self._head = f"{self._head}\n{text}", ""
        if len(text) + 1 > self.left:
            self._parts.append(text[:self.left])
            self.left = 0
            raise Full
        self._parts.append(text)
        self.left -= len(text) + 1

    def head(self, text: str) -> None:
        """A heading for what follows, written only when something does."""
        self._head = text

    def miss(self, what: str) -> None:
        """Something the text cannot hold, a picture say: named once in the note."""
        if what not in self._missing:
            self._missing.append(what)

    def unknown(self) -> None:
        """Count an element with text that the format does not know: a newer program may show it."""
        self._unknown += 1

    def note(self, text: str) -> None:
        """Say once what the text does not hold."""
        if text not in self.notes:
            self.notes.append(text)

    def hidden(self, what: str, numbers: list[int]) -> None:
        """Name the hidden sheets or slides by number, in the note, where no document can write. To be
        said before the first is read, since the text may be cut before a hidden one comes."""
        if numbers:
            more = " and more" if len(numbers) > NUMBERS_MAX else ""
            self._hidden = f"hidden: {what} {', '.join(map(str, numbers[:NUMBERS_MAX]))}{more}"

    def marked(self, what: str) -> None:
        """Count a mark in the text: the document can write one of its own there, not here."""
        self._marked[what] = self._marked.get(what, 0) + 1

    def lost(self, what: str, of: int = 0) -> None:
        """Count something broken: one of the file's sheets, say."""
        self.broken = True
        self._lost[what] = (self._lost.get(what, (0, of))[0] + 1, of)

    @property
    def summary(self) -> str:
        """The notes as one line."""
        hidden = [self._hidden] if self._hidden else []
        counts = ", ".join(f"{what} ({n})" for what, n in self._marked.items())
        marked = [f"marked in the text: {counts}"] if counts else []
        lost = [f"{n}{f' of {of}' if of else ''} {what} could not be read in full"
                for what, (n, of) in self._lost.items()]
        unknown = [f"text in unknown elements ({self._unknown})"] if self._unknown else []
        unseen = ", ".join(self._missing + unknown)
        missing = [f"not shown: {unseen}"] if unseen else []
        return "; ".join(hidden + marked + self.notes + lost + missing)

    @property
    def text(self) -> str:
        """The text, without NULs and halves of a surrogate pair, which no JSON client takes."""
        whole = "\n".join(self._parts).replace("\x00", "")
        return whole.encode("utf-8", "replace").decode("utf-8")
