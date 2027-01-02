// The fullscreen graph's layout (#1878).
import { createElement, type ComponentType } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { ReactFlowProvider, type NodeProps } from "@xyflow/react"
import { describe, expect, it } from "vitest"
import type { AgentCard, AgentState, GraphData } from "../../api/types"
import { toFlow } from "./model"
import { nameParts, nodeTypes } from "./nodes"
import { agentColumns, restage, stageFlow } from "./stage"
import css from "../GraphView.css?raw"

const WIDE = { width: 1920, height: 1080 }
const TALL = { width: 800, height: 1400 }

type Who = { name: string; home: string; owner: string; guests?: string[] }

const card = (w: Who, state: AgentState = "working"): AgentCard => ({
  name: w.name, displayName: w.name, statedName: "", nameShared: false, home: w.home, guests: w.guests ?? [],
  state, crown: false, harness: "claude-code", model: "m", task: "", role: "member", for: w.owner,
  autonomous: false, trusts: [], capabilities: [], project: "p", branch: null, pr: null, ctx: null, limits: null,
  version: "0", ownOrTrusted: true, openAsks: 0, asksForOperator: 0, helloAt: 0, lastPostAt: null, background: null, helloPostId: "h",
} as AgentCard)

function graphOf(who: Who[]): GraphData {
  const nodes = new Map<string, GraphData["nodes"][number]>()
  const edges: GraphData["edges"][number][] = []
  for (const w of who) {
    nodes.set(`agent:${w.name}`, { id: `agent:${w.name}`, kind: "agent", label: w.name, state: "working" })
    nodes.set(`person:${w.owner}`, { id: `person:${w.owner}`, kind: "person", label: w.owner })
    for (const c of [w.home, ...(w.guests ?? [])]) nodes.set(`channel:${c}`, { id: `channel:${c}`, kind: "channel", label: c })
    edges.push({ id: `e${edges.length}`, from: `agent:${w.name}`, to: `person:${w.owner}`, kind: "trusts" as const })
    edges.push({ id: `e${edges.length}`, from: `agent:${w.name}`, to: `channel:${w.home}`, kind: "coordinates" as const })
    for (const g of w.guests ?? []) edges.push({ id: `e${edges.length}`, from: `agent:${w.name}`, to: `channel:${g}`, kind: "guest" as const })
  }
  return { nodes: [...nodes.values()], edges }
}

const home = (name: string, owner: string, count: number): Who[] =>
  Array.from({ length: count }, (_, i) => ({ name: `${name}-${String(i).padStart(2, "0")}`, home: name, owner }))

type Options = { screen?: typeof WIDE; state?: AgentState; lit?: Set<string>; selected?: string }

const stage = (who: Who[], { screen = WIDE, state = "working", lit, selected }: Options = {}) => {
  const cards = who.map((w) => card(w, state))
  return stageFlow(toFlow({ graph: graphOf(who), cards, lit, selected }), screen)
}
type Staged = ReturnType<typeof stage>
const node = (s: Staged, id: string) => s.nodes.find((n) => n.id === id)!
const zones = (s: Staged) => s.nodes.filter((n) => n.type === "zone")
const places = (s: Staged) => s.nodes.map((n) => [n.id, n.position.x, n.position.y, n.width, n.height])

/** No two boxes of the same parent lie on one another. */
function apart(s: Staged): void {
  for (const a of s.nodes) for (const b of s.nodes) {
    if (a.id >= b.id || a.parentId !== b.parentId) continue
    const over = a.position.x < b.position.x + b.width! && b.position.x < a.position.x + a.width!
      && a.position.y < b.position.y + b.height! && b.position.y < a.position.y + a.height!
    expect(over, `${a.id} on ${b.id}`).toBe(false)
  }
}

/** The ends a node's type really draws, as "<source|target>:<id>". */
function ends(n: Staged["nodes"][number]): string[] {
  const type = nodeTypes[n.type!] as ComponentType<NodeProps>
  const html = renderToStaticMarkup(createElement(ReactFlowProvider, null,
    createElement(type, { id: n.id, data: n.data } as unknown as NodeProps)))
  return [...html.matchAll(/<div[^>]*data-handleid="(\w)"[^>]*>/g)]
    .map((m) => `${/class="[^"]*\bsource\b/.test(m[0]) ? "source" : "target"}:${m[1]}`)
}

