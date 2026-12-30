"""TEMPORARY (#1878, #1810): the Agents page's rows with the graph open and closed, and at 390 px. Its checks are printed,
not asserted: each row's whole id is visible in its own column and overlaps no other text of the row."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.sync_api import Page
from smoke_common import CONSOLE
from steps import agent_row, sign_in, view_heading

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "bob"
# rectangles of the text itself, not of its box: a text that runs out of its box is where one sees it
ROWS = """() => [...document.querySelectorAll(".agents .agents__row")].map((row) => {
  const texts = [], walk = document.createTreeWalker(row, NodeFilter.SHOW_TEXT)
  const id = [...row.querySelectorAll(".agents__who .mono.muted.small")].find((e) => e.title && e.title === e.innerText.trim())
    ?? row.querySelector(".agents__who .mono.muted.small")
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (!n.data.trim() || n.parentElement.closest(".sr-only")) continue
    const range = document.createRange(); range.selectNodeContents(n)
    for (const r of range.getClientRects()) if (r.width > 0.5) texts.push({ own: Boolean(id && id.contains(n)), text: n.data.trim(), r })
  }
  const button = row.querySelector(".agents__name button"), column = row.querySelector(".agents__who").getBoundingClientRect()
  const mine = texts.filter((t) => t.own).map((t) => t.r), px = (v) => Math.round(v * 10) / 10
  const clipped = (r) => { for (let e = id; e && e !== document.body; e = e.parentElement) {
      const b = e.getBoundingClientRect()
      if (getComputedStyle(e).overflowX !== "visible" && (r.left < b.left - 0.5 || r.right > b.right + 0.5)) return true }
    return false }
  const over = texts.filter((t) => !t.own).filter((t) => mine.some((m) => Math.min(m.right, t.r.right) - Math.max(m.left, t.r.left) > 0.5
    && Math.min(m.bottom, t.r.bottom) - Math.max(m.top, t.r.top) > 0.5)).map((t) => t.text)
  return { name: button?.innerText ?? null, name_cut: button ? button.scrollWidth > button.clientWidth : null,
    id: id?.innerText.trim() ?? "", whole: Boolean(id) && row.dataset.agent.endsWith(id.innerText.trim()), lines: mine.length, column: [px(column.left), px(column.right)],
    id_from_to: mine.length ? [px(Math.min(...mine.map((m) => m.left))), px(Math.max(...mine.map((m) => m.right)))] : null,
    clipped: mine.some(clipped), over } })"""


def _good(row: dict) -> bool:
    if not row["id_from_to"] or row["clipped"] or row["over"]:
        return False
    return row["whole"] and row["id_from_to"][0] >= row["column"][0] - 0.5 and row["id_from_to"][1] <= row["column"][1] + 0.5


def _check(page: Page, where: str) -> None:
    rows = page.evaluate(ROWS)
    bad = [row for row in rows if not _good(row)]
    good = bool(rows) and not bad
    print(f"CHECK {'ok' if good else 'NOT OK'}: {where}: the whole id in its column and over no text in {len(rows) - len(bad)} of "
          f"{len(rows)} rows; ids of {sorted({len(row['id']) for row in rows})} characters; names cut: "
          f"{len([row for row in rows if row['name_cut']])}")
    for row in (bad or rows)[:3]:
        print(f"  {row}")


def _picture(page: Page, name: str, screenshot: Callable[[Page, str], Path]) -> None:
    page.wait_for_timeout(1500)
    _check(page, name)
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        page.wait_for_timeout(300)
        screenshot(page, f"list-{name}-{theme}")
    page.emulate_media(color_scheme="light")


def test_an_agents_row_shows_its_whole_id(page: Page, home: Callable[[str], str], agent: Callable[[str, str], BusAgent],
                                          screenshot: Callable[[Page, str], Path]) -> None:
    here = home(PERSON)
    agents = [agent(PERSON, here) for _ in range(2)]
    agents[0].ask_to_merge(20)      # a row with "waits on you" and a last post
    sign_in(page, PERSON)
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{CONSOLE}/?view=agents")
        view_heading(page, "agents").wait_for()
        for one in agents:
            agent_row(page, one.name).wait_for()
        if width == 390:
            _picture(page, "390", screenshot)
            continue
        for name, button in (("1280-graph-open", "Unfold the graph"), ("1280-graph-closed", "Fold the graph")):
            found = page.get_by_role("button", name=button, exact=True)
            if found.count():
                found.click()
            _picture(page, name, screenshot)
