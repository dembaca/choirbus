"""The console after the bus goes away and comes back (#1810): the page keeps what it has, says that it reads nothing,
and reads again by itself, with no reload and no second sign-in.

The outage is the test's own: `docker compose stop nats`, until the page's own ten seconds are over, and `start` again.
A `restart` is the wrong shape here, since it is usually over within those ten seconds, and a page that never noticed
proves nothing. What the page does while it reads nothing is `console/web/src/ui/BusReading.tsx`: one notice for the
whole app, and no list called empty in its place. The console's reading comes back by itself (`nats_read.py`,
`fleet.py`), so the notice goes without the person touching the page.

What this does not prove: that an answer sent while the bus was away arrives, which is the ask's own way (#1897), and
any other service's restart — the bridge's own is the smoke test's row (`smoke_rows_wake.py`).

bob: carol's logins are taken by her other tests (the login service holds eight logins of a person at once).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import Page, expect
from smoke_common import CONSOLE
from steps import agent_row, ask_item, bus_notice, service, show_view, sign_in, unfold_ask

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "bob"
AWAY_SEC = 45       # the page says so after ten seconds without a read, and it reads every 30 s while it reads the bus
BACK_SEC = 75       # while it reads nothing it reads again every 5 s, so the notice goes soon after the bus is back
MARK = "window.__cbBusTest = 'the page that was already open'"     # the page keeps it; a reload would lose it


@pytest.mark.timeout(240)       # the outage, the way back and one more question, with room
def test_the_page_reads_again_after_the_bus_was_away(
        page: Page, home: Callable[[str], str], agent: Callable[[str, str], BusAgent]) -> None:
    here = home(PERSON)
    one = agent(PERSON, here)
    sign_in(page, PERSON)
    page.goto(f"{CONSOLE}/?view=asks")
    first, need = one.ask_to_merge(5)
    item = unfold_ask(page, need)
    expect(bus_notice(page)).to_have_count(0)
    at = page.url
    page.evaluate(MARK)

    service("stop", "nats")
    try:
        # what the page had stays on it, and the person is told that nothing is read
        expect(bus_notice(page)).to_be_visible(timeout=AWAY_SEC * 1000)
        expect(item).to_be_visible()
        expect(item.get_by_text(need, exact=True)).to_be_visible()
        assert page.url == at, "the page was not loaded again while the bus was away"
    finally:
        service("start", "nats")        # also after a failure here: the tests after this one need the bus

    # the notice goes by itself and the ask is read again: the login was neither ended nor made anew by hand
    expect(bus_notice(page)).to_have_count(0, timeout=BACK_SEC * 1000)
    expect(item).to_be_visible(timeout=BACK_SEC * 1000)
    assert page.url == at, "the page was not loaded again once the bus was back"
    assert page.evaluate("window.__cbBusTest") == "the page that was already open", "the same page, not a new one"

    # and it reads the bus, not only what it kept: a question asked now arrives on its own, and the agent is listed
    # The first question is still open, and an agent's second question to the same person waits behind it by design:
    # it is closed here, as `browser_closing_a_home.py` does, so the next one is posted and not queued.
    one.call("resolve_ask", post_id=first)
    _, need_again = one.ask_to_merge(6)
    show_view(page, "asks")
    expect(ask_item(page, need_again)).to_be_visible(timeout=BACK_SEC * 1000)
    show_view(page, "agents")
    expect(agent_row(page, one.name)).to_be_visible(timeout=BACK_SEC * 1000)
