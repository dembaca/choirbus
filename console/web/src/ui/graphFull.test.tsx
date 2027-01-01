// The graph's fullscreen mode (#1878): the toggle, Esc, a refused Fullscreen API, the button and the signs.
import { renderToStaticMarkup } from "react-dom/server"
import { beforeEach, describe, expect, it, vi } from "vitest"
import * as React from "react"
import { mockApi } from "../api/mock"
import { draw, fresh } from "../hooksInTest"
import { escapeLeaves, useGraphFull } from "./graphFull"
import { GraphStrip } from "./GraphStrip"
import { Dot } from "./graph/FullGraph"
import { BusNotice } from "./BusReading"
import { sourceText } from "../sourceText"

const on = vi.hoisted(() => ({ hooks: false }))
vi.mock("react", async (original) => {
  const real = await original<typeof React>()
  const { hooks: fake } = await import("../hooksInTest")
  return Object.fromEntries(Object.entries(real).map(([name, value]) => {
    const own = (fake as Record<string, unknown>)[name]
    return [name, own ? (...args: unknown[]) => ((on.hooks ? own : value) as (...a: unknown[]) => unknown)(...args) : value]
  }))
})
vi.mock("./GraphView", () => ({ default: () => null }))

type Heard = (event: { key?: string }) => void
function page(request: undefined | (() => Promise<void>)) {
  const heard = new Map<string, Heard>()
  const classes = new Set<string>()
  // the toggle the mode is entered with, as the focus knows it: its class, and a blur that lets it go
  const toggle = { classList: { contains: (c: string) => c === "graph-strip__full" }, blur: vi.fn(() => { doc.activeElement = null }) }
  const doc = {
    fullscreenElement: null as object | null,
    activeElement: null as null | typeof toggle | { classList: { contains: () => boolean }; blur: () => void },
    documentElement: {
      classList: { add: (c: string) => { classes.add(c) }, remove: (c: string) => { classes.delete(c) } },
      requestFullscreen: request,
    },
    addEventListener: (name: string, f: Heard) => { heard.set(name, f) },
    removeEventListener: (name: string) => { heard.delete(name) },
    exitFullscreen: vi.fn(() => Promise.resolve()),
  }
  vi.stubGlobal("document", doc)
  vi.stubGlobal("window", doc)
  return { doc, classes, toggle, fire: (name: string, key?: string) => { heard.get(name)?.({ key }) } }
}

describe("the fullscreen mode (#1878)", () => {
  let view = "agents"
  let detail = false
  const use = () => useGraphFull(view, "open", detail)
  const now = () => { draw(use); return draw(use) }
  beforeEach(() => { on.hooks = true; fresh(); view = "agents"; detail = false; vi.unstubAllGlobals() })

  it("goes into the browser's fullscreen and leaves with the same button", () => {
    const request = vi.fn(() => Promise.resolve())
    const p = page(request)
    now().toggle()
    expect(now().on).toBe(true)
    expect(request).toHaveBeenCalledTimes(1)
    expect(p.classes.has("graph-full")).toBe(true)
    p.doc.fullscreenElement = p.doc.documentElement
    now().toggle()
    expect(now().on).toBe(false)
    expect(p.classes.has("graph-full")).toBe(false)
    expect(p.doc.exitFullscreen).toHaveBeenCalled()
  })

  it("ends when the browser leaves its fullscreen (Esc there), with a detail open too", () => {
    const p = page(() => Promise.resolve())
    now().toggle()
    p.doc.fullscreenElement = p.doc.documentElement
    detail = true
    now()
    p.fire("keydown", "Escape")
    expect(now().on).toBe(true)
    p.doc.fullscreenElement = null
    p.fire("fullscreenchange")
    expect(now().on).toBe(false)
  })

  it.each([["refused", () => Promise.reject(new TypeError("denied"))], ["missing", undefined]])(
    "fills the window where the API is %s; Esc closes the detail first, then the mode", async (_, request) => {
      const p = page(request)
      now().toggle()
      await Promise.resolve()
      expect(now().on).toBe(true)
      expect(p.classes.has("graph-full")).toBe(true)
      detail = true
      now()
      p.fire("keydown", "Escape")   // App closes the detail
      expect(now().on).toBe(true)
      detail = false
      now()
      p.fire("keydown", "Escape")
      expect(now().on).toBe(false)
      expect(p.classes.has("graph-full")).toBe(false)
    })

  it("takes the focus off the fullscreen toggle when a mouse click entered it, and leaves another focus alone", () => {
    const p = page(() => Promise.resolve())
    now().toggle(true)               // the click on the strip's toggle left the focus on it
    expect(now().on).toBe(true)
    p.doc.activeElement = p.toggle
    p.fire("keydown", "Escape")
    expect(now().on).toBe(false)
    expect(document.activeElement).not.toBe(p.toggle)   // where a page puts it: nowhere, on its body
    expect(p.toggle.blur).toHaveBeenCalledTimes(1)
    // a focus somewhere else is not the mode's to take
    now().toggle(true)
    expect(now().on).toBe(true)
    p.doc.activeElement = { classList: { contains: () => false }, blur: vi.fn() }
    p.fire("keydown", "Escape")
    expect(now().on).toBe(false)
    expect(p.toggle.blur).toHaveBeenCalledTimes(1)
  })

  it("leaves the focus on the fullscreen toggle when Enter entered it, its frame too", () => {
    const p = page(() => Promise.resolve())
    now().toggle()                   // Enter or Space: detail 0, and the button keeps the focus
    expect(now().on).toBe(true)
    p.doc.activeElement = p.toggle
    p.fire("keydown", "Escape")
    expect(now().on).toBe(false)
    expect(p.toggle.blur).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(p.toggle)   // back where the keyboard came in
  })

  it("is left when the Agents page goes, and does not come back with it", () => {
    page(undefined)
    now().toggle()
    view = "asks"
    expect(now().on).toBe(false)
    view = "agents"
    expect(now().on).toBe(false)
  })

  it("only Esc leaves", () => {
    expect(escapeLeaves("Enter", false, false)).toBe(false)
  })
})

