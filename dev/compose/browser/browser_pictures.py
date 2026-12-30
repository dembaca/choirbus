"""Pictures of the console's views, wide and narrow, light and dark, with something in them (#1810, #311). They are for
a person to look at: the test proves only that every view opens with its content, not that it looks right.

bob and not carol: only an operator has the Stats page. He owns two homes, and in one of them three agents:
the coordinator and another, each with an open ask, and one whose question was answered."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.sync_api import Error, Page, Route
from smoke_common import CONSOLE
from steps import (
    StepFailed, agent_row, agent_title, answer_button, ask_item, coordinator_option, coordinator_switch, goal,
    home_row, open_home, send_answer, show_asks, show_range, show_view, sign_in, unfold_ask, view_heading,
)

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "bob"
WIDTHS = (1280, 390)
THEMES = ("light", "dark")
GOAL = "Show the console in pictures"
QUESTION = "Which way first?"
SETTLED_MS = 1500   # numbers, charts and fonts after the content the test waits for


def _writes_a_goal(agents: list[BusAgent], timeout: float = 120) -> BusAgent:
    """Whichever holds the home's crown writes its goal record; that one. The claims settle within a minute."""
    goals = [{"id": "pictures", "title": GOAL, "state": "active", "estimate": {"percent": 40},
              "steps": [{"name": "Fill the views", "state": "done"}, {"name": "Take the pictures", "state": "in-progress"},
                        {"name": "Look at them", "state": "waits-human", "who": PERSON}]}]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for one in agents:
            got = one.call("goal", action="write", goals=goals)
            if isinstance(got, dict) and got.get("stored"):
                return one
        time.sleep(3)
    raise StepFailed(f"no agent of the home could write its goals within {timeout:.0f} s")


def _fill(page: Page, agents: list[BusAgent]) -> tuple[BusAgent, str]:
    """A goal, an answered ask, and an open one each of the coordinator and of another agent; the coordinator, and
    the question of its ask. The third agent asks what is answered: its next ask would wait in its queue."""
    crown = _writes_a_goal(agents)
    other, third = (one for one in agents if one is not crown)
    asked = third.ask(need=QUESTION, kind="question", ask_class="approach", only_human=True,
                      answers=["Compact at turn end", "Ask before each step"], context="Both ways lead there.")
    show_view(page, "asks")
    send_answer(unfold_ask(page, QUESTION), "Compact at turn end")
    assert third.answer_to(asked).get("chosen") == "Compact at turn end"
    needs = [one.ask_to_merge(number)[1] for number, one in enumerate((crown, other), start=10)]
    for need in needs:
        ask_item(page, need).wait_for(timeout=45_000)
    return crown, needs[0]


def _temporary_looks(page: Page, need: str, screenshot: Callable[[Page, str], Path]) -> None:
    """TEMPORARY (#311): the ask in the drawer while it waits and once its answer is out, which the test makes up in the
    server's answer (`sent`); and where the activity chart's labels and the next line stand."""
    def with_sent(route: Route) -> None:
        answer = route.fetch()
        rows = answer.json()
        for row in rows:
            if row.get("need") == need:
                row["sent"] = "go"
        route.fulfill(response=answer, json=rows)

    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        row = next(row for row in page.context.request.get(f"{CONSOLE}/v1/asks").json() if row.get("need") == need)
        page.goto(f"{CONSOLE}/?view=agents&agent={row['by']}&ask={row['id']}")
        drawer = page.get_by_role("complementary", name="Detail")
        drawer.wait_for()
        page.wait_for_timeout(SETTLED_MS)
        for name in ("waits", "sent"):
            if name == "sent":
                page.route("**/v1/asks*", with_sent)
                try:
                    drawer.locator(".chip--sent").first.wait_for(timeout=45_000)
                except Error:
                    print(f"CHECK NOT OK: no sent chip in the drawer at {width}")
            print(f"drawer, {name}, {width}: {drawer.get_by_role('region', name='The ask').locator('.chip').all_inner_texts()}")
            for theme in THEMES:
                page.emulate_media(color_scheme=theme)
                page.wait_for_timeout(300)
                screenshot(page, f"ask-drawer-{name}-{width}-{theme}")
        page.unroute("**/v1/asks*")
        for _ in range(6):      # the agents' first numbers come a few minutes after their start
            page.goto(f"{CONSOLE}/?view=stats")
            show_range(page, "24 h")
            page.wait_for_timeout(SETTLED_MS)
            if page.locator(".stats-activity__plot").count():
                break
            page.wait_for_timeout(20_000)
        print(f"activity chart, {width}: " + str(page.evaluate("""() => {
          const y = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round) }
          const labels = [...document.querySelectorAll(".stats-activity__label")].filter((e) => e.offsetParent && e.innerText).map(y)
          const plot = document.querySelector(".stats-activity__plot"), next = plot?.nextElementSibling
          return { labels, plot: plot ? y(plot) : null, next: next ? y(next) : null } }""")))


def test_every_view_has_its_picture(page: Page, home: Callable[[str], str], agent: Callable[[str, str], BusAgent],
                                    screenshot: Callable[[Page, str], Path]) -> None:
    here, other = home(PERSON), home(PERSON)
    agents = [agent(PERSON, here) for _ in range(3)]
    sign_in(page, PERSON)
    crown, need = _fill(page, agents)

    def agents_view() -> None:
        for one in agents:
            agent_row(page, one.name).wait_for()

    def asks() -> None:
        answer_button(unfold_ask(page, need), "go").wait_for()

    def answered() -> None:
        show_asks(page, "Answered")
        ask_item(page, QUESTION).wait_for()

    def homes() -> None:
        for name in (here, other):
            home_row(page, name).wait_for()

    def coordinator() -> None:
        open_home(page, here)
        coordinator_option(page, here, coordinator=False).click()   # picked, not signed: "Save with passkey" shows
        coordinator_switch(page, here).wait_for()
        # the picture holds the whole page: scrolled, the header that stays on top would stand in its middle
        page.evaluate("window.scrollTo(0, 0)")

    # the picture's name: the view, the rest of its address, and what must be there
    pictures: dict[str, tuple[str, str, Callable[[], None]]] = {
        "agents": ("agents", "", agents_view),
        "agent-card": ("agents", f"&agent={crown.name}", lambda: agent_title(page).wait_for()),
        "asks": ("asks", "", asks),
        "asks-answered": ("asks", "", answered),
        "progress": ("progress", "", lambda: goal(page, GOAL).wait_for()),
        "stats": ("stats", "", lambda: None),
        "stats-24h": ("stats", "", lambda: show_range(page, "24 h")),
        "homes": ("homes", "", homes),
        "homes-coordinator": ("homes", "", coordinator),
    }
    for name, (view, more, ready) in pictures.items():
        for width in WIDTHS:
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(f"{CONSOLE}/?view={view}{more}")  # loaded anew: a narrow window starts with the panel folded
            view_heading(page, view).wait_for()
            ready()
            page.wait_for_timeout(SETTLED_MS)
            for theme in THEMES:
                page.emulate_media(color_scheme=theme)
                page.wait_for_timeout(300)
                screenshot(page, f"{name}-{width}-{theme}")
    _temporary_looks(page, need, screenshot)
