"""TEMPORARY (#1878, #1810): the graph's fullscreen mode of a branch, for review. Its checks are printed, not asserted:
the run is there for its pictures."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from playwright.sync_api import BrowserContext, Error, Page
from scrub import scrub
from smoke_common import CONSOLE
from steps import SCREENSHOTS, agent_row, sign_in, view_heading

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "bob"
STAGE = ".graph__canvas--full"
SIZES = ((1280, 800), (1920, 1080))
REFUSE = """Element.prototype.requestFullscreen = () => { window.refused = (window.refused || 0) + 1
    return Promise.reject(new TypeError("refused by the test")) }"""
# the boxes of the drawing in the window, and whether every node lies within the canvas
LAYOUT = """() => {
  const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round) }
  const canvas = document.querySelector(".graph__canvas--full")
  if (!canvas) return null
  const c = box(canvas)
  const nodes = [...canvas.querySelectorAll(".gnode, .gzone")].map(box)
  const drawer = document.querySelector(".drawer--detail")
  return { canvas: c, window: [innerWidth, innerHeight], drawer: drawer ? box(drawer) : null,
    nodes: nodes.length, inside: nodes.every((n) => n[0] >= c[0] - 1 && n[1] >= c[1] - 1 && n[2] <= c[2] + 1 && n[3] <= c[3] + 1),
    span: [Math.min(...nodes.map((n) => n[0])), Math.min(...nodes.map((n) => n[1])),
           Math.max(...nodes.map((n) => n[2])), Math.max(...nodes.map((n) => n[3]))],
    native: !!document.fullscreenElement, filled: document.documentElement.classList.contains("graph-full") }
}"""
# the lines, by kind: how many, how many of them have a length and a visible stroke
LINES = """() => Object.fromEntries(["trusts", "coordinates", "guest"].map((kind) => {
  const all = [...document.querySelectorAll(`.graph__canvas--full .graph__edge--${kind}`)]
  const seen = all.filter((g) => { const p = g.querySelector("path.react-flow__edge-path"); if (!p) return false
    const s = getComputedStyle(p); return p.getTotalLength() > 5 && s.stroke !== "none" && +s.opacity > 0 && parseFloat(s.strokeWidth) > 0 })
  return [kind, { drawn: all.length, visible: seen.length }] }))"""


def _say(what: str, good: bool, more: object = "") -> None:
    print(f"CHECK {'ok' if good else 'NOT OK'}: {what} {more}".rstrip())


def _listen(page: Page, who: str) -> None:
    def said(message: Any) -> None:
        if message.type in ("error", "warning"):
            print(f"browser console of {who}: {message.type}: {scrub(message.text)[:300]}")

    page.on("console", said)
    page.on("pageerror", lambda error: print(f"page error of {who}: {scrub(str(error))[:300]}"))


def _picture(page: Page, name: str) -> None:
    """The window as it stands, not the whole page: a taller window would be laid out anew."""
    assert page.url.startswith(f"{CONSOLE}/") and not page.locator("input[type=password]").count()
    SCREENSHOTS.mkdir(exist_ok=True)
    page.screenshot(path=SCREENSHOTS / f"{name}.png")


def _both_themes(page: Page, name: str) -> None:
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        page.wait_for_timeout(500)
        _picture(page, f"{name}-{theme}")
    page.emulate_media(color_scheme="light")


def _fits(page: Page, when: str) -> dict[str, Any]:
    page.wait_for_timeout(1200)
    got = page.evaluate(LAYOUT) or {}
    _say(f"every node inside the canvas, {when}", got.get("inside") is True, got)
    if got:
        (left, top, right, bottom), span = got["canvas"], got["span"]
        off = [(span[0] - left) - (right - span[2]), (span[1] - top) - (bottom - span[3])]
        _say(f"the drawing stands in the middle, {when}", max(map(abs, off)) <= 6, f"free space left-right, top-bottom: {off}")
    return got


def _enter(page: Page) -> None:
    if page.get_by_role("complementary", name="Detail").count():    # it stays open after leaving, over the strip
        page.keyboard.press("Escape")
        page.get_by_role("complementary", name="Detail").wait_for(state="detached")
    page.get_by_role("button", name="Fullscreen", exact=True).click()
    page.locator(STAGE).wait_for()


def _open_graph(page: Page, agents: list[BusAgent]) -> None:
    page.goto(f"{CONSOLE}/?view=agents")
    view_heading(page, "agents").wait_for()
    for one in agents:
        agent_row(page, one.name).wait_for()
    unfold = page.get_by_role("button", name="Unfold the graph", exact=True)
    if unfold.count():
        unfold.click()
    page.locator(".graph-strip .gnode--agent").first.wait_for()
    page.wait_for_timeout(1500)


def _lit(page: Page, agent: BusAgent, number: int, name: str) -> None:
    """A new ask lights the agent's line for three seconds: asked in a thread, so that the picture is in time."""
    asks = threading.Thread(target=agent.ask_to_merge, args=(number,))
    asks.start()
    try:
        page.locator(".graph__dot").first.wait_for(state="attached", timeout=60_000)
        _picture(page, name)
        lit = page.evaluate("document.querySelectorAll('.graph__edge--lit').length")
        _say("a line is lit after an agent asked", lit > 0, f"{lit} lit")
    except Error as error:
        _say("a line is lit after an agent asked", False, scrub(str(error)).splitlines()[0])
    asks.join(120)