describe("the strip in fullscreen (#1878)", () => {
  beforeEach(() => { on.hooks = false; vi.unstubAllGlobals() })
  const props = {
    api: mockApi(), scope: "mine" as const, query: "", listed: "", cards: [], fleetSeen: true, selected: null,
    theme: "light" as const, onOpenAgent: () => {}, onFail: () => {}, open: true, onToggle: () => {},
    onHeight: () => {}, height: 500,
  }
  const full = (mode: boolean) => ({ on: mode, onToggle: () => {}, onEmpty: () => {}, openAsks: 2, asksLoaded: true })

  it("has one button without a text beside it, named by tooltip and aria-label", () => {
    const html = renderToStaticMarkup(<GraphStrip {...props} fullscreen={full(false)} />)
    expect(html).toMatch(/<button[^>]*aria-label="Fullscreen" title="Fullscreen"><svg/)
    expect(html).toContain("<h2>Graph</h2>")
  })

  it("shows the open asks and the way out, no head, hint or handle", () => {
    const html = renderToStaticMarkup(<GraphStrip {...props} fullscreen={full(true)} />)
    expect(html).toContain('aria-label="Leave fullscreen"')
    expect(html).toContain('Asks <b class="is-open">2</b>')
    for (const gone of ["<h2>", "Fold the graph", "graph-strip__hint", 'role="separator"', "height:500px", "Runs on"]) {
      expect(html).not.toContain(gone)
    }
  })

  it("lets the dot of a lit line stand still when animations are off", () => {
    const dot = (still: boolean) => renderToStaticMarkup(<svg><Dot path="M0 0L9 9" x={4} y={4} still={still} /></svg>)
    expect(dot(false)).toContain("animateMotion")
    expect(dot(true)).not.toContain("animateMotion")
    expect(dot(true)).toContain('cx="4"')
  })
})

describe("fullscreen and the page's notices (#1878)", () => {
  it("shows them over the graph and its drawer: an ended session does not look live", () => {
    expect(renderToStaticMarkup(<BusNotice reading="ended" on />)).toMatch(/class="notice".*Sign in again/)
    // every notice of the page stands in the one box fullscreen shows
    const box = sourceText("App.tsx").split('<div className="stage__notices">')[1]!.split("</div>")[0]!
    for (const notice of ["<SignedOutNotice", "<BusNotice", "<PageNotice", "<NoticeBanner"]) expect(box).toContain(notice)
    const css = sourceText("ui/GraphStrip.css")
    const rule = css.match(/html\.graph-full \.stage__notices\s*\{([^}]*)\}/)![1]!
    expect(rule).toContain("visibility: visible;")
    expect(rule).toContain("position: fixed;")
    expect(Number(rule.match(/z-index: (\d+)/)![1])).toBeGreaterThan(30)  // over the drawer
    expect(css).toContain(".stage__notices { display: contents; }")  // in the page they keep their places
    // opaque: the dark theme's tint alone would let the graph show through
    expect(css).toMatch(/\.stage__notices > \.notice \{ background: [^}]*var\(--surface\); \}/)
  })
})
