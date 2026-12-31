"""Links in posts: permalinks for post ids, odd links written out (RT-6.15).

The bus carries agents of many projects, repos, forges and ticket systems, so
the only reference the server links itself is one to the bus: a post id. PRs,
issues, tickets, files and commits the agent links; only it knows which repo
or tracker they belong to.

Anti-fooling, not a security scanner: a link that is not what it shows —
another host than its label names, a user@ before the host, a host in other
scripts, hidden characters, an unusual scheme — is written out as label plus
full ASCII URL, so the human sees where it goes and decides. Every spelling of a
link counts: a destination with spaces, an angle-bracket destination and any
title form (`'t'`, `"t"`, `(t)`), emphasis around the label (`**a.com**`), and
a reference link (`[a.com][1]`, `[a.com][]`, `[a.com]`, labels case-blind) whose
definition makes it odd: its usage is written out, and the definition line stays
(a renderer shows none, so it cannot put the label over the target). Where blanks
or line breaks stand between a usage's text and its ref, only the text is
replaced. Inconspicuous
links stay as they are. Both ways: what the agent posts (what the human sees)
and what it reads.

Permalinks cost tokens in every agent that reads the post, so `read` takes
the bus's own off again: the bare id says the same. A human reads a short
label instead of 26 characters: `Post`, or the word before the id
(`thread <id>` → `[thread](…/pl/<id>)`); an ask shows its headline
(`ask <id>` → `[<headline>](…/pl/<id> "ask")`, `Input` when the server does
not know it); the id stays in the URL (RT-6.15 step 2). An id alone in a code
span (`` `<id>` ``, after the word too) is linked as a bare one is; other code
stays as written. The adapter knows an own ask's headline from its asks file
and reads another agent's ask post for it once: `asks_in` names the ids it
looks up, so `send` itself makes no request.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any, Protocol
from os.path import commonprefix
from urllib.parse import quote, urlsplit

from .filenames import is_file_link
from .mdcode import ESCAPABLE, code_ranges, seen, spaced

# Most characters a text may gain from writing out reference-link usages: a long
# definition used thousands of times would otherwise grow the output
# quadratically, in memory on the bridge, the one central mirror (#627). Past it
# a usage keeps its label and says `(link removed)`; no link stays clickable.
REF_GROWTH_MAX = 16384

# A label with brackets of its own is read as a reference's text up to this length.
_LABEL_MAX = 1000
# A label with more definitions than this is written out whatever each says.
_DEFS_MAX = 8

# Words a post id after them folds into its link's label (RT-6.15 step 2).
FOLD = ("ask", "thread", "post", "reply", "result")
_POST_ID = r"(?=[a-z]*\d)(?=\d*[a-z])[a-z0-9]{26}"
# One pass, the leftmost match wins: code, left alone (`mdcode.code_ranges`:
# only what is code beyond doubt, #1562), a link, an id, or an id alone in a
# code span (`tid`), each with the word before it (`pre`) to fold; then bare
# URLs. What only looks like code (`_CODE`) keeps its ids, but its links and
# odd URLs are judged like any other. A fence (`_FENCE_BODY`) is read in runs:
# the first run of backticks as long as the opening one closes it.
#
# The regular expression finds the ids and bare URLs: its backtracking would
# read from every `[` to the end of a text of `[a](` repeated, so `_Links`
# finds the links in one linear pass (#627) and `_each` merges them with the
# code, leftmost first.
_FENCE_BODY = r"(?:[^`]++|(?!(?P=fence))`+)*+"
_CODE = rf"(?P<code>(?P<fence>`{{3,}}){_FENCE_BODY}(?:(?P=fence)|\Z)|`[^`\n]+`)"
# A bare URL ends before a `[`: Mattermost may read a link there.
_BARE = r"(?P<bare><?(?<![\w.])(?:https?://(?:\[[0-9A-Fa-f:.]*\])?|www\.)[^\s<>\[]*>?)"
_URL = re.compile(_BARE)
_PRE = rf"(?P<pre>\b(?P<word>(?i:{'|'.join(FOLD)}))[ \t]+)"
_NO_LINK = r"(?P<link>(?!)(?P<label>)(?P<url>)(?P<title>))"
_REST = re.compile(
    rf"{_PRE}?"
    rf"(?:{_NO_LINK}"
    rf"|(?P<id>(?<![@<#/\w-]){_POST_ID}(?![\w-]))"
    rf"|(?<!`)`(?P<tid>{_POST_ID})`(?!`))"
    rf"|{_CODE}"
    rf"|{_BARE}",
    re.S,
)
_BEFORE_LINK = re.compile(_PRE)
LABEL = "Post"
# An ask's link shows the ask's headline (its bold title, cut), or ASK_LABEL
# when the server does not know it; the link title "ask" marks it, so every
# reader takes it back as `ask <id>` (RT-6.15 steps 2-3, RT-6.11 step 1).
ASK = "ask"
ASK_LABEL = "Input"
HEADLINE = 60
_ID = re.compile(_POST_ID)
# Characters that show as nothing: bidi controls, zero-width characters, the soft hyphen, the
# grapheme joiner and the variation selectors. The selector that only picks how an emoji is
# drawn (U+FE0E, U+FE0F behind one, or in a keycap) is none.
_EMOJI = ("\u00a9\u00ae\u203c\u2049\u2122\u2139\u2194-\u21aa\u231a-\u23ff\u24c2\u25aa-\u27bf\u2934\u2935"
          "\u2b05-\u2b55\u3030\u303d\u3297\u3299\U0001f000-\U0001faff")
_HIDDEN = re.compile("[\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff"
                     "\ufe00-\ufe0d\U000e0100-\U000e01ef]"
                     f"|(?<![{_EMOJI}0-9#*])[\ufe0e\ufe0f]|(?<=[0-9#*])[\ufe0e\ufe0f](?!\u20e3)")
# The dots that may end a host name in a label (of a top-level domain: two characters or more).
_END_DOTS = re.compile("(?<=[\\w-]{2})[.\u3002\uff0e\uff61]+(?=\\Z|[/:?#])")
# A backslash in the host of a web address, or in the slashes before it: a browser reads it as `/`.
_BACKSLASHED = re.compile(r"(?i)(?:https?:|(?=[/\\]{2}|www\.))/*+(?:[^/?#\\]++)?\\(?!\Z)")
_ADDRESS = re.compile(r"://|^www\.|^[\w-]+(?:\.[\w-]+)+/", re.I)
# A label that names a host (RT-6.15 step 4): dotted, its last part a
# top-level domain (starts with a letter, `xn--` too), or an IPv4 address.
# `RT-6.6`, `0.65.6` and `v1.2` name none.
_NAME = re.compile(r"[\w-]+(?:\.[\w-]+)*\.[^\W\d_][\w-]*|[0-9]{1,3}(?:\.[0-9]{1,3}){3}")
_SAFE = "/?#[]@!$&'()*+,;=:%~"
# What a label may wear around the host without hiding it: code and emphasis
# (`code`, *a*, **a**, _a_, ~~a~~), brackets and blanks of any script (RT-6.15 step 4).
_MARKUP = "_[]" + "".join(c for c in map(chr, range(0x3001)) if c.isspace())
_EMPHASIS = re.compile(r"[`*~]")
# Reference links: a usage `[text][ref]`, `[text][]` or `[text]` (not `[x](…)`,
# not a definition line `[x]: …`), code skipped; `_refs` reads them with
# `_brackets`, one pass.
#
# A definition counts, outside code, also behind quote and list marks and in the
# middle of a paragraph, and whatever follows a title's first character: any of a
# label's definitions may be the one Mattermost takes. `_STRICT` is one it takes
# for sure, where it starts a paragraph; only that is no usage of its own label.
_MARKS = r"(?:[ \t]*+(?:>|[-+*]|\d{1,9}[.)]))*+[ \t]*+"
# a list mark is one only before a blank
_STRICT_MARKS = r"(?:[ \t]*+(?:>|(?:[-+*]|\d{1,9}[.)])[ \t]))*+[ \t]*+"
_REF_LABEL = r"\[(?P<ref>(?:\\.|[^\\\[\]\n]|\n(?![ \t\r]*+\n))++)\]:[ \t]*+"
_REF_URL = r"(?:\n(?:[ \t]*+>)*+[ \t]*+)?(?:<(?P<angle>[^<>\n]*)>|(?P<bare>[^ \t\r\n\f\v]++))"
# no parenthesis in a sure one: an unbalanced one ends the URL for Mattermost
_STRICT_URL = _REF_URL.replace(r"\f\v]++", r"\f\v()]++").replace("(?P<bare>", "(?P<bare>(?!<)")
_LABEL_AT = re.compile(_REF_LABEL, re.ASCII)
_DEFINITION = re.compile(rf"^{_MARKS}{_REF_LABEL}{_REF_URL}(?:[ \t\r]*+$|(?=[ \t]+[\"'(]))", re.M | re.ASCII)
_STRICT = re.compile(
    rf"{_STRICT_MARKS}(?P<at>){_REF_LABEL}{_STRICT_URL}"
    r"(?:[ \t]++(?:\"(?:\\.|[^\"\\\n])*+\"|'(?:\\.|[^'\\\n])*+'|\((?:\\.|[^()\\\n])*+\)))?[ \t\r]*+$",
    re.M | re.ASCII)
# The `>` of a quote at the start of a label's line.
_QUOTE = re.compile(r"\n(?:[ \t]*>)+")
# What a label's brackets are read from: an escape, a bracket, a blank line.
_BRACKET = re.compile(r"\\.|[\[\]]|\n[ \t\r]*(?=\n)", re.S)


def headline(text: str) -> str:
    """An ask's headline as its link shows it: one line, at most HEADLINE characters."""
    text = " ".join(text.split())
    return text if len(text) <= HEADLINE else text[:HEADLINE - 1].rstrip() + "…"


