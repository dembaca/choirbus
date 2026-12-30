"""TEMPORARY (#1810, #1887): an agent's task, branch and pull request, stated by its own `announce`, in the wide and the
narrow agent list and in its detail. The checks are printed, not asserted. The repository is made up: the agent's
folder names it as its git remote, which is where the server takes the chip's link from; nobody opens the link."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from agents import BusAgent
from playwright.sync_api import Page
from smoke_common import CONSOLE
from steps import agent_row, agent_title, sign_in, view_heading

PERSON = "bob"
REMOTE = "https://github.com/acme/atlas.git"
SHORT = {"task": "Fix the login page", "branch": "fix/48-login", "pr": 48}
LONG = {"task": "Move the nightly import to the new queue, keep the old one readable for a week and compare both results",
        "branch": "feat/1887-nightly-import-over-the-new-queue-with-a-comparison", "pr": 1887}
# the picture's name, the window's width, and whether the graph and the panel "At a glance" are open
LISTS = (("wide", 1280, False, False), ("wide-glance-open", 1280, False, True), ("narrow", 1280, True, True), ("390", 390, False, True))
# the parts asked about, as seen: each text's rectangle cut to the boxes that hide its overflow
PARTS = """([holder, column, parts]) => [...document.querySelectorAll(holder)].map((whole) => {
  const box = whole.querySelector(column)?.getBoundingClientRect(), px = (v) => Math.round(v * 10) / 10
  const texts = [], walk = document.createTreeWalker(whole, NodeFilter.SHOW_TEXT)
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (!n.data.trim() || n.parentElement.closest(".sr-only")) continue
    const range = document.createRange(); range.selectNodeContents(n)
    for (const r of range.getClientRects()) {
      const s = { left: r.left, right: r.right, top: r.top, bottom: r.bottom }
      let short = false
      for (let e = n.parentElement; e && whole.contains(e); e = e.parentElement) {
        if (getComputedStyle(e).overflowX === "visible") continue
        const b = e.getBoundingClientRect()
        if (s.right > b.right + 0.5) { s.right = b.right; short = true }
        s.left = Math.max(s.left, b.left)
      }
      if (s.right - s.left > 0.5) texts.push({ n, s, short, text: n.data.trim() })
    }
  }
  const meet = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5
  return { columns: getComputedStyle(whole).gridTemplateColumns.split(" ").length, column: box ? [px(box.left), px(box.right)] : null,
    parts: Object.fromEntries(Object.entries(parts).map(([name, wanted]) => {
      const mine = texts.filter((t) => t.text.includes(wanted))
      return [name, mine.map((t) => ({ from_to: [px(t.s.left), px(t.s.right)], shortened: t.short,
        inside: Boolean(box) && t.s.left >= box.left - 0.5 && t.s.right <= box.right + 0.5,
        over: texts.filter((o) => o.n !== t.n && meet(o.s, t.s)).map((o) => o.text) }))] })) } })"""


def _check(page: Page, where: str, holder: str, column: str, stated: dict) -> None:
    parts = {"task": stated["task"], "branch": stated["branch"], "pr": f"#{stated['pr']}"}
    found = page.evaluate(PARTS, [holder, column, parts])
    good = bool(found) and all(seen and all(one["inside"] and not one["over"] for one in seen)
                               for whole in found for seen in whole["parts"].values())
    print(f"CHECK {'ok' if good else 'NOT OK'}: {where}: task, branch and PR of #{stated['pr']} in their column and over no text")
    for whole in found[:1] if good else found:
        print(f"  {whole}")


def _press(page: Page, name: str) -> None:
    page.wait_for_timeout(500)
    found = page.get_by_role("button", name=name, exact=True)
    if found.count():
        found.click()


def _both_themes(page: Page, name: str, screenshot: Callable[[Page, str], Path]) -> None:
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        page.wait_for_timeout(300)
        screenshot(page, f"task-{name}-{theme}")
    page.emulate_media(color_scheme="light")


@pytest.fixture
def in_repository(stack: None) -> Iterator[Callable[[str], BusAgent]]:
    """An agent of PERSON's whose working folder is a clone of the made-up repository, as far as its remote goes."""
    made: list[BusAgent] = []

    def start(home: str) -> BusAgent:
        one = BusAgent(f"task-{len(made) + 1}", PERSON, home)
        smoke = one._agent  # noqa: SLF001 - temporary
        connect = smoke.connect

        async def in_clone() -> None:
            """The folder is made anew at the start, and the server reads its remote once: so just before it starts."""
            for args in (["init", "-q"], ["remote", "add", "origin", REMOTE]):
                subprocess.run(["git", "-C", str(smoke.work), *args], check=True, capture_output=True)  # noqa: ASYNC221
            await connect()

        smoke.connect = in_clone
        made.append(one)
        return one.start()

    yield start
    for one in made:
        one.stop()


def test_an_agents_task_branch_and_pull_request(page: Page, home: Callable[[str], str], in_repository: Callable[[str], BusAgent],
                                                screenshot: Callable[[Page, str], Path]) -> None:
    here = home(PERSON)
    agents = [(in_repository(here), stated) for stated in (SHORT, LONG)]
    for one, stated in agents:
        one.call("announce", project="atlas", model="Claude Code · Opus 5.5", capabilities="python, review", **stated)
    sign_in(page, PERSON)
    for name, width, graph, glance in LISTS:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{CONSOLE}/?view=agents")
        view_heading(page, "agents").wait_for()
        for one, stated in agents:
            agent_row(page, one.name).get_by_text(f"#{stated['pr']}").first.wait_for(timeout=60_000)
        _press(page, "Unfold the graph" if graph else "Fold the graph")
        if width > 390:
            _press(page, f"{'Unfold' if glance else 'Fold'} the panel At a glance")
        page.wait_for_timeout(1500)
        for one, stated in agents:
            links = agent_row(page, one.name).locator("a.chip--pr").evaluate_all("(all) => all.map((a) => a.getAttribute('href'))")
            print(f"{name}: the chip's link: {links}")
            _check(page, name, f".agents .agents__row[data-agent='{one.name}']", ".agents__work", stated)
        _both_themes(page, f"list-{name}", screenshot)
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 900})
        for (one, stated), name in zip(agents, ("short", "long"), strict=True):
            page.goto(f"{CONSOLE}/?view=agents&agent={one.name}")
            agent_title(page).wait_for()
            page.wait_for_timeout(1500)
            _check(page, f"detail {width}", ".detail__task", ".detail__task-meta", stated)
            _both_themes(page, f"detail-{name}-{width}", screenshot)
