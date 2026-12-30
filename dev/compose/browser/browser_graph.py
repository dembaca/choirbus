"""TEMPORARY (#1878, #1810): the graph's fullscreen mode of a branch, for review. Its checks are printed, not asserted:
the run is there for its numbers and pictures. One browser, whose own fullscreen is refused, so that the graph fills
a window that can be resized. A home with more than eight agents is left out: the login service holds eight logins of
a person at once."""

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
NEAR = 2.0      # px between a line's end and the box it belongs to
SIZES = ((1920, 1080), (1000, 700), (900, 1000), (700, 800), (1280, 800))
REFUSE = """Element.prototype.requestFullscreen = () => { window.refused = (window.refused || 0) + 1
    return Promise.reject(new TypeError("refused by the test")) }"""
# Everything the checks need, in the window's coordinates: [left, top, right, bottom], a line's two ends as [x, y].
READ = """() => {
  const canvas = document.querySelector(".graph__canvas--full")
  const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map((v) => Math.round(v * 10) / 10) }
  const all = (q) => [...canvas.querySelectorAll(q)]
  const end = (path, at) => { const p = path.getPointAtLength(at), m = path.getScreenCTM()
    return [m.a * p.x + m.c * p.y + m.e, m.b * p.x + m.d * p.y + m.f].map((v) => Math.round(v * 10) / 10) }
  return {
    canvas: box(canvas),
    nodes: all(".gnode").map((e) => { const text = e.querySelector(".gnode__text"), led = e.querySelector(".led")
      return { box: box(e), agent: e.classList.contains("gnode--agent"), channel: e.classList.contains("gnode--channel"),
        picked: e.classList.contains("gnode--selected"), name: e.innerText.split("\\n")[0], title: e.title, led: led ? box(led) : null,
        cut: text ? text.scrollWidth > text.clientWidth : null, dots: text ? getComputedStyle(text).textOverflow : null } }),
    zones: all(".react-flow__node-zone").map((e) => ({ id: e.dataset.id, box: box(e.querySelector(".gzone")),
      size: [e.offsetWidth, e.offsetHeight] })),
    lines: all(".graph__edge").map((g) => { const path = g.querySelector("path.react-flow__edge-path")
      return { kind: ["trusts", "coordinates", "guest"].find((k) => g.classList.contains(`graph__edge--${k}`)),
        id: g.dataset.id, from: end(path, 0), to: end(path, path.getTotalLength()),
        points: [...Array(61).keys()].map((i) => end(path, path.getTotalLength() * i / 60)) } }),
  }
}"""


def _say(what: str, good: bool, more: object = "") -> None:
    print(f"CHECK {'ok' if good else 'NOT OK'}: {what} {more}".rstrip())


def _listen(page: Page, heard: list[str]) -> None:
    def said(message: Any) -> None:
        if message.type in ("error", "warning"):
            heard.append(f"{message.type}: {scrub(message.text)[:300]}")

    page.on("console", said)
    page.on("pageerror", lambda error: heard.append(f"page error: {scrub(str(error))[:300]}"))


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


def _read(page: Page) -> dict[str, Any]:
    page.wait_for_timeout(1500)
    got: dict[str, Any] = page.evaluate(READ)
    return got


def _fits(got: dict[str, Any], when: str) -> None:
    boxes = [n["box"] for n in got["nodes"]] + [z["box"] for z in got["zones"]]
    left, top, right, bottom = got["canvas"]
    free = {"left": min(b[0] for b in boxes) - left, "right": right - max(b[2] for b in boxes),
            "above": min(b[1] for b in boxes) - top, "below": bottom - max(b[3] for b in boxes)}
    free = {side: round(px, 1) for side, px in free.items()}
    _say(f"nothing is cut off, {when}", min(free.values()) >= -1, free)
    _say(f"the graph stands in the middle, {when}",
         abs(free["left"] - free["right"]) <= 6 and abs(free["above"] - free["below"]) <= 6,
         f"free px inside the canvas {got['canvas']}: {free}")


def _off_edge(point: list[float], box: list[float]) -> float:
    """How far a point is from the nearest edge of a box."""
    x, y = point
    left, top, right, bottom = box
    out = max(left - x, 0, x - right), max(top - y, 0, y - bottom)
    if any(out):
        return round((out[0] ** 2 + out[1] ** 2) ** 0.5, 1)
    return round(min(x - left, right - x, y - top, bottom - y), 1)


