// The graph strip at the right edge of the Agents page (#353): folded at start,
// unfolded by a click, the graph's module loaded only then, the choice
// remembered per person.
import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import type { AgentCard } from "../api/types"
import { DEFAULT_PREFS, loadPrefs, savePrefs } from "../prefs"
import { sourceText } from "../sourceText"
import { GraphStrip, GRAPH_STEP, clampGraphHeight, graphHeightPatch, graphPatch, listedMark } from "./GraphStrip"
import { GRAPH_HEIGHT } from "../prefs"

// The graph's module stands in here: the counter says whether it was imported.
const graphModule = vi.hoisted(() => ({ imports: 0 }))
vi.mock("./GraphView", () => {
  graphModule.imports += 1
  return { default: () => <div className="graph-drawn">drawn</div> }
})

const props = {
  api: mockApi(), scope: "mine" as const, query: "", listed: "", cards: [], fleetSeen: true,
  selected: null, theme: "light" as const, onOpenAgent: () => {}, onFail: () => {},
}

describe("the graph's re-read key (#353, Fable's review)", () => {
  it("changes when the operator's anchor arrives and Mine fills", async () => {
    const api = mockApi()
    const before = await api.groups("home", "mine")
    // the server's answer before the login's own record: nothing is mine yet
    const empty = { ...before, groups: [], glance: { ...before.glance, mine: { ...before.glance.mine, total: 0 } } }
    expect(listedMark(null)).toBe("")
    expect(listedMark(empty)).not.toBe(listedMark(before))
    expect(listedMark(before)).toBe(listedMark({ ...before, groups: [...before.groups].reverse() }))
  })
})

/** The button with this aria-label in an element tree the strip returned. */
function button(node: ReactNode, label: string): ReactElement<{ onClick: () => void }> | null {
  if (!isValidElement(node)) return null
  const p = node.props as { "aria-label"?: string; children?: ReactNode }
  if (node.type === "button" && p["aria-label"] === label) return node as ReactElement<{ onClick: () => void }>
  for (const child of ([] as ReactNode[]).concat(p.children ?? [])) {
    const hit = button(child, label)
    if (hit) return hit
  }
  return null
}

describe("the graph strip (#353)", () => {
  it("is a narrow unlabeled strip with one icon button at start, and loads no graph", async () => {
    const html = renderToStaticMarkup(<GraphStrip open={false} onToggle={() => {}} {...props} />)
    expect(html).toContain('aria-label="Graph, folded"')
    expect(html).toMatch(/<button[^>]*aria-expanded="false"[^>]*aria-label="Unfold the graph"/)
    expect(html).toContain("<svg")
    expect(html).not.toContain("<h2>")       // no label on the strip
    expect(html).not.toContain("graph-drawn")
    await vi.dynamicImportSettled()
    expect(graphModule.imports).toBe(0)       // the drawing libraries are not loaded
  })

  it("unfolds and folds with a click on its button", () => {
    const toggle = vi.fn()
    button(GraphStrip({ open: false, onToggle: toggle, ...props }), "Unfold the graph")?.props.onClick()
    expect(toggle).toHaveBeenLastCalledWith(true)
    button(GraphStrip({ open: true, onToggle: toggle, ...props }), "Fold the graph")?.props.onClick()
    expect(toggle).toHaveBeenLastCalledWith(false)
  })

  it("imports the graph's module only when it unfolds, then draws it", async () => {
    const first = renderToStaticMarkup(<GraphStrip open onToggle={() => {}} {...props} />)
    expect(first).toContain('aria-label="Graph"')
    expect(first).toMatch(/<button[^>]*aria-expanded="true"[^>]*aria-label="Fold the graph"/)
    expect(first).toContain("loading the graph")  // while the chunk loads
    await vi.dynamicImportSettled()
    expect(graphModule.imports).toBe(1)
    const after = renderToStaticMarkup(<GraphStrip open onToggle={() => {}} {...props} />)
    expect(after).toContain("graph-drawn")
    expect(graphModule.imports).toBe(1)           // loaded once
  })
})

