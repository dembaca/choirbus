"""Whether a shell command names a file that usually holds credentials (RT-6.13, ADR-022's amendment of
2026-12-23, point 13; #1380). For the offer of a signature alone (`promptoffer`): the DM shows a `Bash`
command whole, whatever it names.

This is no shell. It takes every word the command could mean by a file: as written, without quotes and
backslashes, with the variables this process knows put in and with all variables taken out, each alternative
of `{a,b}`, the parts around `=`, `:`, `,` and `@`, and the files a wildcard finds now. Each is judged by
permission.py's lists, by name and by where it leads on this host, a relative one from the workspace. A word
too many costs a button. What it cannot see: a name put together by a variable set in the command, by a command
inside the word (`.e$(true)nv`), a range (`.en{v..v}`), a script or an encoding, and a relative path after a `cd`.

It looks at the file system, so it can hang: only through `permission.in_time`, where an error is a yes too."""
from __future__ import annotations

import fnmatch
import glob
import os
import re
from collections.abc import Iterable, Iterator

from . import permission, session_file

WORDS_MAX = 64 * 1024  # characters of a command with its variables put in
BRACES_MAX = 256       # words one `{a,b}` word may stand for
FILES_MAX = 1000       # files one wildcard may find

_QUOTED = r"'[^']*'|\"(?:[^\"\\]|\\.)*\""
_WORD = re.compile(rf"(?:{_QUOTED}|\\.|[^\s;|&<>()'\"\\])+", re.S)
_QUOTES = re.compile(r"'([^']*)'|\"((?:[^\"\\]|\\.)*)\"|\\(.)", re.S)
_IN_QUOTES = re.compile(rf"{_QUOTED}|\\.", re.S)
_ENCODED = re.compile(r"\$'[^']*\\")          # $'\x2eenv': a name written as numbers
_VARIABLE = re.compile(r"\$\{[^{}]*\}|\$\(\s*\)|``|\$\w+|\$[@*#?!-]")
_BRACE = re.compile(r"\{([^{}]*,[^{}]*)\}")
_JOINED = re.compile(r"\\\s")                 # a line that goes on: Claude Code folds the break to a blank
_PARTS = re.compile(r"[;|&<>(){}=:,@`]+")     # what may stand right before or after a path
_OPTION = re.compile(r"--?\w")
_WILD = re.compile(r"[*?\[]")
_CLASS = re.compile(r"\[[^\]]*\]")

# A file for each listed name, and the listed folders: what a wildcard is held against.
_SAMPLES = sorted({name.replace("*", stem) for name in permission.CREDENTIAL_NAMES for stem in ("", "x")}
                  | {folder.rsplit("/", 1)[-1] for folder in permission.CREDENTIAL_FOLDERS})


def names_credentials(command: str) -> bool:
    """Whether a word of the command names a file of permission.py's lists, or may. ValueError when it cannot
    be judged."""
    words: set[tuple[str, bool]] = set()
    for text in _readings(command):
        words.update(_words(text), _bare_words(text))
    paths = _parts(word for word, _ in words)
    return (any(map(_wildcard_names, paths)) or _any_file(paths)
            or any(map(_wildcard_finds, _parts(word for word, finds in words if finds))))


def _readings(command: str) -> set[str]:
    """The command as written, with the variables put in, and with all of them taken out."""
    texts = {command, os.path.expandvars(command), _VARIABLE.sub("", command)}
    if _ENCODED.search(command) or sum(map(len, texts)) > WORDS_MAX:
        raise ValueError("no command to judge by its words")
    return texts


def _words(text: str) -> Iterator[tuple[str, bool]]:
    """Each word without its quotes, and whether the shell itself would put files in for a wildcard in it."""
    for raw in _WORD.findall(text):
        bare = _IN_QUOTES.sub("", raw)
        word = _QUOTES.sub(lambda m: next(g for g in m.groups() if g is not None), raw)
        finds = bool(_WILD.search(bare))
        yield from ((one, finds) for one in (_braces(word) if _BRACE.search(bare) else [word]))


def _bare_words(text: str) -> list[tuple[str, bool]]:
    """The words as if there were no quotes: for quotes that do not pair up and a command inside them."""
    both = f"{text} {_JOINED.sub('', text)}"
    return [(word, False) for word in re.sub(r"[\"'\\]", "", both).split()]


def _braces(word: str) -> list[str]:
    """The words `x{a,b}` stands for."""
    done: list[str] = []
    open_ = [word]
    while open_:
        if len(done) + len(open_) > BRACES_MAX:
            raise ValueError("a word stands for too many")
        one = open_.pop()
        m = _BRACE.search(one)
        if m is None:
            done.append(one)
        else:
            open_ += [one[:m.start()] + alt + one[m.end():] for alt in m[1].split(",")]
    return done


def _parts(words: Iterable[str]) -> set[str]:
    """What in the words may be a path: each word, the parts around its signs, and what is glued to an option."""
    parts: set[str] = set()
    for word in words:
        parts.update([word], _PARTS.split(word))
    parts.update([p[2:] for p in parts if _OPTION.match(p)])
    return set(filter(str.strip, parts))


def _wildcard_names(word: str) -> bool:
    """Whether a wildcard with a letter of its own could stand for a listed name (`.en*`, `*.pe?`)."""
    return any(map(_named_by, filter(_WILD.search, word.casefold().split("/"))))


def _named_by(part: str) -> bool:
    return bool(re.search(r"\w", _CLASS.sub("", part)) and fnmatch.filter(_SAMPLES, part))


def _wildcard_finds(word: str) -> bool:
    """Whether a wildcard finds such a file on this host now. In more than one folder it is not looked for: yes."""
    if not _WILD.search(word):
        return False
    if "**" in word or len([p for p in word.split("/") if _WILD.search(p)]) > 1:
        return True
    found = glob.glob(os.path.join(session_file.project_dir(), os.path.expanduser(word)))
    return len(found) > FILES_MAX or _any_file(found)


def _any_file(paths: Iterable[str]) -> bool:
    return any(map(permission._credential_file, paths))
