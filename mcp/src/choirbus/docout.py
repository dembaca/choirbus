"""What a document's reader hands back (RT-6.23 step 5): the text up to a limit, what was left
out, and the refusals. The reader's own process (`doctext`) uses it; the server only its words."""

from __future__ import annotations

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


class Full(Exception):
    """The output's limit is reached: the reader stops here."""


class Out:
    """The text so far. `where` is the place being read, for the note of a cut."""

    def __init__(self, limit: int = CHARS_MAX) -> None:
        self.left = limit
        self.where = ""
        self.notes: list[str] = []
        self._parts: list[str] = []
        self._head = ""
        self._missing: list[str] = []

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

    def note(self, text: str) -> None:
        """Say once what the text does not hold."""
        if text not in self.notes:
            self.notes.append(text)

    @property
    def summary(self) -> str:
        """The notes as one line."""
        missing = [f"not shown: {', '.join(self._missing)}"] if self._missing else []
        return "; ".join(self.notes + missing)

    @property
    def text(self) -> str:
        """The text, without NULs and halves of a surrogate pair, which no JSON client takes."""
        whole = "\n".join(self._parts).replace("\x00", "")
        return whole.encode("utf-8", "replace").decode("utf-8")