describe("the strip's open state, remembered per person (#353)", () => {
  const store = new Map<string, string>()
  beforeEach(() => {
    store.clear()
    vi.stubGlobal("window", { localStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v) },
    } })
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it("comes back unfolded after a reload for the person who unfolded it, folded for anyone else", () => {
    expect(loadPrefs("dion").graph).toBe("folded")
    savePrefs("dion", { ...DEFAULT_PREFS, ...graphPatch(true) })
    const back = loadPrefs("dion")
    expect(back.graph).toBe("open")
    expect(renderToStaticMarkup(<GraphStrip open={back.graph === "open"} onToggle={() => {}} {...props} />))
      .toContain('aria-label="Fold the graph"')
    expect(loadPrefs("carol").graph).toBe("folded")
    savePrefs("dion", { ...back, ...graphPatch(false) })
    expect(loadPrefs("dion").graph).toBe("folded")
  })
})


describe("the graph's height (the operator's drag, remembered per person)", () => {
  it("is held within the bounds the prefs keep, and patched as null to fill the window again", () => {
    expect(clampGraphHeight(10)).toBe(GRAPH_HEIGHT.min)
    expect(clampGraphHeight(99999)).toBe(GRAPH_HEIGHT.max)
    expect(clampGraphHeight(500.4)).toBe(500)
    expect(graphHeightPatch(500)).toEqual({ graphHeight: 500 })
    expect(graphHeightPatch(null)).toEqual({ graphHeight: null })
    expect(graphHeightPatch(5)).toEqual({ graphHeight: null })   // out of the bounds: never stored
    expect(GRAPH_STEP.shift).toBeGreaterThan(GRAPH_STEP.key)
    expect(GRAPH_STEP.page).toBe(96)
  })

  it("is sticky under the top bar and ends 14 px above the window's bottom once it sticks (CSS, no script)", () => {
    const css = sourceText("ui/GraphStrip.css")
    const bar = "var(--topbar-now, var(--topbar-h))"
    expect(css).toContain("position: sticky;")
    expect(css).toContain(`top: calc(${bar} + 14px);`)
    expect(css).toContain(`height: calc(100dvh - ${bar} - 28px);`)
    // top + height = the window's height less 14 px: (bar + 14) + (100dvh - bar - 28)
    expect(14 + (-28)).toBe(-14)
    expect(css).not.toContain("--graph-fit")   // nothing is measured on scroll any more
  })

  it("fills the window until a height is set, then sits at that height with a handle", () => {
    const filled = renderToStaticMarkup(<GraphStrip open={true} onToggle={() => {}} {...props} />)
    expect(filled).not.toContain("graph-strip--sized")
    expect(filled).not.toContain('role="separator"')     // no handler given: no handle
    const withHandle = renderToStaticMarkup(
      <GraphStrip open={true} onToggle={() => {}} onHeight={() => {}} {...props} />)
    expect(withHandle).toContain('role="separator"')
    expect(withHandle).toContain('aria-label="Graph height"')
    expect(withHandle).not.toContain("graph-strip--sized")
    const sized = renderToStaticMarkup(
      <GraphStrip open={true} onToggle={() => {}} height={512} onHeight={() => {}} {...props} />)
    expect(sized).toContain("graph-strip--sized")
    expect(sized).toMatch(/<div class="graph-strip__body" style="height:512px"/)
    expect(sized).toContain('aria-valuenow="512"')
    expect(withHandle).toContain("graph-strip__body")
    expect(withHandle).toMatch(/<i hidden="" aria-hidden="true"><\/i>/)   // the mark HeightNow finds the strip by

  })
})

describe("the machines' frames (#1623)", () => {
  it("has no switch of its own: the list's grouping decides", () => {
    const cards = [{ name: "agent-a", machine: "box" } as AgentCard]
    for (const runsOn of [false, true]) {
      const html = renderToStaticMarkup(<GraphStrip open onToggle={() => {}} {...props} cards={cards} runsOn={runsOn} />)
      expect(html).not.toContain("checkbox")
      expect(html).not.toContain("Runs on")
    }
  })
})