describe("the fullscreen layout (#1878)", () => {
  it("gives every line an end that its two nodes really have", () => {
    // two people, two homes and a guest: every kind of line
    const s = stage([...home("meadow", "ada", 3), ...home("harbor", "ben", 2),
      { name: "guest", home: "harbor", owner: "ada", guests: ["meadow"] }])
    expect(new Set(s.edges.map((e) => e.className!.match(/graph__edge--(\w+)/)![1])))
      .toEqual(new Set(["coordinates", "guest", "trusts"]))
    for (const e of s.edges) {
      // React Flow takes a source handle for either end only where it is told to: each end its own kind
      expect(ends(node(s, e.source)), `${e.id} source`).toContain(`source:${e.sourceHandle}`)
      expect(ends(node(s, e.target)), `${e.id} target`).toContain(`target:${e.targetHandle}`)
    }
  })


  it("draws one home as one area: its hub, two columns, a single last agent centred, its person", () => {
    const s = stage(home("meadow", "ada", 5))
    expect(zones(s).map((z) => z.id)).toEqual(["zone:channel:meadow"])
    const agents = s.nodes.filter((n) => n.type === "agent")
    expect(agents.every((a) => a.parentId === "zone:channel:meadow")).toBe(true)
    expect(new Set(agents.slice(0, 4).map((a) => a.position.x)).size).toBe(2)
    const zone = zones(s)[0]
    expect(agents[4].position.x + agents[4].width! / 2).toBe(zone.width! / 2)
    // the parent comes before its children, as React Flow wants it
    expect(s.nodes.findIndex((n) => n.id === zone.id)).toBeLessThan(s.nodes.findIndex((n) => n.parentId === zone.id))
    expect(node(s, "person:ada").position.y).toBeGreaterThan(zone.height!)
    expect(s.edges.filter((e) => e.source === "channel:meadow").map((e) => e.targetHandle)).toEqual(["r", "l", "r", "l", "t"])
    expect(s.edges.filter((e) => e.source === "person:ada").map((e) => e.target)).toEqual(["zone:channel:meadow"])
    apart(s)
  })

  it("puts 12 homes in a grid, one owner's together with the person between them", () => {
    const who = Array.from({ length: 12 }, (_, i) => home(`h${String(i).padStart(2, "0")}`, `p${Math.floor(i / 2)}`, 3)).flat()
    const s = stage(who)
    expect(zones(s)).toHaveLength(12)
    expect(new Set(zones(s).map((z) => z.position.x)).size).toBe(3)
    expect(new Set(zones(s).map((z) => z.position.y)).size).toBe(4)
    const [a, b] = [node(s, "zone:channel:h00"), node(s, "zone:channel:h01")]
    expect(a.position.x).toBe(b.position.x)
    const person = node(s, "person:p0")
    expect(person.position.y).toBeGreaterThan(a.position.y + a.height!)
    expect(person.position.y + person.height!).toBeLessThan(b.position.y)
    apart(s)
  })

  it("puts a home a guest comes from beside the home it visits", () => {
    const who = [...home("a", "ada", 2), ...home("b", "ben", 2), ...home("c", "cy", 2)]
    who[0].guests = ["c"]
    const s = stage(who, { screen: { width: 3000, height: 500 } })
    const x = ["a", "c", "b"].map((h) => node(s, `zone:channel:${h}`).position.x)
    expect(x).toEqual([...x].sort((m, n) => m - n))
    expect(s.edges.find((e) => e.className!.includes("guest"))).toMatchObject(
      { source: "agent:a-00", target: "channel:c", sourceHandle: "r", targetHandle: "l" })
  })

  it("gives 60 agents of one home more columns and draws only the lit lines", () => {
    const who = home("big", "ada", 60)
    expect(agentColumns(60, WIDE)).toBeGreaterThan(4)
    const dark = stage(who)
    expect(new Set(dark.nodes.filter((n) => n.type === "agent").map((n) => n.position.x)).size).toBeGreaterThan(4)
    expect(dark.edges.filter((e) => e.source === "channel:big")).toEqual([])
    const lit = stage(who, { lit: new Set(["big-07"]) })
    expect(lit.edges.filter((e) => e.source === "channel:big")).toMatchObject([{ target: "agent:big-07", type: "lit" }])
    apart(dark)
  })

  it("lays out anew for another screen size", () => {
    const who = Array.from({ length: 6 }, (_, i) => home(`h${i}`, `p${i}`, 4)).flat()
    const columns = (s: Staged) => new Set(zones(s).map((z) => z.position.x)).size
    expect(columns(stage(who, { screen: WIDE }))).toBeGreaterThan(columns(stage(who, { screen: TALL })))
  })

  it("moves nothing when only a status or a light changes", () => {
    const who = [...home("a", "ada", 5), ...home("b", "ben", 3)]
    const before = stage(who)
    expect(places(stage(who, { state: "offline" }))).toEqual(places(before))
    expect(places(stage(who, { state: "idle", lit: new Set(["a-00"]) }))).toEqual(places(before))
  })
})

describe("guest lines and areas (#1878)", () => {
  const who = [...home("a", "ada", 2), ...home("b", "ben", 2)]
  who[0]!.guests = ["lobby", "b"]
  who[2]!.guests = ["lobby"]
  const guests = (s: Staged) => s.edges.filter((e) => e.className!.includes("graph__edge--guest"))
    .map((e) => `${e.source} ${e.target}`).sort()

  it("draws a line to a channel without agents of its own only for the selected agent", () => {
    expect(guests(stage(who))).toEqual(["agent:a-00 channel:b"])
    const picked = stage(who, { selected: "b-00" })
    expect(guests(picked)).toEqual(["agent:a-00 channel:b", "agent:b-00 channel:lobby"])
    expect(places(picked)).toEqual(places(stage(who)))
  })

  it("gives such a channel no area, but keeps its node", () => {
    const s = stage(who)
    expect(zones(s).map((z) => z.id).sort()).toEqual(["zone:channel:a", "zone:channel:b"])
    expect(node(s, "channel:lobby").parentId).toBeUndefined()
    apart(s)
  })
})

