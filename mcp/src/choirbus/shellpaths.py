"""Whether a shell command names a file that usually holds credentials (RT-6.13, ADR-022's amendment of
2026-12-23, point 13; #1380). For the offer of a signature alone (`promptoffer`): the DM shows a `Bash`
command whole, whatever it names.

This is no shell. It takes every word the command could mean by a file: as written, without quotes and
backslashes, with the variables this process knows put in, with all variables taken out, with the default of
`${X:-…}` in its place, each alternative of `{a,b}` and of zsh's `(a|b)`, the parts around `=`, `:`, `,` and `@`,
and the files a wildcard finds now. What only the shell will know, a variable, `$(…)` or a range `{a..z}` inside a
word, may stand for anything there (`.e$(true)nv`). Each is judged by permission.py's lists, by name and by where it
leads on this host, a relative one from the workspace. A word too many costs a button. What it cannot see: a file
named by a variable, a command, a script or an encoding alone, and a relative path after a `cd`.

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
WILD_MAX = 4096        # characters of a word with a wildcard: more is no path, and slow to read
FILES_MAX = 1000       # files one wildcard may find

_QUOTED = r"'[^']*'|\"(?:[^\"\\]|\\.)*\""
_WORD = re.compile(rf"(?:{_QUOTED}|\\.|[^\s;|&<>()'\"\\])+", re.S)
_QUOTES = re.compile(r"'([^']*)'|\"((?:[^\"\\]|\\.)*)\"|\\(.)", re.S)
_IN_QUOTES = re.compile(rf"{_QUOTED}|\\.", re.S)
_ENCODED = re.compile(r"\$'[^']*\\")          # $'\x2eenv': a name written as numbers
_VARIABLE = re.compile(r"\$\{[^{}]*\}|\$\(\s*\)|``|\$\w+|\$[@*#?!-]")
_BRACE = re.compile(r"\{([^{},]*,[^{}]*)\}")
_JOINED = re.compile(r"\\\s")                 # a line that goes on: Claude Code folds the break to a blank
_PARTS = re.compile(r"[;|&<>(){}=:,@`]+")     # what may stand right before or after a path
_OPTION = re.compile(r"--?\w")
_WILD = re.compile(r"[*?\[]")
_CLASS = re.compile(r"\[[^\[\]]*\]")
_DEFAULT = re.compile(r"\$\{\w+:?[-=+?]([^{}]*)\}")   # ${X:-.env}
_COMMAND = re.compile(r"\$\([^()]*\)|`[^`]*`")
_RANGE = re.compile(r"\{\w+\.\.\w+(?:\.\.\w+)?\}")
_GROUP = re.compile(r"\(([^(){}\s|]*\|[^(){}\s]*)\)")  # zsh's (a|b)
_ANY = "\ue000"                               # stands for what only the shell will know
_NESTED_MAX = 8                              # `$(…)` in one another

# A file for each listed name, and the listed folders: what a wildcard is held against.
_SAMPLES = sorted({name.replace("*", stem) for name in permission.CREDENTIAL_NAMES for stem in ("", "x")}
                  | {folder.rsplit("/", 1)[-1] for folder in permission.CREDENTIAL_FOLDERS})


def names_credentials(command: str) -> bool:
    """Whether a word of the command names a file of permission.py's lists, or may. ValueError when it cannot
    be judged."""
    words = _all_words(command)
    paths = _parts(word for word, _ in words)
    return (any(map(_wildcard_names, paths)) or _any_file(paths)
            or any(map(_wildcard_finds, _parts(word for word, finds in words if finds))))


def _all_words(command: str) -> set[tuple[str, bool]]:
    """The words of every reading, each with whether a wildcard in it finds files."""
    words: set[tuple[str, bool]] = set()
    for text in _readings(command):
        words.update(_words(text), _bare_words(text))
    if any(map(_endless, words)):
        raise ValueError("a wildcard too long to look for")
    return words


def _endless(word: tuple[str, bool]) -> bool:
    return len(word[0]) > WILD_MAX and bool(_WILD.search(word[0]))


def _readings(command: str) -> set[str]:
    """The command as written, with the variables put in, with all of them taken out, with the defaults it names,
    and with _ANY for all that only the shell will know."""
    texts = {command, os.path.expandvars(command), _VARIABLE.sub("", command), _DEFAULT.sub(r"\1", command),
             _open(command)}
    if _ENCODED.search(command) or sum(map(len, texts)) > WORDS_MAX:
        raise ValueError("no command to judge by its words")
    return texts


def _open(command: str) -> str:
    for _ in range(_NESTED_MAX):
        command = _COMMAND.sub(_ANY, command)
    return _VARIABLE.sub(_ANY, _RANGE.sub(_ANY, command))


def _words(text: str) -> Iterator[tuple[str, bool]]:
    """Each word without its quotes, and whether the shell itself would put files in for a wildcard in it."""
    for raw in _WORD.findall(text):
        bare = _IN_QUOTES.sub("", raw)
        word = _QUOTES.sub(lambda m: next(g for g in m.groups() if g is not None), raw)
        finds = bool(_WILD.search(bare))
        yield from ((one, finds) for one in (_braces(word) if _BRACE.search(bare) else [word]))


def _bare_words(text: str) -> list[tuple[str, bool]]:
    """The words as if there were no quotes: for quotes that do not pair up and a command inside them."""
    both = re.sub(r"[\"'\\]", "", f"{text} {_JOINED.sub('', text)}")
    groups = _GROUP.sub(lambda m: "{" + m[1].replace("|", ",") + "}", both)
    groups = re.sub(r"[()]", "", groups)  # zsh's .en(v)
    return [(one, False) for word in f"{both} {groups}".split() for one in _braces(word)]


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
    return any(map(_named_by, word.casefold().split("/")))


def _named_by(part: str) -> bool:
    if _ANY in part:
        own, part = r"[\w.]", part.replace(_ANY, "*")
    else:
        own = r"\w"
    part = part.replace("[^", "[!")
    return bool(_WILD.search(part) and re.search(own, _CLASS.sub("", part)) and fnmatch.filter(_SAMPLES, part))


def _wildcard_finds(word: str) -> bool:
    """Whether a wildcard finds such a file on this host now. In more than one folder it is not looked for: yes."""
    if not _WILD.search(word):
        return False
    if "**" in word or len(list(filter(_WILD.search, word.split("/")))) > 1:
        return True
    found = glob.glob(_from_here(word.replace("[^", "[!")))
    return len(found) > FILES_MAX or _any_file(found)


def _from_here(word: str) -> str:
    """The wildcard as a whole path; a `[` in the workspace's or the home's own path is none."""
    if word.startswith("~"):
        home, slash, rest = word.partition("/")
        return glob.escape(os.path.expanduser(home)) + slash + rest
    return os.path.join(glob.escape(str(session_file.project_dir())), word)


def _any_file(paths: Iterable[str]) -> bool:
    return any(map(permission._credential_file, paths))