def _owner_lines(got: dict[str, Any], when: str) -> None:
    """bob's line to each home ends on the edge of the home's area, at its middle."""
    trusts = [e for e in got["lines"] if e["kind"] == "trusts"]
    _say(f"bob has a line to each of the two areas, {when}", len(trusts) == 2 == len(got["zones"]),
         f"{len(trusts)} lines, {len(got['zones'])} areas")
    for zone in got["zones"]:
        ends = [e["to"] for e in trusts if e["id"].endswith("->" + zone["id"].removeprefix("zone:"))]
        off = [_off_edge(p, zone["box"]) for p in ends]
        middle = [round(abs(p[0] - (zone["box"][0] + zone["box"][2]) / 2), 1) for p in ends]
        _say(f"bob's line ends on the area's edge, {when}", len(off) == 1 and off[0] <= NEAR and middle[0] <= NEAR,
             f"{zone['id'][-20:]}: end {ends}, area {zone['box']}, off the edge {off} px, off its middle {middle} px")


def _inside(point: list[float], box: list[float]) -> bool:
    return box[0] + 1 < point[0] < box[2] - 1 and box[1] + 1 < point[1] < box[3] - 1


def _to_home(got: dict[str, Any], line: dict[str, Any]) -> bool:
    return any(n["channel"] and "browser-" in n["title"] and _off_edge(line["to"], n["box"]) <= 6 for n in got["nodes"])


def _between_homes(got: dict[str, Any], when: str) -> None:
    """The guest line of an agent in one of bob's homes to the other: its sides, its reach, and what it crosses."""
    lines = [e for e in got["lines"] if e["kind"] == "guest" and _to_home(got, e)]
    _say(f"one guest line between bob's homes, {when}", len(lines) == 1, f"{len(lines)} lines")
    for line in lines:
        ends = []
        for point in (line["from"], line["to"]):
            box = min((n["box"] for n in got["nodes"]), key=lambda b: _off_edge(point, b))
            ends.append("left" if abs(point[0] - box[0]) < abs(point[0] - box[2]) else "right")
        crossed = sorted({n["name"] for n in got["nodes"] for p in line["points"] if _inside(p, n["box"])})
        xs, ys = [p[0] for p in line["points"]], [p[1] for p in line["points"]]
        turns = sum((b - a) * (c - b) < 0 for a, b, c in zip(ys, ys[1:], ys[2:], strict=False))
        _say(f"the guest line leaves and arrives on the same side, {when}", ends[0] == ends[1], ends)
        _say(f"the guest line has no loop (it goes down only), {when}", turns == 0, f"{turns} turns up or down")
        _say(f"the guest line crosses no card, {when}", not crossed,
             f"crosses {crossed}, from {line['from']} to {line['to']}, x {min(xs)}..{max(xs)}, canvas {got['canvas']}")


def _lobby(got: dict[str, Any], when: str) -> None:
    """No agent of bob's is at home in ~agents: no area for it, and a line to it only for the selected agent."""
    between = [e for e in got["lines"] if e["kind"] == "guest" and _to_home(got, e)]     # to a home with agents: always
    guests = [e for e in got["lines"] if e["kind"] == "guest" and e not in between]
    picked = [n for n in got["nodes"] if n["picked"]]
    lobby = [n for n in got["nodes"] if n["channel"] and "agents" in n["title"] and "browser-" not in n["title"]]
    in_area = [z["id"] for z in got["zones"] for n in lobby if _off_edge(n["box"][:2], z["box"]) == 0
               or (z["box"][0] < n["box"][0] < z["box"][2] and z["box"][1] < n["box"][1] < z["box"][3])]
    _say(f"~agents stands there without an area, {when}", len(lobby) == 1 and not in_area and len(got["zones"]) == 2,
         f"{len(lobby)} node, areas {[z['id'][-20:] for z in got['zones']]}")
    if not picked:
        _say(f"no agent selected, no line to ~agents, {when}", not guests, f"{len(guests)} lines")
        return
    near = [(_off_edge(e["from"], picked[0]["box"]), _off_edge(e["to"], lobby[0]["box"])) for e in guests if lobby]
    _say(f"exactly the selected agent's line to ~agents, {when}",
         len(picked) == 1 and len(near) == 1 and max(near[0]) <= 6,
         f"selected {[n['name'] for n in picked]}, {len(guests)} lines, ends off the agent and ~agents {near} px")


def _names_and_lamps(got: dict[str, Any], when: str) -> None:
    lamps = [(n["name"], n["led"], n["box"]) for n in got["nodes"] if n["led"]]
    out = [name for name, led, box in lamps
           if led[0] < box[0] or led[1] < box[1] or led[2] > box[2] or led[3] > box[3] or led[2] - led[0] < 2]
    homes = [n for n in got["nodes"] if n["channel"] and "browser-" in n["title"]]
    _say(f"every lamp lies inside its node, {when}", bool(lamps) and not out, f"{len(lamps)} lamps, outside: {out}")
    _say(f"both homes have their lamp, {when}", len(homes) == 2 and all(n["led"] for n in homes),
         [(n["led"], n["box"]) for n in homes])
    _say(f"the long home names are cut off with an ellipsis, {when}",
         len(homes) == 2 and all(n["cut"] and n["dots"] == "ellipsis" for n in homes),
         [(n["cut"], n["dots"]) for n in homes])