def _label(text: str) -> str:
    """Link text that cannot end the link early: \\, [ and ] escaped."""
    return re.sub(r"([\\\[\]])", r"\\\1", text)


def _slashed(url: str) -> str:
    """A web address with a backslash in its host as a browser reads it: the host ends there."""
    if not _BACKSLASHED.match(url):
        return url
    head = re.match(r"[^?#]*+", url)[0]  # type: ignore[index]
    return head.replace("\\", "/") + url[len(head):]


def _host(url: str) -> str:
    url = _slashed(url)
    try:
        return (urlsplit(url if "//" in url else "//" + url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


# An image in a label (`[![text]()host](…)`): the label is read without it and with its
# text in its place.
_IMAGE = re.compile(r"!\[([^\[\]]*+)\](?:\((?:[^()\n]|\([^()\n]*+\))*+\)|\[[^\[\]\n]*+\])?+")


def _target(url: str) -> str:
    """A destination as Mattermost reads its references and escapes, without the blanks a
    reference may spell before it."""
    return seen(url)[0].lstrip(" \t\r\n\f\v")


def _odd_host(url: str) -> bool:
    host = _host(url)
    return (not host.isascii() or "xn--" in host or bool(_HIDDEN.search(url))
            or bool(_BACKSLASHED.match(url)))


class _Dest:
    """A destination judged once, whatever labels stand over it: `odd` under any label, and
    what a label is compared with."""

    def __init__(self, url: str) -> None:
        self.url = _target(url)
        self.host, self.path = "", ""
        self.odd = _odd_host(self.url)
        if self.odd:
            return
        try:
            parts = urlsplit(self.url)
        except ValueError:
            self.odd = True
            return
        self.odd = parts.scheme.lower() not in ("", "http", "https", "mailto") or "@" in parts.netloc
        self.host, self.path = _host(self.url), parts.path


def _odd(label: str, url: str, own: str) -> bool:
    """A link that is not what it shows."""
    return _misleads(label, _Dest(url), own)


def _misleads(label: str, dest: _Dest, own: str) -> bool:
    if dest.odd or _HIDDEN.search(label):
        return True
    label = _QUOTE.sub("\n", label)
    return _odd_shown(_IMAGE.sub("", label), dest, own) or bool(
        _IMAGE.search(label)) and _odd_shown(_IMAGE.sub(r"\1", label), dest, own)


def _bare_label(label: str) -> str:
    """The text shown without escapes, emphasis, what stands around a host and the dot that
    may end one."""
    return _END_DOTS.sub("", _EMPHASIS.sub("", seen(label)[0]).strip(_MARKUP)).strip(_MARKUP)


def _odd_shown(label: str, dest: _Dest, own: str) -> bool:
    """The text shown names a post or a host that the target is not."""
    label = _bare_label(label)
    if _ID.fullmatch(label):
        return dest.url != own + label
    name = _NAME.fullmatch(label)
    if _ADDRESS.search(label) or name:
        shown, target = _host(label), dest.host
        if target == shown or target.endswith("." + shown):
            return False
        return not (name and is_file_link(label, dest.path))
    return False


def _ascii(url: str) -> str:
    """The URL as it really goes: punycode host, hidden and foreign characters %-encoded."""
    url = _slashed(url)
    try:
        parts = urlsplit(url)
    except ValueError:
        return quote(url, safe=_SAFE)
    user, at, hostport = parts.netloc.rpartition("@")
    host, colon, port = hostport.partition(":")
    try:
        made = host.encode("idna").decode("ascii")
        # nameprep makes a blank of any script a plain one, which would end the URL
        host = quote(host, safe="") if any(c.isspace() for c in made) else made
    except UnicodeError:
        host = quote(host, safe="")
    netloc = quote(user, safe=":%") + at + host + colon + quote(port, safe="")
    slashes = url[len(parts.scheme) + 1 if parts.scheme else 0:].startswith("//")
    head = (f"{parts.scheme}:" if parts.scheme else "") + (f"//{netloc}" if slashes else "")
    tail = parts.path + (f"?{parts.query}" if parts.query else "") + \
        (f"#{parts.fragment}" if parts.fragment else "")
    return head + quote(tail, safe=_SAFE)


def _written_out(label: str, url: str) -> str:
    label, full = _HIDDEN.sub("", label).strip(), _ascii(_target(url))
    return f"{label} ({full})" if label and label != full else full


def _removed(label: str) -> str:
    label = _HIDDEN.sub("", label).strip()
    return f"{label} (link removed)" if label else "(link removed)"


def _dest(m: _Hit) -> str:
    """An inline link's destination without its angle brackets."""
    url: str = m["url"]
    return url[1:-1] if url.startswith("<") and url.endswith(">") else url


def _norm(ref: str) -> str:
    """A reference label as CommonMark matches it: blanks folded, case ignored."""
    return " ".join(ref.split()).casefold()


def _definitions(message: str) -> tuple[dict[str, list[str]], Counter[str]]:
    """The URLs of the `[ref]: url` lines outside code, by label, and how many lines each has."""
    defs: dict[str, dict[str, None]] = {}
    lines: Counter[str] = Counter()
    code = code_ranges(message)
    starts = [a for a, _ in code]
    for m in _DEFINITION.finditer(message):
        k = bisect_right(starts, m.start()) - 1
        if k >= 0 and m.start() < code[k][1]:
            continue
        url = m["angle"] if m["angle"] is not None else m["bare"]
        label = _norm(_QUOTE.sub("\n", m["ref"]))
        defs.setdefault(label, {})[url] = None
        lines[label] += 1
    return {label: list(urls) for label, urls in defs.items()}, lines


def _counts(m: re.Match[str], marks: str, open_: bool, listed: bool, lines: Counter[str]) -> bool:
    """A line that reads as a definition counts as one: Mattermost takes it for sure, or
    it is the only such line of its label."""
    sure = open_ and (listed or not marks.strip(" \t"))
    return sure or lines[_norm(_QUOTE.sub("\n", m["ref"]))] < 2


def _definition_lines(message: str, lines: Counter[str]) -> set[int]:
    """Where the `[` stands of each line that is a definition and no usage of its label:
    one Mattermost takes for sure (at the start of the text, after a blank line or after
    another such one), or the only such line of its label, which links to nothing else."""
    at, pos, open_, listed = set(), 0, True, True  # listed: a quote or list mark may stand
    while pos < len(message):
        end = message.find("\n", pos)
        end = len(message) if end < 0 else end
        m = _STRICT.match(message, pos)
        if m and _counts(m, message[pos:m.start("at")], open_, listed, lines):
            at.add(m.start("at"))
            pos, open_, listed = m.end() + 1, True, False
            continue
        open_ = listed = not message[pos:end].strip(" \t\r>")
        pos = end + 1
    return at


class _Hit(Protocol):
    """What `send` and `read` need of a token: a regular expression's match or a link."""
    @property
    def string(self) -> str: ...
    def start(self) -> int: ...
    def __getitem__(self, key: int | str) -> Any: ...


# Blanks, and the marks of a quote at the start of a line: Mattermost takes them off before
# it reads a link.
_WHITE = re.compile(r"(?:[^\S\n]|\n(?:[ \t]*+>)*+)*+")
_BLANKS = " \t\n\v\f\r"  # what ends a destination for Mattermost
# a line that opens a code block and so ends a paragraph
_FENCE_LINE = re.compile(r"\n(?=(?: {0,3}>)* {0,3}(?:(?:[-+*]|1[.)])[ \t]+)?(?:```|~~~)[^`\n]*+(?:\n|\Z))")
# A line that ends the paragraph of a link running over it: blank (a blank quote line too), a
# heading, an HTML block, a thematic break, a setext underline or a list item. A code fence ends it too
# (_FENCE_LINE: no link is read across one).
_ENDS_PARAGRAPH = re.compile(r"(?:[ \t]*>)*(?:[ \t\r]*$|[ \t]*(?:#{1,6}(?:[ \t\r]|$)"
                             r"|<(?![a-zA-Z][a-zA-Z0-9+.-]+:)[a-zA-Z!/?])"  # a heading or HTML, however deep
                             r"| {0,3}(?:(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,}|=+[ \t]*|-+[ \t]*)\r?$"
                             r"|(?:[-+*]|1[.)])[ \t]+[^ \t\r\n]))", re.M)
_QUOTE_MARKS = re.compile(r"(?:[ \t]*>)*")
_OPENING_MARKS = re.compile(r"(?:[ \t]*(?:>|[-+*]|[0-9]{1,9}[.)]))*[ \t]*")
_HEADING = re.compile(r"#{1,6}[ \t]")
# an escape (skipped), a parenthesis or a blank
_PAREN = re.compile(r"\\[!-/:-@\[-`{-~]|[() \t\n\v\f\r]")
# the parentheses of a destination as the webapp pairs them, which knows no escapes there, and
# what ends its paragraph: an empty line, in a quote too (the webapp reads on over a line of
# blanks)
_SPACED_PAREN = re.compile(r"[()]|\n(?:(?:[ \t]*+>)++[ \t\r]*+|\r?+)(?=\n)")
# what may stand between a usage's `]` and its `[ref]`: blanks of any kind, quote marks
_GAP = re.compile(r"(?:\n(?:[ \t]*+>)++|[\s\ufeff])++")
_ASCII_WHITE = re.compile(r"(?:[ \t\v\f\r]|\n(?:[ \t]*+>)*+)*+")
_QUOTED = {'"': re.compile(r'"[^"\n]*"'), "'": re.compile(r"'[^'\n]*'"),
           "(": re.compile(r"\([^()\n]*\)")}


class _Link:
    """An inline link found by `_Links`, with the groups of a match."""

    def __init__(self, text: str, start: int, end: int, pre_start: int, label: tuple[int, int],
                 url: tuple[int, int], title: str | None, spaced: bool = False) -> None:
        self.string, self._start, self._end = text, pre_start, end
        self.spaced = spaced  # its destination has blanks: it counts only where it is odd
        self.at, self.label_start = start, label[0]  # its `!` or `[`, and the label's first character
        self.shut = text.rindex("]", label[0], url[0])  # the `]` after the label
        self._group = {"link": text[start:end], "label": text[label[0]:label[1]],
                       "url": text[url[0]:url[1]], "title": title,
                       "pre": text[pre_start:start] if pre_start < start else None}
        word = _BEFORE_LINK.match(text, pre_start) if pre_start < start else None
        self._group["word"] = word["word"] if word else None

    def start(self) -> int:
        return self._start

    def end(self) -> int:
        return self._end

    def __getitem__(self, key: int | str) -> str | None:
        return self._group.get(key) if isinstance(key, str) else self.string[self._start:self._end]


def _image(text: str, i: int) -> bool:
    """The `[` at i is an image's: an `!` stands before it that no backslash escapes."""
    if text[i - 1:i] != "!":
        return False
    k = i - 2
    while k >= 0 and text[k] == "\\":
        k -= 1
    return (i - 2 - k) % 2 == 0


# A badge: a link whose label is one image and nothing else, all on one line, its target
# written plainly.
_PLAIN = r'\([^ \t\r\n\f\v()<>\\]*+(?: "[^"\n\\]*+")?\)'
_BADGE = re.compile(r"\[[ \t]*+(?P<image>!\[(?P<alt>[^\[\]\n\\]*+)\](?:" + _PLAIN + r"|\[[^\[\]\n\\]*+\])?)[ \t]*+\]"
                    r'(?:\((?P<url>[^ \t\r\n\f\v()<>\\]++)(?: "[^"\n\\]*+")?\)|\[(?P<ref>[^\[\]\n\\]++)\])')


def _badges(text: str) -> tuple[set[int], set[int]]:
    """Where the `[` stands of each image whose text needs no check against its own address:
    it is all there is in a link's label, and the link's target, written there or by a
    definition Mattermost takes for sure, has the host the text names (or the text names
    none). Any other image is judged like a link. The second set are the images a reference
    pass leaves for now: the link around each is odd."""
    found: set[int] = set()
    later: set[int] = set()
    sure: dict[str, _Targets] | None = None  # read at the first badge with a reference
    for m in _BADGE.finditer(text):
        if text[m.start() - 1:m.start()].strip():
            continue  # a URL, a `!` or a `\\` before it may take the `[` as text
        if m["url"] is not None:
            to: _Targets | None = _Targets([m["url"]])
        else:
            sure = _sure_targets(text) if sure is None else sure
            to = sure.get(_norm(m["ref"]))
        if to and not to.misnames(m["alt"]):
            found.add(m.start("image") + 1)
        elif m["url"] is not None and _odd(m["image"], m["url"], ""):
            # the link is written out whole: the image is judged after that
            later.add(m.start("image") + 1)
    return found, later


class _Targets:
    """What the text of a badge's image is checked against: the URLs of its link, read
    once however many badges share them."""

    def __init__(self, urls: list[str]) -> None:
        self.bad = False  # one of them is no URL
        self.urls = {_target(url) for url in urls}  # as they really go
        hosts = []  # the parts of each host, last first
        for url in self.urls:
            try:
                urlsplit(url)
            except ValueError:
                self.bad = True
            else:
                hosts.append(_host(url).split(".")[::-1])
        self.hosts = commonprefix(hosts)  # as far as all of them agree

    def misnames(self, label: str) -> bool:
        """`label` names a host that one of the URLs is not on (`_odd_shown`, for all of
        them at once); a file name in a path counts for nothing."""
        if self.bad:
            return True
        label = _bare_label(label)
        if _ID.fullmatch(label):
            return self.urls != {label}
        if not (_ADDRESS.search(label) or _NAME.fullmatch(label)):
            return False
        want = _host(label).split(".")[::-1]
        return self.hosts[:len(want)] != want


def _sure_targets(text: str) -> dict[str, _Targets]:
    """By label, the URLs of every label a definition of which stands that Mattermost takes
    for sure."""
    defs, lines = _definitions(text)
    found: dict[str, _Targets] = {}
    for at in _definition_lines(text, Counter(dict.fromkeys(lines, 2))):
        # four spaces make it code
        if text[text.rfind("\n", 0, at) + 1:at] not in ("", " ", "  ", "   "):
            continue
        label = _norm(_QUOTE.sub("\n", _LABEL_AT.match(text, at)["ref"]))  # type: ignore[index]
        if label in defs and label not in found:
            found[label] = _Targets(defs[label])
    return found


def _paired_parens(text: str) -> dict[int, int]:
    """Each `(` with the `)` that pairs with it before a blank."""
    match: dict[int, int] = {}
    opened: list[int] = []
    for m in _PAREN.finditer(text):
        if m[0] == "(":
            opened.append(m.start())
        elif m[0] == ")" and opened:
            match[opened.pop()] = m.start()
        elif m[0] in _BLANKS:
            opened.clear()
    return match


def _destination_ends(text: str) -> list[int]:
    """For each position where a destination from there stops as Mattermost reads it:
    at a blank or at a `)` whose `(` does not stand after that position."""
    n = len(text)
    match = _paired_parens(text)
    ends, blank = [n] * (n + 2), n
    for i in range(n - 1, -1, -1):
        c = text[i]
        if c in _BLANKS:
            ends[i] = blank = i
        elif c == ")":
            ends[i] = i
        elif c == "(":
            ends[i] = ends[match[i] + 1] if i in match else blank
        else:
            ends[i] = ends[i + (2 if c == "\\" and text[i + 1:i + 2] in ESCAPABLE else 1)]
    return ends


def _paragraph_parens(text: str) -> dict[int, int]:
    """Each `(` with the `)` that pairs with it in its paragraph, blanks or not."""
    match: dict[int, int] = {}
    opened: list[int] = []
    for m in _SPACED_PAREN.finditer(text):
        if m[0] == "(":
            opened.append(m.start())
        elif m[0] == ")" and opened:
            match[opened.pop()] = m.start()
        elif m[0][0] == "\n":
            opened.clear()
    return match


def _closer_positions(text: str) -> dict[str, list[int]]:
    """Where the unescaped `"`, `'` and `)` stand."""
    found: dict[str, list[int]] = {c: [] for c in "\"')"}
    for m in re.finditer(r"\\.|[\"')]", text):
        if len(m[0]) == 1:
            found[m[0]].append(m.start())
    return found


class _Links:
    """The inline links of a text, found without reading from every `[` to the
    end: where a label, a destination or an angle destination stops is looked
    up in sorted positions, and what follows a `]` is read once (RT-6.15 step
    4, #627). It finds what the pattern
    `!?\\[label\\]\\(\\s*(<[^<>\\n]*>|[^\\s)]+)(\\s+title)?\\s*\\)` finds, with the
    label's `\\]` taken both ways, in the order the pattern's backtracking tries
    them: backslashes pair from the left, so the first `]` behind an even number of
    them (none counts) that makes a link wins, else the last behind an odd number."""

    def __init__(self, text: str) -> None:
        self.text = text
        found = re.finditer
        self._label = [m.start() for m in found(r"\n|(?<!\\)\]", text)]
        self._open = [m.end() - 1 for m in found(r"\\.|\[", text) if m[0] == "["]
        self._blank = [m.start() for m in found(r"[\s)]", text)]
        # many `](` can reach one run of blanks: each is read once
        self._skips: dict[tuple[re.Pattern[str], int], int] = {}
        self._closed: dict[int, tuple[int, str | None] | None] = {}
        self._fences = [m.start() for m in _FENCE_LINE.finditer(text)]
        self._ends_at = _destination_ends(text)
        self._closers = _closer_positions(text)
        self._parens = _paragraph_parens(text)
        self._blanks = [m.start() for m in found(r"\s", text)]
        self._past = [m.start() for m in found(r"[:/\\?#]", text)]
        self._ats = [m.start() for m in found("@", text)]
        self._spaced: set[int] = set()  # the `]`+1 whose destination has blanks
        self._blank_lines = [m.start() for m in found(r"\n[ \t\r]*+(?=\n)", text)]
        self._angle = [m.start() for m in found(r"[<>\n]", text)]
        self._seen: dict[int, tuple[int, int, int, str | None] | None] = {}
        # the `]` after backslashes that end a link, behind an even and an odd number of them
        self._ok_even: list[int] = []
        self._ok_odd: list[int] = []
        self._escaped_ends()
        # the `]` that closes each `[` as Mattermost pairs them, and those of a link
        self.pairs = _pairs(text)
        self.badges, self.later = _badges(text)
        self._hit: _Link | None = None
        self._done = False

    def shown(self, i: int, text: str) -> str:
        """What a reference pass judges of the usage at i: nothing of the text of an image
        in a label that is judged elsewhere."""
        p = i + (self.text[i] == "!")
        return "" if p in self.badges or p in self.later else text

    def _escaped_ends(self) -> None:
        for m in re.finditer(r"(?<!\\)(\\++)\]", self.text):
            if self._after(m.end()):
                (self._ok_odd if len(m[1]) % 2 else self._ok_even).append(m.end() - 1)

    def _next(self, stops: list[int], i: int) -> int:
        k = bisect_left(stops, i)
        return stops[k] if k < len(stops) else len(self.text)

    def _title(self, k: int) -> int:
        quoted = _QUOTED.get(self.text[k]) if k < len(self.text) else None
        m = quoted.match(self.text, k) if quoted else None
        return m.end() if m else k

    def _skip(self, white: re.Pattern[str], p: int) -> int:
        """Where what `white` matches from p ends."""
        if (end := self._skips.get((white, p))) is None:
            end = self._skips[white, p] = white.match(self.text, p).end()  # type: ignore[union-attr]
        return end

    def _closing(self, p: int) -> tuple[int, str | None] | None:
        if p not in self._closed:
            self._closed[p] = self._close(p)
        return self._closed[p]

    def _close(self, p: int) -> tuple[int, str | None] | None:
        """An optional title and the `)` after a destination: the link's end and its `"` title.
        As Mattermost reads them, else as a pattern would."""
        if titled := self._titled(p, _ASCII_WHITE, self._title_end) or self._titled(p, _WHITE, self._title):
            return titled
        k = self._skip(_WHITE, p)
        return (k + 1, None) if self.text[k:k + 1] == ")" else None

    def _titled(self, p: int, white: re.Pattern[str],
                title_end: Callable[[int], int]) -> tuple[int, str | None] | None:
        """A title and the `)` after it, `white` between them."""
        text = self.text
        k = self._skip(white, p)
        if k == p or (t := title_end(k)) <= k:
            return None
        e = self._skip(white, t)
        if text[e:e + 1] != ")":
            return None
        return e + 1, text[k + 1:t - 1] if text[k] == '"' else None

    def _after(self, p: int) -> tuple[int, int, int, str | None] | None:
        """What follows a label's `]` at p: `(`, blanks, the destination, an
        optional title, blanks, `)`: where the link ends, the destination's
        range and the title in `"`."""
        if p in self._seen:
            return self._seen[p]
        found = self._read(p)
        if not found and (found := self._spaced_dest(p)):
            self._spaced.add(p)
        if found and self._next(self._fences, p) < found[0]:
            found = None  # a code block ends the paragraph: Mattermost reads no link across it
        self._seen[p] = found
        return found

    def _spaced_dest(self, p: int) -> tuple[int, int, int, str | None] | None:
        """A destination the other readings miss, as the webapp reads it: all up to the `)`
        that pairs with the `(` at p, escaped or not, blanks in it."""
        shut = self._parens.get(p)
        if shut is None:
            return None
        text = self.text
        a, b = _WHITE.match(text, p + 1).end(), shut  # type: ignore[union-attr]
        while b > a and text[b - 1].isspace():
            b -= 1
        a += text.startswith("<", a)
        b -= text.endswith(">", a, b)
        while b > a and text[b - 1].isspace():
            b -= 1
        return (shut + 1, a, b, None) if self._counts(a, b) else None

    def _counts(self, a: int, b: int) -> bool:
        """The destination from a to b is one a browser may go to: with no `:/\\?#` before a
        plain space in it, and no `user@`, the space is in the host's name."""
        blank = self._next(self._blanks, a)
        if blank >= b or self.text[blank] != " " or self._next(self._ats, a) < b:
            return True
        return self._next(self._past, a) < blank

    def _title_end(self, k: int) -> int:
        """Where a title at k ends as Mattermost reads it (it may hold escaped closers
        and line breaks, no blank line), k where none does."""
        closer = {'"': '"', "'": "'", "(": ")"}.get(self.text[k:k + 1])
        if not closer:
            return k
        j = self._next(self._closers[closer], k + 1)
        return j + 1 if j < self._next(self._blank_lines, k) else k

    def _plain_dest(self, p: int) -> tuple[int, int, str | None] | None:
        """A destination without angle brackets at p and what closes the link: the link's
        end, the destination's end and the title. As Mattermost reads it first; else up to
        a blank or `)`, but not over a `[`, where a link may start."""
        k = self._ends_at[p]
        rest = self._closing(k) if k > p else None
        if rest:
            return rest[0], k, rest[1]
        k = self._next(self._blank, p)
        if k == p or self._next(self._open, p) < k or not (rest := self._closing(k)):
            return None
        return rest[0], k, rest[1]

    def _read(self, p: int) -> tuple[int, int, int, str | None] | None:
        text = self.text
        if p >= len(text) or text[p] != "(":
            return None
        p = _WHITE.match(text, p + 1).end()  # type: ignore[union-attr]
        if p < len(text) and text[p] == "<":
            k = self._next(self._angle, p + 1)
            if k < len(text) and text[k] == ">" and (rest := self._closing(k + 1)):
                return rest[0], p, k + 1, rest[1]
        plain = self._plain_dest(p)
        return (plain[0], p, plain[1], plain[2]) if plain else None

    def _label_end(self, ls: int) -> int:
        """Where the label that starts at ls ends in a link, -1 for none. The `]` that
        pairs with its `[` wins, whatever the label holds (one left as written is read
        on from inside); where it makes no link, the ends a pattern would try, for a
        label without a `[` of its own."""
        pair = self.pairs.get(ls - 1)
        if pair is not None and self._after(pair + 1):
            return pair
        end = self._pattern_end(ls)
        k = bisect_left(self._open, ls)
        return -1 if k < len(self._open) and self._open[k] < end else end

    def _pattern_end(self, ls: int) -> int:
        """The label end the pattern's backtracking finds."""
        stop = self._next(self._label, ls)
        if (k := bisect_left(self._ok_even, ls)) < len(self._ok_even) and self._ok_even[k] < stop:
            return self._ok_even[k]
        if self._ends_link(stop):
            return stop
        if (k := bisect_left(self._ok_odd, stop) - 1) >= 0 and self._ok_odd[k] >= ls:
            return self._ok_odd[k]
        return -1

    def _ends_link(self, p: int) -> bool:
        """A `]` stands at p and a link's `(…)` after it."""
        return self.text[p:p + 1] == "]" and self._after(p + 1) is not None

    def inline_at(self, p: int) -> bool:
        """An inline link's `(…)` stands at p, its destination without blanks."""
        return self._after(p) is not None and p not in self._spaced

    def link_at(self, q: int, pos: int) -> _Link | None:
        """The link at q (a `!` or `[`), the word before it that `pre` folds
        too when that starts at pos or later."""
        text = self.text
        if text[q] == "!" and not _image(text, q + 1):
            return None  # an escaped `!` is text: the link starts at the `[`
        ls = q + 1 + (text[q] == "!")
        end = self._label_end(ls)
        found = self._after(end + 1) if end >= 0 else None
        if not found:
            return None
        stop_at, d_from, d_to, title = found
        label = (ls, ls) if ls - 1 in self.badges else (ls, end)
        return _Link(text, q, stop_at, self._pre_start(q, pos), label, (d_from, d_to), title,
                     end + 1 in self._spaced)

    def _pre_start(self, q: int, pos: int) -> int:
        """Where a word of `FOLD` and the blanks up to q start, else q."""
        j = q
        while j > pos and self.text[j - 1] in " \t":
            j -= 1
        for s in range(max(pos, j - 6), j - 2) if j < q else ():
            m = _BEFORE_LINK.match(self.text, s, q)
            if m and m.end() == q:
                return s
        return q

    def next(self, pos: int) -> _Link | None:
        """The first link that starts at pos or later."""
        if self._hit and self._hit.start() >= pos:
            return self._hit
        q = pos
        while not self._done and (m := _OPENER.search(self.text, q)):
            if link := self.link_at(m.start(), pos):
                self._hit = link
                return link
            q = m.start() + 1
        self._done, self._hit = True, None
        return None


_OPENER = re.compile(r"!?\[")


def _pairs(text: str) -> dict[int, int]:
    """Each `[` with the `]` that pairs with it, within a paragraph."""
    pairs: dict[int, int] = {}
    opened: list[int] = []
    for m in _BRACKET.finditer(text):
        if m[0] == "[":
            opened.append(m.start())
        elif m[0] == "]" and opened:
            pairs[opened.pop()] = m.start()
        elif m[0][0] == "\n":
            opened.clear()
    return pairs


def _spans_paragraph_end(text: str, at: int, shut: int, end: int) -> bool:
    """What follows the label of the link at `at`, from its `]` at `shut` to `end`, runs over
    something that ends the paragraph: the link opens in a heading line, or a later line of it
    ends the paragraph or is quoted deeper than the opening one."""
    nl = text.find("\n", shut, end)
    if nl < 0:
        return False
    marks = _OPENING_MARKS.match(text, text.rfind("\n", 0, at) + 1)
    assert marks  # it matches the empty string
    if _HEADING.match(text, marks.end()):
        return True
    depth = marks[0].count(">")
    while nl >= 0:
        quoted = _QUOTE_MARKS.match(text, nl + 1)
        if _ENDS_PARAGRAPH.match(text, nl + 1) or (quoted and quoted[0].count(">") > depth):
            return True
        nl = text.find("\n", nl + 1, end)
    return False


def _judged(message: str, one: Callable[[Any], str], link: _Link) -> tuple[str, int]:
    """A link judged, and where to read on. Mattermost may read a link further in (a `[`
    there), so one left as written is read on from inside; so is one with blanks in its
    destination, whose words are judged as text then.

    A link to be replaced whose title runs over the end of a paragraph is not replaced as a
    whole, which would drop the lines in the title: a blank after the label's `]` makes it no
    link, every other character stays, and what follows is read as text."""
    out = one(link)
    if out == message[link.start():link.end()]:
        if link.spaced or message.find("[", link.label_start, link.end()) >= 0:
            return message[link.start():link.at + 1], link.at + 1
    elif _spans_paragraph_end(message, link.at, link.shut, link.end()):
        return message[link.start():link.shut + 1] + " ", link.shut + 1
    return out, link.end()


def _bare_urls(message: str, one: Callable[[Any], str], a: int, stop: int, code: int) -> tuple[str, int]:
    """The text from a to stop, code only in doubt, with `one` of its bare URLs, and where it
    ends: a URL that starts before stop is read whole, up to the code at `code`."""
    out, pos = [], a
    for m in _URL.finditer(message, a, stop):
        # cut at stop: the URL is read on (the search itself stays within, so it stays linear)
        url = m if m.end() < stop else _URL.match(message, m.start(), code)
        assert url  # it matched up to stop already
        out += [message[pos:url.start()], one(url)]
        pos = url.end()
    end = max(pos, stop)
    return "".join(out) + message[pos:end], end


def _token(message: str, one: Callable[[Any], str], link: _Link | None, found: re.Match[str] | None,
           code: tuple[int, int], pos: int) -> tuple[str, int]:
    """What stands from pos on up to the next token, that token judged, and where it ends."""
    start, end = code
    loose = found is not None and found["code"] is not None
    # where the link goes first: before the next token, or inside code in doubt
    bound = min(start, found.end() if loose else found.start()) if found else start
    if link and link.start() < bound:
        before = message[pos:link.start()]
        piece, stop = _judged(message, one, link)
        return (_URL.sub(one, before) if loose else before) + piece, stop
    if found and loose:
        read, stop = _bare_urls(message, one, found.start(), min(found.end(), start), start)
        return message[pos:found.start()] + read, stop
    if found:
        return message[pos:found.start()] + one(found), found.end()
    return message[pos:end], end


# How often a text may be read over for the links inside other links.
_NESTED_READS = 8


def _read_again(link: _Link | None, pos: int) -> int:
    """The length of a link just left to be read from inside, at pos, else 0."""
    return link.end() - link.at if link and pos == link.at + 1 else 0


# What opens a link or a definition after a label.
_OPENS_LINK = re.compile(r"\](?=[(\[:])")


def _broken(message: str) -> str:
    """`message` with no link and no definition left outside code: what could not be
    judged to the end shows as written."""
    out, pos = [], 0
    for start, end in [*code_ranges(message), (len(message), len(message))]:
        out += [_OPENS_LINK.sub("] ", message[pos:start]), message[start:end]]
        pos = end
    return "".join(out)


def _before_code(found: re.Match[str], start: int) -> bool:
    """A token goes before the code from start on; so does an id alone in a code span,
    which is linked."""
    return found.start() < start or bool(found.start() == start and found["tid"])


def _each(message: str, one: Callable[[Any], str]) -> str:
    """`one` of every token, the rest as it was: the leftmost token wins, code,
    which stays, a link (from `_Links`) or what `_REST` finds."""
    links = _Links(message) if "](" in message else None
    code, k, out, pos = code_ranges(message), 0, [], 0
    read = 0  # the characters of the links left as written and read on from inside
    rest = _REST.search(message, pos)
    while pos < len(message):
        # The last `_REST` match is still the leftmost from `pos` while it starts at or
        # after it (search tries the starts in order), so search again only then: a
        # round that takes a link would otherwise rescan to the end every time (#627).
        if rest is not None and rest.start() < pos:
            rest = _REST.search(message, pos)
        while k < len(code) and code[k][0] < pos:
            k += 1
        span = code[k] if k < len(code) else (len(message), len(message))
        found = rest if rest and _before_code(rest, span[0]) else None
        link = links.next(pos) if links else None
        piece, pos = _token(message, one, link, found, span, pos)
        out.append(piece)
        read += _read_again(link, pos)
        if read > _NESTED_READS * len(message):
            # links nested so deep that reading each takes too long: none of them
            # stays one, each URL shows
            return _broken(message)
    return "".join(out)


def _brackets(text: str) -> list[int]:
    """For each position the `]` that a label read from there ends at, -1 where
    it meets a bracket or a blank line or the end first: one pass from the back,
    so that `[\\` repeated does not read to the end from every `[`."""
    shut = [-1] * (len(text) + 2)
    blank = False  # only blanks from here to the next line break
    for k in range(len(text) - 1, -1, -1):
        c = text[k]
        cut = c == "[" or (c == "\n" and blank)
        shut[k] = -1 if cut else shut[k + 2] if c == "\\" else k if c == "]" else shut[k + 1]
        blank = c == "\n" or (blank and c in " \t\r")
    return shut


def _past_gap(text: str, p: int) -> int:
    """Where the blanks from p end, p where none stand there."""
    m = _GAP.match(text, p)
    return m.end() if m else p


def _outer_end(text: str, links: _Links, p: int) -> int:
    """The end of a usage's text with brackets inside, at the `[` at p: only before a ref,
    else the inner pair is the usage; -1 for none."""
    close = links.pairs.get(p, -1)
    if close < 0 or close - p > _LABEL_MAX:
        return -1
    return close if text.startswith("[", _past_gap(text, close + 1)) else -1


def _usage(text: str, shut: list[int], links: _Links, defined: set[int], i: int) -> tuple[str, str, int] | None:
    """The reference link `[text][ref]`, `[text][]` or `[text]` at i, with an optional
    `!`: its text, its ref and where it ends. A `[text]` before an inline link's
    destination, or one that is a definition for sure (`defined`), is none. Where blanks
    stand before the `[ref]`, the usage ends with its text: only that is replaced."""
    p = i + (text[i] == "!")
    close = shut[p + 1] if shut[p + 1] >= 0 else _outer_end(text, links, p)
    if close < 0:
        return None
    label, end = text[p + 1:close], close + 1

    at = _past_gap(text, end)
    if text.startswith("[", at) and shut[at + 1] >= 0 and not (at in defined and text.startswith(":", shut[at + 1] + 1)):
        return label, text[at + 1:shut[at + 1]], shut[at + 1] + 1 if at == end else end
    if text[end:end + 1] == ":" and i in defined:
        return None
    return None if links.inline_at(end) else (label, "", end)


def _replaced(label: str, url: str, size: int, grown: int) -> tuple[str, int]:
    """What stands for an odd usage of `size` characters, and the growth so far."""
    rep = _written_out(label, url) if grown <= REF_GROWTH_MAX else ""
    if rep and grown + len(rep) - size <= REF_GROWTH_MAX:
        return rep, grown + len(rep) - size
    return _removed(label), REF_GROWTH_MAX + 1


def _refs(message: str, own: str, grown: int) -> tuple[str, int]:
    """A reference link whose definition makes it odd is written out like an
    odd inline link: label plus full URL, at the usage. The definition line stays
    (a renderer shows none), so it cannot show the label over the real target."""
    defs, lines = _definitions(message)
    if not defs:
        return message, grown
    shut, links, code = _brackets(message), _Links(message), code_ranges(message)
    starts, defined = [a for a, _ in code], _definition_lines(message, lines)
    out, pos, done = [], 0, 0
    judged = _Judged(defs, own)
    while m := _OPENER.search(message, pos):
        k = bisect_right(starts, m.start()) - 1
        if k >= 0 and m.start() < code[k][1]:
            pos = code[k][1]
            continue
        # an undefined ref makes no link: what follows the `[` is read on
        pos = m.start() + 1
        use = _usage(message, shut, links, defined, m.start())
        if not use:
            continue
        text = use[0]
        shown = links.shown(m.start(), text)
        url, end = _odd_usage(message, judged, m.start(), use, shown)
        # else Mattermost may read a link further in: read on from there
        if url is not None:
            rep, grown = _replaced(text, url, end - m.start(), grown)
            out += [message[done:m.start()], rep]
            done = pos = end
    return "".join(out) + message[done:], grown


class _Judged:
    """What one reference pass has judged: each destination once, however many usage texts
    stand over it, and each pair of text and ref once."""

    def __init__(self, defs: dict[str, list[str]], own: str) -> None:
        self.defs, self.own = defs, own
        self.dests: dict[str, _Dest] = {}
        self.found: dict[tuple[str, str], str | None] = {}

    def _odd(self, text: str, url: str) -> bool:
        if url not in self.dests:
            self.dests[url] = _Dest(url)
        return _misleads(text, self.dests[url], self.own)

    def odd_url(self, text: str, ref: str) -> str | None:
        """The first URL of `ref`'s definitions that is odd under `text`."""
        if (text, ref) not in self.found:
            urls = self.defs.get(_norm(_QUOTE.sub("\n", ref)), [])
            self.found[text, ref] = urls[0] if len(urls) > _DEFS_MAX else next(
                (u for u in urls if self._odd(text, u)), None)
        return self.found[text, ref]


def _odd_usage(message: str, judged: _Judged, at: int, use: tuple[str, str, int],
               shown: str) -> tuple[str | None, int]:
    """The odd URL of the reference usage at `at`, None where there is none, and where what
    it replaces ends."""
    text, ref, end = use
    url = judged.odd_url(shown, ref or text)
    short = at + (message[at] == "!") + len(text) + 2  # behind `[text]`
    # Mattermost may take `[text]` alone where the ref is undefined, over lines or apart
    if url is None and ref and (end == short or "\n" in ref or _norm(ref) not in judged.defs):
        return judged.odd_url(shown, text), short
    # lines that end the paragraph stay, only the text is replaced
    if url is not None and _spans_paragraph_end(message, at, short - 1, end):
        end = short
    return url, end


def _bare(text: str) -> str:
    url = text.strip("<>")
    return text.replace(url, _ascii(url)) if _odd_host(url) else text


_FENCE = re.compile(r"\s*(`{3,}|~{3,})")
_ROW = re.compile(r"\s*\|")
_RULE = re.compile(r"\s*(?:\|\s*)?:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*(?:\|\s*)?")


def _tables(message: str) -> str:
    """Mattermost renders a table only after a blank line: give it one."""
    lines, fence = message.split("\n"), ""
    out: list[str] = []
    for i, line in enumerate(lines):
        if m := _FENCE.match(line):
            mark = m[1]
            if not fence:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence):
                fence = ""
        elif (not fence and out and out[-1].strip() and not _ROW.match(out[-1])
              and _ROW.match(line) and i + 1 < len(lines) and _RULE.fullmatch(lines[i + 1])):
            out.append("")
        out.append(line)
    return "\n".join(out)


# Looks after the first one, at most: each takes brackets away, so a text settles.
_PASSES = 3


def _settled(message: str, own: str, one: Callable[[Any], str]) -> str:
    """Reference links and every token judged, and once more where that changed the
    text: a label written out can start a definition or a link of its own."""
    def again(m: _Hit) -> str:
        """The second look judges links and URLs only, never an id."""
        if m["bare"]:
            return _bare(m["bare"])
        if m["link"] and _odd(m["label"], _dest(m), own):
            return (m["pre"] or "") + _written_out(m["label"], _dest(m))
        return str(m[0])
    refs, grown = _refs(message, own, 0)
    out, before = _each(refs, one), message
    for _ in range(_PASSES):
        if out == before:
            return out
        refs, grown = _refs(out, own, grown)
        out, before = _each(refs, again), out
    return out if out == before else _broken(out)


def send(message: str, *, post_url: str,
         ask_title: Callable[[str], str] | None = None) -> str:
    """A post as the human sees it: post ids as permalinks to `post_url` + id,
    odd links written out, a blank line before a table. `ask_title` gives an
    ask's headline by its id ('' when unknown), asked only for `ask <id>`."""
    message = _tables(spaced(message))

    def one(m: _Hit) -> str:
        if m["bare"]:
            return _bare(m["bare"])
        pre, label = m["pre"] or "", (m["label"] or "").strip().strip("`")
        if m["link"] and not (post_url and not m["link"].startswith("!")
                              and _ID.fullmatch(label) and _dest(m) == post_url + label):
            return pre + (_written_out(m["label"], _dest(m))
                          if _odd(m["label"], _dest(m), post_url) else m["link"])
        pid = m["id"] or m["tid"] or label
        if not post_url:
            return str(m[0])
        # RT-6.15 step 2: a short label, the id in the URL. A word at the
        # post's start is its bus word (a2a.word): it stays outside the link.
        if pre and m.string[:m.start()].strip():
            if m["word"].lower() == ASK:
                title = headline(ask_title(pid) if ask_title else "") or ASK_LABEL
                return f'[{_label(title)}]({post_url}{pid} "{ASK}")'
            return f"[{m['word']}]({post_url}{pid})"
        return f"{pre}[{LABEL}]({post_url}{pid})"
    return _settled(message, post_url, one)


def asks_in(message: str, *, post_url: str) -> list[str]:
    """The ids `send` links as asks (`ask <id>`, ``ask `<id>` ``), each once, in
    order: the ones whose headline the caller looks up first."""
    ids: list[str] = []

    def note(pid: str) -> str:
        ids.append(pid)
        return ""
    send(message, post_url=post_url, ask_title=note)
    return list(dict.fromkeys(ids))


def read(message: str, *, post_url: str) -> str:
    """A post as an agent reads it: the bus's permalinks as bare ids, odd links
    written out."""
    def one(m: _Hit) -> str:
        if m["bare"]:
            return _bare(m["bare"])
        pre, url = m["pre"] or "", _dest(m) if m["url"] else ""
        if m["id"] or m["tid"]:
            return str(m[0])
        label = m["label"].strip("`")
        pid = url[len(post_url):] if post_url and url.startswith(post_url) else ""
        if _ID.fullmatch(pid) and not m["link"].startswith("!"):
            # RT-6.15 step 3: the short labels of step 2 read as the id again.
            if label == pid:
                return pre + str(m["label"])
            if label == LABEL:
                return pre + pid
            if label.lower() in FOLD:
                return f"{pre}{label} {pid}"
            if m["title"] == ASK:
                return f"{pre}{ASK} {pid}"
        return pre + (_written_out(m["label"], url) if _odd(m["label"], url, post_url)
                      else m["link"])
    return _settled(spaced(message), post_url, one)


def read_post(post: dict[str, Any], post_url: str) -> dict[str, Any]:
    if post.get("message"):
        post["message"] = read(post["message"], post_url=post_url)
    return post


def card_texts(cards: list[Any], edit: Callable[[str], str]) -> list[Any]:
    """Message attachment cards with `edit` applied to what a human reads in them: title (an
    ask's question, since 0.71.27), pretext, text and the fields' values (RT-6.15 step 6).
    Field titles and the fallback are the server's own plain text. The adapter's
    attachment_texts and the NATS port's ask card (nats_port.ask_wire, #599) both use it."""
    edited: list[Any] = []
    for card in cards:
        if isinstance(card, Mapping):
            card = dict(card)
            for key in ("title", "pretext", "text"):
                if isinstance(card.get(key), str):
                    card[key] = edit(card[key])
            if isinstance(card.get("fields"), list):
                card["fields"] = [{**f, "value": edit(f["value"])}
                                  if isinstance(f, Mapping) and isinstance(f.get("value"), str) else f
                                  for f in card["fields"]]
        edited.append(card)
    return edited