def _detail(page: Page, name: str) -> None:
    """A click on an agent opens the detail beside the graph."""
    before = page.evaluate(LAYOUT)
    page.locator(f"{STAGE} .gnode--agent").first.click()
    drawer = page.get_by_role("complementary", name="Detail")
    drawer.get_by_role("heading", level=1).wait_for()
    got = _fits(page, "with the detail open")
    _say("the graph made room: the canvas ends where the detail begins",
         bool(got.get("drawer")) and got["canvas"][2] <= got["drawer"][0] + 1 and got["canvas"][2] < before["canvas"][2],
         f"canvas {before['canvas']} -> {got.get('canvas')}, detail {got.get('drawer')}")
    _both_themes(page, name)


def _show_notice(page: Page) -> Any:
    """A notice of the page over the graph. Made up: the test answers every read of the agents' numbers with a 500."""
    page.route("**/v1/agent-stats*", lambda route: route.fulfill(status=500, body="made up by the test"))
    notice = page.locator(".stage__notices").get_by_role("alert")
    try:
        notice.first.wait_for(timeout=45_000)       # read every 30 s
        _say("a notice shows over the graph", True, repr(scrub(notice.first.inner_text())[:200]))
    except Error:
        _say("a notice shows over the graph", False)
    return notice


def _open_detail(page: Page) -> None:
    page.locator(f"{STAGE} .gnode--agent").first.click()
    page.get_by_role("complementary", name="Detail").get_by_role("heading", level=1).wait_for()
    page.wait_for_timeout(1200)


def _notices(page: Page) -> None:
    """In the filled window, which can be resized: what a notice covers, and whether it can be put away."""
    notice = _show_notice(page)
    if notice.count() == 0:
        return
    _apart(page, "alone at 1280")
    _readable(page)
    _both_themes(page, "graph-filled-notice-1280x800")
    for width, height in ((1280, 800), (1000, 800), (700, 800)):
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_timeout(1000)
        if not page.locator(STAGE).count():
            _enter(page)
        _open_detail(page)
        _apart(page, f"with the detail open at {width}")
        _both_themes(page, f"graph-filled-notice-detail-{width}x{height}")
        _pressed(page, f"the detail's close button at {width}", ".detail__close",
                 lambda: page.get_by_role("complementary", name="Detail").count() == 0)
        if page.get_by_role("complementary", name="Detail").count() == 0:
            _open_detail(page)
        _pressed(page, f"Leave fullscreen at {width}", ".graph-strip__full", lambda: page.locator(STAGE).count() == 0)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.wait_for_timeout(500)
    if not page.locator(STAGE).count():
        _enter(page)
    if page.get_by_role("complementary", name="Detail").count() == 0:
        _open_detail(page)
    page.unroute("**/v1/agent-stats*")
    notice.get_by_role("button", name="dismiss").click(timeout=5_000)
    page.wait_for_timeout(400)
    _say("the notice is dismissed, the detail and the mode stay", notice.count() == 0
         and page.get_by_role("complementary", name="Detail").count() == 1 and page.locator(STAGE).count() == 1)
    _click_empty(page)