def _all(page: Page, when: str) -> dict[str, Any]:
    got = _read(page)
    _fits(got, when)
    _lobby(got, when)
    _owner_lines(got, when)
    return got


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
    _enter(page)


def _enter(page: Page) -> None:
    page.get_by_role("button", name="Fullscreen", exact=True).click()
    page.locator(STAGE).wait_for()


def _select(page: Page, number: int) -> None:
    page.locator(f"{STAGE} .gnode--agent").nth(number).click()
    page.get_by_role("complementary", name="Detail").get_by_role("heading", level=1).wait_for()


def _close_detail(page: Page) -> None:
    page.keyboard.press("Escape")
    page.get_by_role("complementary", name="Detail").wait_for(state="detached")


def _lit(page: Page, agent: BusAgent, number: int, name: str) -> None:
    """A new ask lights the agent and its line for three seconds: asked in a thread, so that the picture is in time."""
    asks = threading.Thread(target=agent.ask_to_merge, args=(number,))
    asks.start()
    try:
        page.locator(".graph__dot").first.wait_for(state="attached", timeout=60_000)
        _picture(page, name)
        _say("a line is lit after an agent asked", True)
    except Error as error:
        _say("a line is lit after an agent asked", False, scrub(str(error)).splitlines()[0])
    asks.join(120)
    page.wait_for_timeout(4000)


def _resized(page: Page, when: str) -> None:
    for width, height in SIZES:
        page.set_viewport_size({"width": width, "height": height})
        got = _all(page, f"{when}, {width}x{height}")
        if "third" in when:
            _between_homes(got, f"{width}x{height}")
        if (width, height) in ((900, 1000), (700, 800)):
            _both_themes(page, f"graph-{width}x{height}-{when.replace(' ', '-')}")


def _joined(page: Page, start: Callable[[], BusAgent], before: dict[str, Any], home: str) -> None:
    """A third agent joins one of bob's homes while the graph is open; it is a guest in his other home."""
    began = time.monotonic()
    start()
    try:    # no wait_for_function: the page's Content-Security-Policy refuses what that evaluates in the page
        page.locator(f"{STAGE} .gnode--agent").nth(4).wait_for(timeout=60_000)
    except Error:
        _say("the third agent shows in the open graph", False)
        return
    print(f"the third agent shows {time.monotonic() - began:.0f} s after its start")
    after = _all(page, "after a third agent joined, 1280x800")
    _between_homes(after, "after a third agent joined, 1280x800")
    sizes = [{z["id"]: z["size"] for z in got["zones"]} for got in (before, after)]
    grown = [z for z in sizes[1] if z.endswith(home) and z in sizes[0] and sizes[1][z][1] > sizes[0][z][1]]
    _say("the area of the joined home grew", len(grown) == 1, f"own size {sizes[0]} -> {sizes[1]}")
    _names_and_lamps(after, "after a third agent joined")
    _both_themes(page, "graph-after-third-agent-1280x800")


def test_the_graph_in_fullscreen(new_context: Callable[..., BrowserContext], home: Callable[[str], str],
                                 agent: Callable[[str, str], BusAgent]) -> None:
    first, second = home(PERSON), home(PERSON)
    agents = [agent(PERSON, first), agent(PERSON, first), agent(PERSON, second), agent(PERSON, second)]
    context = new_context(width=1280, height=800)
    context.add_init_script(REFUSE)
    page = context.new_page()
    heard: list[str] = []
    _listen(page, heard)
    sign_in(page, PERSON)
    _open_graph(page, agents)
    try:
        before = _all(page, "at first, 1280x800")
        _names_and_lamps(before, "at first")
        _both_themes(page, "graph-overview-1280x800")
        for number in (0, 3):
            _select(page, number)
            got = _read(page)
            _fits(got, f"with agent {number + 1} selected")
            _lobby(got, f"with agent {number + 1} selected")
            _both_themes(page, f"graph-selected-agent-{number + 1}-1280x800")
        _close_detail(page)
        _lobby(_read(page), "after the detail closed")
        _lit(page, agents[0], 30, "graph-lit-1280x800-light")
        page.emulate_media(color_scheme="dark")
        _lit(page, agents[2], 31, "graph-lit-1280x800-dark")
        page.emulate_media(color_scheme="light")
        _resized(page, "with four agents")
        _joined(page, lambda: agent(PERSON, f"{first},{second}"), before, first)
        _resized(page, "with a third agent")
        page.get_by_role("button", name="Leave fullscreen", exact=True).click()
        page.get_by_text("Everyone", exact=True).first.click()
        page.wait_for_timeout(3000)
        _enter(page)
        got = _read(page)
        print(f"everyone's agents: {len(got['zones'])} areas, {[e['kind'] for e in got['lines']]}")
        _both_themes(page, "graph-everyone-1280x800")
    finally:
        _say("no error or warning in the browser's console", not heard, heard)
