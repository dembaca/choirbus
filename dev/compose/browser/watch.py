"""What the browser saw go wrong while a test did its steps (#1810): an uncaught error of a page, and an answer of the
console's that is an error and not expected. Either fails the test. The words are for a public log: of an address no
query, of an answer's body the state word, of a page's error its type and its place, never its text. Standard library
only, no browser: the tests of this need neither."""

from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import urlsplit

from scrub import home_of, homes_sent_to, made_here, place, state_word

_TYPE = re.compile(r"[A-Za-z]{1,40}")
_FRAME = re.compile(r"^\s+at [^\n]*?(https?://[^\s()?#]+)(?:[?#][^\s():]*)?:(\d+):(\d+)\)?$", re.MULTILINE)
# The one 403 a page may get: see `_is_expected`.
SEND = ("POST", "/v1/trust/send")

Body = Callable[[], "str | bytes | None"]


class PageFault(AssertionError):
    """The page went wrong beside the test's steps."""


def _is_expected(status: int, method: str, path: str, state: str, home: str, only_in: str = "") -> bool:
    """Whether a sound console gives a page this answer. Nothing else at or above 400 came in any run so far, a 401
    before the sign-in neither: the first page a test opens is `/login`.

    - 429, everywhere: the login service takes ten requests of a person at once, then two a second. The page
      does not try again, which is #1883: this exception goes when that is fixed.
    - 403 `refused` of `POST /v1/trust/send`: the page sends a setting to every home of the person and passes over
      one where no agent of theirs runs (console/web/src/ui/approvalsSign.ts). That holds for the homes of the seed.
      A home of the tests' own has the person's agent in it before they sign in, so there it is a fault, unless the
      test said that the person's agents run in one home alone (`only_in`, `Watch.agents_only_in`)."""
    if status == 429:
        return True
    return (status, method, path, state) == (403, *SEND, "refused") and home != "" and (
        not made_here(home) or (only_in != "" and home != only_in))


def _home(sent: Callable[[], str | None]) -> tuple[str | None, str]:
    try:
        text = sent()
    except Exception:  # noqa: BLE001 - as below
        text = None
    return text, home_of(text)


def _word(read: Body) -> str:
    try:
        return state_word(read())
    except Exception:  # noqa: BLE001 - whatever the browser says, its text may quote the answer
        return "its answer could not be read"


class Watch:
    """One test's browsers, all of them."""

    def __init__(self, console: str) -> None:
        self._console = console
        self._expected: list[str] = []
        self._settings: list[str | None] = []   # what was sent with a refused setting; only the homes are counted
        self._faults: list[str] = []
        self._only_in = ""
        self._made_up = ""

    def agents_only_in(self, home: str) -> None:
        """For a test that signs a setting for all homes of a person who has homes of other tests too, whose agents ended
        with them: `refused` is expected for each of those, and stays a fault for `home`, where this test's agent runs."""
        self._only_in = home

    def one_refusal_in(self, home: str) -> None:
        """For the test that itself answers one send to `home` with `refused` in the console's place: that one is
        expected. The next is the console's own and a fault again."""
        self._made_up = home

    def _is_made_up(self, status: int, method: str, path: str, state: str, home: str) -> bool:
        if (status, method, path, state) != (403, *SEND, "refused") or home == "" or home != self._made_up:
            return False
        self._made_up = ""
        return True

    def answered(self, status: int, method: str, url: str, sent: Callable[[], str | None], body: Body) -> None:
        if status < 400 or not url.startswith(f"{self._console}/"):
            return
        path, home, state = urlsplit(url).path, "", ""
        said = f"{status} {method} {place(url)}"
        if status != 429:
            state = _word(body)
            said += f" ({state})"
        if (method, path) == SEND and status == 403:
            text, home = _home(sent)
            self._settings.append(text)
        expected = _is_expected(status, method, path, state, home, self._only_in) \
            or self._is_made_up(status, method, path, state, home)
        (self._expected if expected else self._faults).append(said)

    def page_error(self, name: str | None, stack: str | None) -> None:
        kind = name if name and _TYPE.fullmatch(name) else "an error of no plain type"
        frame = _FRAME.search(stack or "")
        where = f"{place(frame[1])}:{frame[2]}:{frame[3]}" if frame else "a place it does not tell"
        self._faults.append(f"uncaught {kind} at {where}")

    def notes(self) -> list[str]:
        """What is expected, for the log."""
        busy = len([one for one in self._expected if one.startswith("429 ")])
        said = [f"what the console refused the page: {', '.join(self._expected)}"] * bool(self._expected)
        said += [f"answers with 429, allowed until #1883 is fixed: {busy}"] * bool(busy)
        return said + [f"refused settings: {homes_sent_to(self._settings)}"] * bool(self._settings)

    def check(self) -> None:
        """Raises what went wrong since the last check."""
        faults, self._faults = self._faults, []
        if faults:
            raise PageFault(f"the page went wrong: {'; '.join(faults)}")