def _pressed(page: Page, what: str, button: str, done: Callable[[], bool]) -> None:
    """A real click at the middle of the button: Playwright refuses it where another element lies over that point."""
    try:
        page.locator(button).click(timeout=4_000)
        page.wait_for_timeout(500)
        _say(f"a click on {what} works", done())
    except Error as error:
        over = [line.strip() for line in str(error).splitlines() if "intercepts" in line]
        _say(f"a click on {what} works", False, scrub(over[0])[:200] if over else "no click within 4 s")


def _login_warning(page: Page) -> None:
    """The warning about a login key over the fullscreen graph leads to the Asks page. Made up by the test in the shape
    of `GET /v1/notices` (TheftNotice): no key of bob's was copied."""
    at = int(time.time() * 1000) - 60 * 60_000
    page.route("**/v1/notices", lambda route: route.fulfill(json=[{
        "id": "madeupbythetest1", "agent": None, "kind": "session", "verdict": "copied", "at": at,
        "exp": at + 30 * 24 * 60 * 60_000, "state": "unconfirmed"}]))
    warning = page.locator(".stage__notices").get_by_role("alert", name="Login warning")
    warning.wait_for(timeout=45_000)
    _say("the login warning shows in the browser's fullscreen", page.evaluate("!!document.fullscreenElement"))
    _apart(page, "the login warning")
    _both_themes(page, "graph-full-login-warning-1280x800")
    warning.get_by_role("button", name="Show on Asks").click()
    view_heading(page, "asks").wait_for()
    page.wait_for_timeout(1000)
    got = page.evaluate("""() => ({ native: !!document.fullscreenElement,
        filled: document.documentElement.classList.contains("graph-full"),
        hidden: getComputedStyle(document.querySelector(".app")).visibility })""")
    _say("its button ends the fullscreen and shows the Asks page",
         got == {"native": False, "filled": False, "hidden": "visible"}, got)
    _picture(page, "asks-after-login-warning-1280x800-light")
    page.unroute("**/v1/notices")


def _readable(page: Page) -> None:
    """The notice's colours as the browser computed them, in each theme: nothing may shine through."""
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        page.wait_for_timeout(300)
        got = page.evaluate("""() => { const e = document.querySelector(".stage__notices .notice")
            const s = getComputedStyle(e); return { background: s.backgroundColor, image: s.backgroundImage.slice(0, 160),
              text: getComputedStyle(e.querySelector("span")).color, opacity: s.opacity } }""")
        print(f"notice, {theme}: {got}")
    page.emulate_media(color_scheme="light")


def _apart(page: Page, when: str) -> None:
    """Whether the notice lies over the button that leaves, over the signs or over the detail's close button."""
    got = page.evaluate("""() => { const box = (q) => { const e = document.querySelector(q); if (!e) return null
        const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round) }
      return { notice: box(".stage__notices .notice"), leave: box(".graph-strip__full"), signs: box(".graph-strip__signs"),
        close: box(".detail__close") } }""")
    n = got["notice"]
    over = [k for k in ("leave", "signs", "close") if got[k] and n[0] < got[k][2] and got[k][0] < n[2]
            and n[1] < got[k][3] and got[k][1] < n[3]]
    _say(f"the notice covers no button or sign, {when}", not over, f"covers {over}, {got}")


def _click_empty(page: Page) -> None:
    box = page.locator(f"{STAGE} .react-flow__pane").bounding_box()
    assert box
    page.mouse.click(box["x"] + 6, box["y"] + box["height"] - 6)
    page.wait_for_timeout(600)
    _say("a click on empty space closes the detail", page.get_by_role("complementary", name="Detail").count() == 0)


def _strip(page: Page) -> dict[str, Any]:
    return page.evaluate("""() => { const r = document.querySelector(".graph-strip").getBoundingClientRect()
      return { strip: [r.left, r.top, r.width, r.height].map(Math.round), scroll: scrollY,
        head: !!document.querySelector(".graph-strip h2"), full: document.documentElement.className,
        native: !!document.fullscreenElement, view: document.querySelector(".graph-strip .react-flow__viewport")?.style.transform } }""")


