"""TEMPORARY (#1623, #1810): which machine an agent runs on, as a member and as the owner see it, and the graph's frames.
Its checks are printed, not asserted. The machines' names are made up here (CB_AGENT_MACHINE)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from agents import BusAgent
from playwright.sync_api import BrowserContext, Error, Page
from smoke_common import CONSOLE
from steps import add_member, agent_title, agent_row, sign_in, view_heading

OWNER, MEMBER = "bob", "carol"
FRAMES = """() => [...document.querySelectorAll(".graph-strip .gframe")].map((f) => { const r = f.getBoundingClientRect()
  const inside = [...document.querySelectorAll(".graph-strip .gnode--agent")].filter((n) => { const b = n.getBoundingClientRect()
    return b.left >= r.left && b.right <= r.right && b.top >= r.top && b.bottom <= r.bottom }).map((n) => n.innerText.split("\\n")[0])
  return { label: f.innerText.trim(), mark: [...f.classList].filter((c) => c.startsWith("gframe--")), agents: inside,
    border: getComputedStyle(f).borderTopColor } })"""


def _own_frames(page: Page) -> list[dict]:
    """The frames of this test's own two machines: the stack is shared, and bob's agents of earlier tests stand in one more."""
    frames = page.evaluate(FRAMES)
    print(f"frames of other tests' machines: {len([f for f in frames if f['label'] not in ('laptop', 'studio')])}")
    return [f for f in frames if f["label"] in ("laptop", "studio")]


def _say(what: str, good: bool, more: object = "") -> None:
    print(f"CHECK {'ok' if good else 'NOT OK'}: {what} {more}".rstrip())


@pytest.fixture
def on_machine(stack: None) -> Iterator[Callable[[str, str, str], BusAgent]]:
    """`on_machine("bob", home, "studio")`: an agent that states this machine. A test may stop one itself."""
    made: list[BusAgent] = []

    def start(person: str, home: str, machine: str) -> BusAgent:
        one = BusAgent(f"runs-on-{len(made) + 1}", person, home)
        one._agent.env_extra["CB_AGENT_MACHINE"] = machine  # noqa: SLF001 - temporary
        made.append(one)
        return one.start()

    yield start
    for one in made:
        if one._thread.is_alive():  # noqa: SLF001 - temporary
            one.stop()


def _both_themes(page: Page, name: str, screenshot: Callable[[Page, str], Path]) -> None:
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        page.wait_for_timeout(400)
        screenshot(page, f"{name}-{theme}")
    page.emulate_media(color_scheme="light")


def _runs_on(page: Page, one: BusAgent) -> list[str]:
    """What the agent's detail says after "Runs on"; [] when it has no such line."""
    page.goto(f"{CONSOLE}/?view=agents&agent={one.name}")
    agent_title(page).wait_for()
    page.wait_for_timeout(2500)
    detail = page.get_by_role("complementary", name="Detail")
    _say(f"the detail shows {one.person}'s agent", agent_title(page).inner_text().startswith(one.person),
         repr(agent_title(page).inner_text()))
    if detail.get_by_text("Runs on", exact=True).count() == 0:
        return []
    return [line for line in detail.inner_text().split("\n") if line in ("studio", "laptop", "carols-machine", "n/a")]


def _member(page: Page, own: BusAgent, other: BusAgent, screenshot: Callable[[Page, str], Path]) -> None:
    sign_in(page, MEMBER)
    said = _runs_on(page, other)
    _say("a member sees no Runs on line on another person's agent", said == [], said)
    _both_themes(page, "runs-on-member-other-agent", screenshot)
    said = _runs_on(page, own)
    _say("a member sees the machine of their own agent", "carols-machine" in said, said)
    _both_themes(page, "runs-on-member-own-agent", screenshot)


def _owner(page: Page, studio: BusAgent, laptops: list[BusAgent], screenshot: Callable[[Page, str], Path]) -> None:
    sign_in(page, OWNER)
    said = _runs_on(page, studio)
    _say("the owner sees the machine of their own agent", "studio" in said, said)
    _both_themes(page, "runs-on-owner-own-agent", screenshot)
    page.goto(f"{CONSOLE}/?view=agents")
    view_heading(page, "agents").wait_for()
    for one in (studio, *laptops):
        agent_row(page, one.name).wait_for()
    unfold = page.get_by_role("button", name="Unfold the graph", exact=True)
    if unfold.count():
        unfold.click()
    page.locator(".graph-strip .gnode--agent").first.wait_for()
    page.wait_for_timeout(1500)
    switch = page.get_by_role("checkbox", name="Runs on")
    _say("the switch is there and off at start", switch.count() == 1 and not switch.is_checked())
    _say("no frame while it is off", page.evaluate(FRAMES) == [])
    _both_themes(page, "runs-on-graph-off", screenshot)
    switch.check()
    page.wait_for_timeout(1500)
    frames = _own_frames(page)
    _say("one frame for each machine, unmarked", sorted(f["label"] for f in frames) == ["laptop", "studio"]
         and not any(f["mark"] for f in frames), frames)
    _say("each frame holds its own agents alone", sorted(len(f["agents"]) for f in frames) == [1, 2], frames)
    _both_themes(page, "runs-on-graph-on", screenshot)
    for one in laptops:
        one.stop()
    try:
        page.locator(".graph-strip .gframe--grey, .graph-strip .gframe--red").filter(has_text="laptop").first.wait_for(timeout=120_000)
    except Error:
        pass
    page.wait_for_timeout(1500)
    frames = _own_frames(page)
    _say("the frame whose agents all signed off is marked grey, the other is not",
         {f["label"]: f["mark"] for f in frames} == {"laptop": ["gframe--grey"], "studio": []}, frames)
    _both_themes(page, "runs-on-graph-laptop-gone", screenshot)
    switch.uncheck()
    page.wait_for_timeout(1000)
    _say("switched off again, no frame", page.evaluate(FRAMES) == [])


def test_which_machine_an_agent_runs_on(new_context: Callable[..., BrowserContext], home: Callable[[str], str],
                                        on_machine: Callable[[str, str, str], BusAgent],
                                        screenshot: Callable[[Page, str], Path]) -> None:
    here = home(OWNER)
    add_member(OWNER, here, MEMBER)
    studio = on_machine(OWNER, here, "studio")
    laptops = [on_machine(OWNER, here, "laptop"), on_machine(OWNER, here, "laptop")]
    carols = on_machine(MEMBER, here, "carols-machine")
    _member(new_context().new_page(), carols, studio, screenshot)
    _owner(new_context().new_page(), studio, laptops, screenshot)