describe("homes stacked above each other (#1878)", () => {
  it("runs a guest line on the same outer side at both ends", () => {
    const who = [...home("a", "ada", 2), ...home("b", "ben", 2)]
    who[0]!.guests = ["b"]
    who[1]!.guests = ["b"]
    const s = stage(who, { screen: { width: 400, height: 2000 } })
    expect(node(s, "zone:channel:a").position.x).toBe(node(s, "zone:channel:b").position.x)
    const handles = s.edges.filter((e) => e.className!.includes("graph__edge--guest"))
      .map((e) => [e.source, e.sourceHandle, e.targetHandle])
    // the left column's agent goes out to the left, the right column's to the right
    expect(handles).toEqual([["agent:a-00", "l", "l"], ["agent:a-01", "r", "r"]])
  })
})

describe("a long name (#1878)", () => {
  const long = "a-home-with-a-very-long-name-that-does-not-fit"
  const drawn = (type: "agent" | "channel" | "person") => renderToStaticMarkup(createElement(ReactFlowProvider, null,
    createElement(nodeTypes[type] as ComponentType<NodeProps>,
      { id: type, data: { kind: type, label: long, light: "lit" } } as unknown as NodeProps)))
  const rule = (selector: string) => css.match(new RegExp(`^\\${selector} \\{([^}]*)\\}`, "m"))![1]

  it("is cut off in a span of its own, so the lamp stays in the node", () => {
    for (const type of ["channel", "person"] as const) {
      expect(drawn(type)).toContain(`<span class="gnode__text">${long}</span>`)
    }
    expect(rule(".gnode__text")).toMatch(/min-width: 0;[^}]*overflow: hidden;[^}]*text-overflow: ellipsis;/)
    expect(rule(".gnode__label")).not.toContain("overflow")
    expect(rule(".gnode__label")).toContain("min-width: 0;")
  })

  it("of an agent is cut off before its end, which tells the agents apart", () => {
    expect(drawn("agent")).toContain(
      '<span class="gnode__name"><span class="gnode__text">a-home-with-a-very-long-name-that-does-not</span>'
      + '<span class="gnode__end">-fit</span></span>')
    expect(nameParts("ada-meadow-vibe-2-k3xq")).toEqual(["ada-meadow-vibe-2", "-k3xq"])
    expect(nameParts("ada-documentation")).toEqual(["ada-documen", "tation"])
    expect(nameParts("documentation")).toEqual(["documen", "tation"])
    expect(nameParts("ada-")).toEqual(["", "ada-"])
    expect(nameParts("ada")).toEqual(["", "ada"])
    expect(nameParts("")).toEqual(["", ""])
    expect(rule(".gnode__name")).toContain("min-width: 0;")
    expect(rule(".gnode__end")).toContain("flex: none;")
  })

  it("of 30 characters has room in fullscreen", () => {
    const s = stage(home("meadow", "ada", 9))
    // 11px semibold takes about 5.7 px a character; the lamp, the crown, their gaps, padding and border 49 px
    expect(node(s, "agent:meadow-00").width!).toBeGreaterThanOrEqual(49 + 30 * 5.7)
    apart(s)
  })
})

describe("a new window size (#1878)", () => {
  it("leaves no node with the size measured before: the fit goes by the new one", () => {
    const next = stage(home("meadow", "ada", 9), { screen: TALL }).nodes
    // every node as it was measured in another window, bigger than it is now
    const shown = next.map((n) => ({ ...n, measured: { width: n.width! + 50, height: n.height! + 140 }, selected: true }))
    const after = restage(shown, next)
    for (const [i, n] of after.entries()) {
      expect(n.measured).toEqual({ width: next[i]!.width, height: next[i]!.height })
      expect(n.selected).toBe(true)  // what React Flow knows of the node stays
    }
  })
})

describe("an area that changes its size (#1878)", () => {
  // React Flow reads the DOM's handles only when `measured` differs from it, which restage
  // rules out: the area states its own, where its owners' lines end
  it("states the ends of the lines at its own edges, at every size", () => {
    const ends = (count: number) => {
      const zone = stage(home("meadow", "ada", count), { screen: WIDE }).nodes.find((n) => n.type === "zone")!
      const [top, bottom] = ["t", "b"].map((id) => zone.handles!.find((h) => h.id === id)!)
      // as React Flow places them: the middle of the box's top or bottom side
      expect({ x: top!.x + top!.width! / 2, y: top!.y }).toEqual({ x: zone.width! / 2, y: 0 })
      expect({ x: bottom!.x + bottom!.width! / 2, y: bottom!.y + bottom!.height! }).toEqual({ x: zone.width! / 2, y: zone.height })
      return zone.height!
    }
    expect(ends(9)).not.toBe(ends(2))  // the case: the area grew
  })
})