def test_the_graph_in_fullscreen(new_context: Callable[..., BrowserContext], home: Callable[[str], str],
                                 agent: Callable[[str, str], BusAgent]) -> None:
    first, second, carols = home(PERSON), home(PERSON), home("carol")
    agents = [agent(PERSON, first), agent(PERSON, first), agent(PERSON, second), agent(PERSON, second)]
    agent("carol", carols)
    _native(new_context, agents)
    _filled(new_context, agents)


def _native(new_context: Callable[..., BrowserContext], agents: list[BusAgent]) -> None:
    """The browser's own fullscreen. A window in it cannot be resized: each size is set before it is entered."""
    page = new_context(width=1280, height=800).new_page()
    _listen(page, "the browser in its own fullscreen")
    sign_in(page, PERSON)
    _open_graph(page, agents)
    _both_themes(page, "graph-strip-before-1280x800")
    before = _strip(page)
    for width, height in SIZES:
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_timeout(500)
        _enter(page)
        got = _fits(page, f"at {width}x{height}")
        _say("the browser's own fullscreen is on, and the graph fills it",
             got.get("native") is True and got["canvas"][2:] == got["window"])
        lines = page.evaluate(LINES)
        _say("the lines from the person to both homes are drawn", lines["trusts"]["visible"] == 2, lines)
        _both_themes(page, f"graph-full-{width}x{height}")
        if width == 1920:
            _lit(page, agents[0], 20, "graph-full-lit-1920x1080-light")
            page.emulate_media(color_scheme="dark")
            _lit(page, agents[2], 21, "graph-full-lit-1920x1080-dark")
            page.emulate_media(color_scheme="light")
        _detail(page, f"graph-full-detail-{width}x{height}")
        _click_empty(page)
        _fits(page, "after the detail closed")
        page.get_by_role("button", name="Leave fullscreen", exact=True).click()
        page.locator(STAGE).wait_for(state="detached")
        page.wait_for_timeout(1000)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.wait_for_timeout(1500)
    after = _strip(page)
    _say("the strip and the page are as before", after == before, f"{before} -> {after}")
    _both_themes(page, "graph-strip-after-1280x800")
    _enter(page)
    _login_warning(page)


def _filled(new_context: Callable[..., BrowserContext], agents: list[BusAgent]) -> None:
    """The browser refuses its fullscreen: the graph fills the window, and Esc closes one thing at a time."""
    context = new_context(width=1280, height=800)
    context.add_init_script(REFUSE)
    page = context.new_page()
    _listen(page, "the browser that refuses")
    sign_in(page, PERSON)
    _open_graph(page, agents)
    _enter(page)
    got = _fits(page, "in the filled window")
    _say("refused, and the window is filled", page.evaluate("window.refused") == 1 and got.get("filled") is True
         and got.get("native") is False)
    _both_themes(page, "graph-filled-1280x800")
    for width, height in ((1920, 1080), (1000, 700), (900, 1000), (700, 800), (1280, 800)):
        page.set_viewport_size({"width": width, "height": height})
        _fits(page, f"after the open window became {width}x{height}")
        _picture(page, f"graph-filled-resized-{width}x{height}-light")
        page.wait_for_timeout(5000)
        _fits(page, f"six seconds later at {width}x{height}")
    _open_detail(page)
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    _say("the first Esc closes the detail and stays", page.locator(STAGE).count() == 1
         and page.get_by_role("complementary", name="Detail").count() == 0)
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    _say("the next Esc leaves", page.locator(STAGE).count() == 0
         and page.evaluate("document.documentElement.classList.contains('graph-full')") is False)
    _enter(page)
    _notices(page)
    page.get_by_role("button", name="Leave fullscreen", exact=True).click()

    page.get_by_text("Everyone", exact=True).first.click()
    page.wait_for_timeout(3000)
    _enter(page)
    _fits(page, "with everyone's agents")
    print(f"the lines, with everyone's agents: {page.evaluate(LINES)}")
    _both_themes(page, "graph-filled-everyone-1280x800")
    page.context.close()
