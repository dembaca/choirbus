"""Pictures of the console's views, wide and narrow, light and dark, with something in them (#1810, #311). They are for
a person to look at: the test proves only that every view opens with its content, not that it looks right.

bob and not carol: only an operator has the Stats page. He owns two homes, and in one of them three agents:
the coordinator and another, each with an open ask, and one whose question was answered."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import Page
from smoke_common import CONSOLE
from steps import (
    MADE_UP_JOIN, StepFailed, agent_row, agent_title, answer_button, ask_item, asks_card, coordinator_option, goal,
    home_row, made_up_join, open_home, save_button, send_answer, show_add_agent, show_asks, show_range, show_view, sign_in,
    unfold_ask, view_heading,
)

PICTURES_SEC = 355      # twice what ten views take by the time of the first nine, each loaded twice and pictured four times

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
    assert third.answer_to(asked).get("chosen") == "Compact at turn end", "the agent got the answer that was chosen"
    needs = [one.ask_to_merge(number)[1] for number, one in enumerate((crown, other), start=10)]
    for need in needs:
        ask_item(page, need).wait_for(timeout=45_000)
    return crown, needs[0]


@pytest.mark.timeout(PICTURES_SEC)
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

    def last_day() -> None:
        show_range(page, "24 h")
        asks_card(page, "24 h").wait_for()

    def homes() -> None:
        for name in (here, other):
            home_row(page, name).wait_for()

    def coordinator() -> None:
        open_home(page, here)
        coordinator_option(page, here, coordinator=False).click()   # picked, not signed: "Save with passkey" shows
        save_button(page, here).wait_for()
        # the picture holds the whole page: scrolled, the header that stays on top would stand in its middle
        page.evaluate("window.scrollTo(0, 0)")

    def add_agent_vibe() -> None:
        """The tab "Vibe" (#1905). The page's own join links never reach it: `made_up_join`."""
        drawer = show_add_agent(page, here, "Vibe")
        drawer.get_by_text(f"export CB_JOIN_URL='{MADE_UP_JOIN}'").wait_for()
        drawer.get_by_text("scripts/vibe-plugin-install.sh").wait_for()

    # the picture's name: the view, the rest of its address, and what must be there
    pictures: dict[str, tuple[str, str, Callable[[], None]]] = {
        "agents": ("agents", "", agents_view),
        "agent-card": ("agents", f"&agent={crown.name}", lambda: agent_title(page, crown.name).wait_for()),
        "asks": ("asks", "", asks),
        "asks-answered": ("asks", "", answered),
        "progress": ("progress", "", lambda: goal(page, GOAL).wait_for()),
        "stats": ("stats", "", lambda: asks_card(page, "7 d").wait_for()),
        "stats-24h": ("stats", "", last_day),
        "homes": ("homes", "", homes),
        "homes-coordinator": ("homes", "", coordinator),
        "add-agent-vibe": ("agents", "", add_agent_vibe),
    }
    for name, (view, more, ready) in pictures.items():
        if name == "add-agent-vibe":    # the last: from here on the page is told of no real join link
            made_up_join(page)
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
