"""The browser test's fixtures (#1810). Playwright and the stack's helpers are imported inside them, so a pytest
run that only walks through this directory needs neither."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

if TYPE_CHECKING:
    from agents import BusAgent
    from playwright.sync_api import Browser, BrowserContext, Page, Response


CONTEXTS: pytest.StashKey[list[BrowserContext]] = pytest.StashKey()     # the browsers a test opened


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
    for number, page in enumerate(pages, 1):
        from steps import picture_of_failure

        print(picture_of_failure(page, f"failure-{item.name}-{number}"))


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
    """A browser of a person's own, with no cookies: `new_context(width=390)` for a narrow one."""
    from playwright.sync_api import Error
    from scrub import homes_sent_to, place, state_word
    from smoke_common import CONSOLE

    opened: list[BrowserContext] = []
    request.node.stash[CONTEXTS] = opened
    refused: list[str] = []
    settings: list[str | None] = []     # the refused sends of a person's own settings; only their homes are counted

    def why(response: Response) -> str:
        """The state word of a refused send of a setting: which of the console's reasons it was."""
        if response.status != 403 or urlsplit(response.url).path != "/v1/trust/send":
            return ""
        settings.append(response.request.post_data)
        try:
            return f" ({state_word(response.body())})"
        except Error:
            return " (its answer could not be read)"

    def note(response: Response) -> None:
        if response.status >= 400 and response.url.startswith(f"{CONSOLE}/"):
            refused.append(f"{response.status} {response.request.method} {place(response.url)}{why(response)}")

    def make(width: int = 1280, height: int = 900) -> BrowserContext:
        opened.append(chromium.new_context(viewport={"width": width, "height": height}, locale="en-US"))
        opened[-1].on("response", note)
        return opened[-1]

    yield make
    if refused:
        print(f"what the console refused the page: {', '.join(refused)}")
    if settings:
        print(f"refused settings: {homes_sent_to(settings)}")
    for context in opened:
        context.close()


@pytest.fixture
def page(new_context: Callable[..., BrowserContext]) -> Page:
    return new_context().new_page()


@pytest.fixture(scope="session")
def first_home(stack: None) -> None:
    """A home nobody uses, made before all others: the way round a gap of the bridge that these tests met
    (#1882; services/bridge/cmd/bridged/renew.go, RT-6.36 step 9). The homes in the bridge's first list after its start count
    as those its credential holds; one made between the start and that list is not in it. The bridge then may not
    speak there (NATS: Publish Violation on `presence.bridge.<home>.v1`) and agents cannot ask there until another home
    comes or the credential runs out (an hour). In the runs of this stack that gap lasted past the first two homes.
    Take this out once the bridge asks for the rights itself: the tests then prove it."""
    from steps import make_home

    make_home("carol", f"browser-first-{time.time_ns() // 1_000_000}")
    time.sleep(10)      # the bridge's first list is taken, so that the next home makes it connect again


@pytest.fixture
def home(first_home: None) -> Callable[[str], str]:
    """`home("carol")`: a new home of carol's."""
    from steps import make_home

    return lambda user: make_home(user, f"browser-{time.time_ns() // 1_000_000}")


@pytest.fixture
def no_passkeys(stack: None) -> Iterator[Callable[[str], None]]:
    """`no_passkeys("carol")`: her key list is empty now and is emptied after the test, so that every test may add
    a first passkey, in whatever order they run."""
    from steps import drop_passkeys

    people: list[str] = []

    def clear(user: str) -> None:
        drop_passkeys(user)
        people.append(user)

    yield clear
    for user in people:
        drop_passkeys(user)


@pytest.fixture
def agent(stack: None) -> Iterator[Callable[[str, str], BusAgent]]:
    """`agent("carol", home)`: an agent of carol's in that home, on the bus until the test ends. Start it before the
    person signs in in the browser: a login's rights in a home come with the credential made at the sign-in."""
    from agents import BusAgent

    running: list[BusAgent] = []

    def start(person: str, home: str) -> BusAgent:
        running.append(BusAgent(f"browser-{len(running) + 1}", person, home))
        return running[-1].start()

    yield start
    for one in running:
        one.stop()


@pytest.fixture
def screenshot() -> Callable[[Page, str], Path]:
    from steps import screenshot as take

    return take
