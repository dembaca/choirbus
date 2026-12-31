"""The browser test's fixtures (#1810). Playwright and the stack's helpers are imported inside them, so a pytest
run that only walks through this directory needs neither."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from agents import BusAgent
    from playwright.sync_api import Browser, BrowserContext, Page, Response, WebError
    from watch import Watch


CONTEXTS: pytest.StashKey[list[BrowserContext]] = pytest.StashKey()     # the browsers a test opened
WATCH: pytest.StashKey[Watch] = pytest.StashKey()       # and what went wrong in them


# run.sh stops all tests after 19 minutes, and then nothing of what they said is printed. So a test begins only when it
# could use up its own limit, then PICTURE_SEC and TEARDOWN_SEC, and still end before that: the pictures (355 s) until
# 11:25, one of 300 s until 12:20, one of 240 s until 13:20, one of 180 s until 14:20, one of 150 s until 14:50. The nine
# tests before the steering roles took about 506 s together, 95 s less than reckoned one by one. By the higher reckoning
# and an estimate, not run yet, of 180 s for the roles: the pictures begin after 3:25, the removed passkey after 5:35
# (15 s more for the tab "Vibe"), the roles after 8:25, the next of 180 s after 11:25, the last, of 150 s, after 12:40,
# and all end after 13:15. Should the roles use their whole 300 s, the three after them still begin, the last after 14:40.
ALL_SEC = 1130      # the 19 minutes, less what pytest needs to start
# The two files that need the stack to themselves are not in this count: `run.sh browser-alone` runs them on a stack of
# their own, with its own limit (8 minutes, run.sh), and `run.sh` without a part ignores them. The bus's own outage
# (`browser_bus_restart.py`) is about 100 s of that, 150 s by its limit; the ninth sign-in is the other.
PICTURE_SEC = 30    # for all pictures of a failed test together
TEARDOWN_SEC = 60
BEGAN = time.monotonic()


def _limit(item: pytest.Item, seconds: float) -> None:
    """Another limit from here on, in the place of the one that runs."""
    from pytest_timeout import Settings

    item.config.hook.pytest_timeout_set_timer(item=item, settings=Settings(seconds, "signal", False, False))


def _end_all(item: pytest.Item, ends: Iterable[Callable[[], object]]) -> None:
    """Every one of them, also after one that fails or hangs; then the first error."""
    errors: list[BaseException] = []
    for end in ends:
        try:
            end()
        except pytest.fail.Exception as exc:    # the limit struck, and it strikes once: a new one for the rest
            errors.append(exc)
            _limit(item, PICTURE_SEC)
        except Exception as exc:  # noqa: BLE001 - raised below
            errors.append(exc)
    if errors:
        raise errors[0]


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    marker = item.get_closest_marker("timeout")
    own = float(marker.args[0] if marker else item.config.getini("timeout"))
    if time.monotonic() - BEGAN + own + PICTURE_SEC + TEARDOWN_SEC > ALL_SEC:
        pytest.fail("not begun: the tests before it took too long")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    """A limit of its own: after a failure pytest-timeout has taken the test's away."""
    _limit(item, TEARDOWN_SEC)
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    """A test whose steps all went well fails here when its pages did not, so that it leaves its pictures. What comes
    later, or beside a failure of the test's own, `new_context` raises at its end."""
    yield
    if (watch := item.stash.get(WATCH, None)) is not None:
        watch.check()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Iterator[None]:
    """An error's text goes to a public job log: without what was typed and without the codes in addresses.
    run.sh checks the whole output once more before it prints it (logcheck.py). A failed test leaves a picture of
    each page it had open, where the page may be shown (pictures.py)."""
    outcome: Any = yield
    report = outcome.get_result()
    if report.failed and report.longrepr is not None:
        from scrub import scrub

        report.longrepr = scrub(str(report.longrepr))
    if report.failed and report.when == "call":
        _pictures(item)


def _pictures(item: pytest.Item) -> None:
    pages = [page for context in item.stash.get(CONTEXTS, []) for page in context.pages]
    _limit(item, PICTURE_SEC)       # the test's own would strike here, outside of any test
    for number, page in enumerate(pages, 1):
        from steps import picture_of_failure

        try:
            print(picture_of_failure(page, f"failure-{item.name}-{number}"))
        except pytest.fail.Exception:
            print("no picture of the page: it took too long")
            break       # one that hangs is enough: the time is reckoned with one
    item.config.hook.pytest_timeout_cancel_timer(item=item)


@pytest.fixture(scope="session")
def stack() -> None:
    """The seeded stack, its console ready for a login. Only on a GitHub runner (README)."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.exit("the browser test runs only on a GitHub Actions runner (dev/compose/browser/README.md)", 2)
    from steps import wait_for_console

    wait_for_console()


@pytest.fixture(scope="session")
def chromium(stack: None) -> Iterator[Browser]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def new_context(chromium: Browser, request: pytest.FixtureRequest) -> Iterator[Callable[..., BrowserContext]]:
    """A browser of a person's own, with no cookies: `new_context(width=390)` for a narrow one. An uncaught error of
    a page and an unexpected answer of the console's fail the test (watch.py)."""
    from smoke_common import CONSOLE
    from watch import Watch

    opened: list[BrowserContext] = []
    request.node.stash[CONTEXTS] = opened
    watch = request.node.stash[WATCH] = Watch(CONSOLE)

    def answered(response: Response) -> None:
        asked = response.request
        watch.answered(response.status, asked.method, response.url, lambda: asked.post_data, response.body)

    def failed(error: WebError) -> None:
        watch.page_error(getattr(error.error, "name", None), getattr(error.error, "stack", None))

    def make(width: int = 1280, height: int = 900) -> BrowserContext:
        opened.append(chromium.new_context(viewport={"width": width, "height": height}, locale="en-US"))
        opened[-1].on("response", answered)
        opened[-1].on("weberror", failed)
        return opened[-1]

    yield make
    try:
        _end_all(request.node, [context.close for context in opened])
    finally:    # after the closing: what was still on its way has come with it
        for note in watch.notes():
            print(note)
        watch.check()


