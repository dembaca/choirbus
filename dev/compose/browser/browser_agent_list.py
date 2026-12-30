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
# the picture's name, the window's width, and whether the graph and the panel "At a glance" are open
WINDOWS = (("1440-graph-open", 1440, True, True), ("1280-graph-open", 1280, True, True), ("1280-graph-closed", 1280, False, True),
           ("1280-graph-open-glance-folded", 1280, True, False), ("1280-graph-closed-glance-folded", 1280, False, False),
           ("1100-graph-closed", 1100, False, True), ("390", 390, False, True))
# rectangles of the text itself, not of its box: a text that runs out of its box is where one sees it
ROWS = """() => [...document.querySelectorAll(".agents .agents__row")].map((row) => {
  const texts = [], walk = document.createTreeWalker(row, NodeFilter.SHOW_TEXT)
  const id = [...row.querySelectorAll(".agents__who .mono.muted.small")].find((e) => e.title && e.title === e.innerText.trim())
    ?? row.querySelector(".agents__who .mono.muted.small")
  const right = row.querySelector(".agents__today")
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (!n.data.trim() || n.parentElement.closest(".sr-only")) continue
    const range = document.createRange(); range.selectNodeContents(n)
    for (const r of range.getClientRects()) if (r.width > 0.5) texts.push({ own: Boolean(id && id.contains(n)), right: Boolean(right && right.contains(n)), node: n, text: n.data.trim(), r })
  }
  const button = row.querySelector(".agents__name button"), column = row.querySelector(".agents__who").getBoundingClientRect()
  const mine = texts.filter((t) => t.own).map((t) => t.r), px = (v) => Math.round(v * 10) / 10
  const clipped = (r, from) => { for (let e = from; e && e !== document.body; e = e.parentElement) {
      const b = e.getBoundingClientRect()
      if (getComputedStyle(e).overflowX !== "visible" && (r.left < b.left - 0.5 || r.right > b.right + 0.5)) return true }
    return false }
  const meet = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5
  const last = texts.filter((t) => t.right), box = right?.getBoundingClientRect()
  const right_bad = last.filter((t) => t.r.left < box.left - 0.5 || t.r.right > box.right + 0.5 || clipped(t.r, t.node.parentElement)
    || texts.some((o) => o.node !== t.node && meet(o.r, t.r))).map((t) => t.text)
  const over = texts.filter((t) => !t.own).filter((t) => mine.some((m) => meet(m, t.r))).map((t) => t.text)
  return { name: button?.innerText ?? null, name_cut: button ? button.scrollWidth > button.clientWidth : null,
    id: id?.innerText.trim() ?? "", whole: Boolean(id) && row.dataset.agent.endsWith(id.innerText.trim()), lines: mine.length, column: [px(column.left), px(column.right)],
    id_from_to: mine.length ? [px(Math.min(...mine.map((m) => m.left))), px(Math.max(...mine.map((m) => m.right)))] : null,
    clipped: mine.some((m) => clipped(m, id)), over,
    right: last.map((t) => t.text), right_bad, right_column: box ? [px(box.left), px(box.right)] : null } })"""


def _good(row: dict) -> bool:
    if not row["id_from_to"] or row["clipped"] or row["over"] or row["name_cut"]:
        return False
    return row["whole"] and row["id_from_to"][0] >= row["column"][0] - 0.5 and row["id_from_to"][1] <= row["column"][1] + 0.5


def _check(page: Page, where: str) -> None:
    rows = page.evaluate(ROWS)
    bad = [row for row in rows if not _good(row)]
    good = bool(rows) and not bad
    wide = page.evaluate("""() => [...new Set([...document.querySelectorAll(".agents .rows")].map((e) => e.clientWidth + " px, " +
      getComputedStyle(e.querySelector(".agents__row")).gridTemplateColumns.split(" ").length + " columns"))]""")
    beside = [name for name in ("Fold the graph", "Fold the panel At a glance") if page.get_by_role("button", name=name, exact=True).count()]
    print(f"{where}: the list is {wide}; open beside it: {beside}")
    print(f"CHECK {'ok' if good else 'NOT OK'}: {where}: the name uncut, the whole id in its column and over no text in {len(rows) - len(bad)} of "
          f"{len(rows)} rows; ids of {sorted({len(row['id']) for row in rows})} characters; names cut: "
          f"{len([row for row in rows if row['name_cut']])}")
    worse = [row for row in rows if row["right_bad"] or not row["right"]]
    print(f"CHECK {'ok' if rows and not worse else 'NOT OK'}: {where}: the right column's texts whole, inside it and over nothing in "
          f"{len(rows) - len(worse)} of {len(rows)} rows")
    for row in (bad or worse or rows)[:3]:
        # a whole id has the form of a Mattermost token, which logcheck.py withholds: its length and start are enough
        short = f"{row['id'][:4]}... ({len(row['id'])})"
        print(f"  {row | {'id': short}}")


def _press(page: Page, name: str) -> None:
    """The button, where the page has it: the other state already stands otherwise."""
    page.wait_for_timeout(500)
    found = page.get_by_role("button", name=name, exact=True)
    if found.count():
        found.click()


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
    for name, width, graph, glance in WINDOWS:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{CONSOLE}/?view=agents")
        view_heading(page, "agents").wait_for()
        for one in agents:
            agent_row(page, one.name).wait_for()
        _press(page, "Unfold the graph" if graph else "Fold the graph")
        if width > 390:
            _press(page, f"{'Unfold' if glance else 'Fold'} the panel At a glance")
        _picture(page, name, screenshot)