@pytest.fixture
def page(new_context: Callable[..., BrowserContext]) -> Page:
    return new_context().new_page()


@pytest.fixture
def agents_only_in(new_context: Callable[..., BrowserContext], request: pytest.FixtureRequest) -> Callable[[str], None]:
    """`agents_only_in(home)`: the person has homes of other tests, whose agents ended with them (watch.py)."""
    return request.node.stash[WATCH].agents_only_in


@pytest.fixture
def one_refusal_in(new_context: Callable[..., BrowserContext], request: pytest.FixtureRequest) -> Callable[[str], None]:
    """`one_refusal_in(home)`: the test answers one send to that home itself, with a refusal (watch.py)."""
    return request.node.stash[WATCH].one_refusal_in


@pytest.fixture(scope="session")
def first_home(stack: None) -> None:
    """A home nobody uses, made before all others: the way round a gap of the bridge that these tests met
    (#1882; services/bridge/cmd/bridged/renew.go, RT-6.36 step 9). The homes in the bridge's first list after its start count
    as those its credential holds; one made between the start and that list is not in it. The bridge then may not
    speak there (NATS: Publish Violation on `presence.bridge.<home>.v1`) and agents cannot ask there until another home
    comes or the credential runs out (an hour). In the runs of this stack that gap lasted past the first two homes.
    Take this out once the bridge asks for the rights itself: the tests then prove it."""
    from scrub import MADE_HERE
    from steps import make_home

    make_home("carol", f"{MADE_HERE}first-{time.time_ns() // 1_000_000}")
    time.sleep(10)      # the bridge's first list is taken, so that the next home makes it connect again


@pytest.fixture
def home(first_home: None) -> Callable[[str], str]:
    """`home("carol")`: a new home of carol's."""
    from scrub import MADE_HERE
    from steps import make_home

    return lambda user: make_home(user, f"{MADE_HERE}{time.time_ns() // 1_000_000}")


@pytest.fixture
def member(stack: None, request: pytest.FixtureRequest) -> Iterator[Callable[[str, str, str], None]]:
    """`member("frank", home, "dana")`: dana is a member of frank's home until the test ends. Left in it, a setting that
    she signs for all her homes in another test would be refused there, which is a fault (watch.py)."""
    from steps import add_member, drop_member

    added: list[tuple[str, str, str]] = []

    def add(owner: str, home: str, person: str) -> None:
        add_member(owner, home, person)
        added.append((owner, home, person))

    yield add
    _end_all(request.node, [partial(drop_member, *one) for one in added])


@pytest.fixture
def no_passkeys(stack: None, request: pytest.FixtureRequest) -> Iterator[Callable[[str], None]]:
    """`no_passkeys("carol")`: her key list is empty now and is emptied after the test, so that every test may add
    a first passkey, in whatever order they run."""
    from steps import drop_passkeys

    people: list[str] = []

    def clear(user: str) -> None:
        drop_passkeys(user)
        people.append(user)

    yield clear
    _end_all(request.node, [partial(drop_passkeys, user) for user in people])


@pytest.fixture
def new_agent(stack: None, request: pytest.FixtureRequest) -> Iterator[Callable[..., BusAgent]]:
    """An agent that its caller starts at once; it is ended with the test (`agent`, `agent_pair`); `host=True`: it
    plays Claude Code, its session's host, and opens permission prompts (`agents.py`)."""
    from agents import BusAgent

    running: list[BusAgent] = []

    def make(person: str, home: str, host: bool = False, **env: str) -> BusAgent:
        running.append(BusAgent(f"browser-{len(running) + 1}", person, home, host=host, **env))
        return running[-1]

    yield make
    # all told first: they end side by side, so that several that hang still fit into TEARDOWN_SEC
    _end_all(request.node, [one.end for one in running] + [one.stop for one in running])


@pytest.fixture
def agent(new_agent: Callable[..., BusAgent]) -> Callable[..., BusAgent]:
    """`agent("carol", home)`: an agent of carol's in that home, on the bus until the test ends; further settings of its
    host by name. Start it before the person signs in in the browser: a login's rights in a home come with the credential
    made at the sign-in. Only what a person who is no operator signs goes out under a credential of its own, made then."""
    return lambda person, home, host=False, **env: new_agent(person, home, host=host, **env).start()


@pytest.fixture
def agent_pair(new_agent: Callable[..., BusAgent]) -> Callable[[str, str], tuple[BusAgent, BusAgent]]:
    """`agent_pair("frank", home)`: two agents as `agent` starts them, both at once."""
    from agents import start_together

    def start(person: str, home: str) -> tuple[BusAgent, BusAgent]:
        pair = (new_agent(person, home), new_agent(person, home))
        start_together(pair)
        return pair

    return start


@pytest.fixture
def screenshot() -> Callable[[Page, str], Path]:
    from steps import screenshot as take

    return take
