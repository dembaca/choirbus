// The graph strip's model (#353, restored from the graph view of #145): the
// graph endpoint's scope and the list's search in, React Flow nodes and edges
// out, and live updates that keep the picture still where nothing moved.
import { describe, expect, it } from "vitest"
import type { AgentCard, GraphData } from "../../api/types"
import { mockApi, mockGraph } from "../../api/mock"
import { frameUp, layout, NODE_SIZE, reconcile, toFlow, type FlowData, type FlowKind } from "./model"

const card = (name: string, over: Partial<AgentCard> = {}): AgentCard => ({
  name, displayName: name.slice(-6), statedName: "", nameShared: false, home: "dev", guests: [], state: "working",
  crown: false, harness: "claude-code", model: "Opus 5.5", task: "a task", role: "member",
  for: "dion", autonomous: false, trusts: ["dion"], capabilities: [],
  project: "dion/shop-api", branch: null, pr: null, ctx: null,
  limits: null, version: "0.105.0", openAsks: 0, asksForOperator: 0,
  helloAt: 0, lastPostAt: null, background: null, helloPostId: `hello-${name}`,
  ...over,
})

const A = "agent-mac-aaaaaa"
const B = "agent-mac-bbbbbb"
const C = "agent-mac-cccccc"

/** The server's answer for "Mine": A and B are dion's, C (carol's) is not in it.
 * Ids carry their kind; a person's is opaque. */
const ME = "person:5f2b9c0d41e7a3b86c10"
const mine: GraphData = {
  nodes: [
    { id: ME, kind: "person", label: "dion", you: true },
    { id: "channel:dev", kind: "channel", label: "dev" },
    { id: "channel:ops", kind: "channel", label: "ops" },
    { id: `agent:${A}`, kind: "agent", label: A, state: "working" },
    { id: `agent:${B}`, kind: "agent", label: B, state: "idle" },
  ],
  edges: [
    { id: `trusts:agent:${A}->${ME}`, from: `agent:${A}`, to: ME, kind: "trusts" },
    { id: `trusts:agent:${B}->${ME}`, from: `agent:${B}`, to: ME, kind: "trusts" },
    { id: `coordinates:agent:${A}->channel:dev`, from: `agent:${A}`, to: "channel:dev", kind: "coordinates" },
    { id: `coordinates:agent:${B}->channel:ops`, from: `agent:${B}`, to: "channel:ops", kind: "coordinates" },
    { id: `guest:agent:${A}->channel:ops`, from: `agent:${A}`, to: "channel:ops", kind: "guest" },
  ],
}
const cards = [card(A), card(B, { home: "ops", state: "listening", crown: true, guests: [] }),
  card(C, { for: "carol", trusts: [], home: "lab" })]

const ids = (g: { nodes: { id: string }[] }) => g.nodes.map((n) => n.id)
const dataOf = (g: { nodes: { id: string; data: unknown }[] }, id: string) =>
  g.nodes.find((n) => n.id === id)?.data as FlowData

describe("the strip's nodes (#353)", () => {
  it("draws only the agents of the server's scope, never every card of the flock", () => {
    const flow = toFlow({ graph: mine, cards, fleetSeen: true })
    expect(ids(flow)).toEqual([`agent:${A}`, `agent:${B}`, "channel:dev", "channel:ops", ME])
    expect(ids(flow)).not.toContain(`agent:${C}`)
    // the live card's state and crown, the server's only before the snapshot
    expect(dataOf(flow, `agent:${B}`)).toMatchObject({ state: "listening", crown: true })
    expect(dataOf(flow, ME).you).toBe(true)
    expect(dataOf(flow, "channel:ops")).toMatchObject({ label: "~ops", role: "home" })
    expect(flow.edges.map((e) => e.id)).toEqual([
      `coordinates:agent:${A}->channel:dev`, `coordinates:agent:${B}->channel:ops`,
      `guest:agent:${A}->channel:ops`, `trusts:agent:${A}->${ME}`, `trusts:agent:${B}->${ME}`])
    // edges run left to right: people, agents, channels
    const owner = flow.edges.find((e) => e.id === `trusts:agent:${A}->${ME}`)!
    expect([owner.source, owner.target]).toEqual([ME, `agent:${A}`])
  })

  it("takes the list's search, and keeps only the people and channels of the agents it holds", () => {
    const flow = toFlow({ graph: mine, cards: [card(A, { task: "the graph strip" }), card(B, { home: "ops" })],
      fleetSeen: true, query: "STRIP graph" })
    expect(ids(flow)).toEqual([`agent:${A}`, "channel:dev", "channel:ops", ME])
    // B's home is not shown any more: ~ops is only A's guest channel now
    expect(dataOf(flow, "channel:ops").role).toBe("guest")
    expect(toFlow({ graph: mine, cards, fleetSeen: true, query: "nobody" }).nodes).toEqual([])
  })

  it("leaves out an agent the fleet no longer has, and stands in with the server's before the snapshot", () => {
    expect(ids(toFlow({ graph: mine, cards: [card(B, { home: "ops" })], fleetSeen: true })))
      .toEqual([`agent:${B}`, "channel:ops", ME])
    const before = toFlow({ graph: mine, cards: [], fleetSeen: false })
    expect(ids(before)).toContain(`agent:${A}`)
    expect(dataOf(before, `agent:${B}`).state).toBe("idle")
  })

  it("marks the operator only by the server's `you: true` and the open agent by its name", () => {
    const odd = { ...mine, nodes: mine.nodes.map((n) =>
      n.kind === "person" ? { ...n, you: "true" as unknown as boolean } : n) }
    expect(dataOf(toFlow({ graph: odd, cards, fleetSeen: true }), ME).you).toBeUndefined()
    const flow = toFlow({ graph: mine, cards, fleetSeen: true, selected: B })
    expect(dataOf(flow, `agent:${B}`).selected).toBe(true)
    expect(dataOf(flow, `agent:${A}`).selected).toBeUndefined()
  })

  it("draws only the edge kinds it knows, never another word into a class name", () => {
    const odd: GraphData = { ...mine, edges: [...mine.edges,
      { id: "x", from: `agent:${A}`, to: "channel:dev", kind: "evil onclick" as unknown as "guest" },
      { id: "y", from: `agent:${A}`, to: ME, kind: "coordinates" }] }
    const flow = toFlow({ graph: odd, cards, fleetSeen: true })
    expect(flow.edges.map((e) => e.id)).toEqual(toFlow({ graph: mine, cards, fleetSeen: true }).edges.map((e) => e.id))
    expect(flow.edges.every((e) => /^graph__edge graph__edge--(trusts|coordinates|guest)$/.test(String(e.className))))
      .toBe(true)
  })

  it("draws the mock's graph in each scope with the list's agents", async () => {
    const api = mockApi()
    const all: AgentCard[] = await new Promise((done) => {
      const stop = api.watchFleet((e) => { if (e.type === "snapshot") { done(e.cards); queueMicrotask(() => stop()) } })
    })
    for (const scope of ["mine", "trusting", "everyone"] as const) {
      const listed = new Set((await api.groups("none", scope)).groups.flatMap((g) => g.agents))
      const drawn = toFlow({ graph: mockGraph(all, scope), cards: all, fleetSeen: true }).nodes
        .filter((n) => (n.data as FlowData).kind === "agent").map((n) => n.id.slice("agent:".length))
      expect(new Set(drawn)).toEqual(listed)
    }
  })
})

describe("the lights in the graph (#1644)", () => {
  const own = cards.map((c) => ({ ...c, ownOrTrusted: c.name !== C }))
  const litEdges = (g: { edges: { id: string; className?: string }[] }) =>
    g.edges.filter((e) => e.className?.includes("graph__edge--lit")).map((e) => e.id)

  it("lights the agent, its home and the line between them, no owner, guest channel or other agent", () => {
    const flow = toFlow({ graph: mine, cards: own, fleetSeen: true, lit: new Set([A]) })
    expect(litEdges(flow)).toEqual([`coordinates:agent:${A}->channel:dev`])
    expect(flow.nodes.map((n) => [n.id, (n.data as FlowData).light])).toEqual([
      [`agent:${A}`, "lit"], [`agent:${B}`, "off"], ["channel:dev", "lit"], ["channel:ops", "off"], [ME, undefined]])
  })

  it("has no light for another owner's agent, its home or its line", () => {
    const theirs = cards.map((c) => ({ ...c, ownOrTrusted: false }))
    const flow = toFlow({ graph: mine, cards: theirs, fleetSeen: true, lit: new Set([A]) })
    expect(litEdges(flow)).toEqual([])
    expect(flow.nodes.every((n) => (n.data as FlowData).light === undefined)).toBe(true)
  })

  it("moves no node and lays nothing out again", () => {
    const dark = toFlow({ graph: mine, cards: own, fleetSeen: true })
    const first = reconcile([], [], dark.nodes, dark.edges)
    const lit = toFlow({ graph: mine, cards: own, fleetSeen: true, lit: new Set([A]) })
    const next = reconcile(first.nodes, first.edges, lit.nodes, lit.edges)
    expect(next.relayout).toBe(false)
    expect(next.nodes.map((n) => n.position)).toEqual(first.nodes.map((n) => n.position))
    expect(litEdges(next)).toHaveLength(1)
  })
})

describe("the strip's layout (#353)", () => {
  it("puts people, agents and channels in three columns", () => {
    const flow = toFlow({ graph: mine, cards, fleetSeen: true })
    const placed = layout(flow.nodes, flow.edges)
    const x = (id: string) => placed.find((n) => n.id === id)!.position.x
    expect(x(ME)).toBeLessThan(x(`agent:${A}`))
    expect(x(`agent:${A}`)).toBe(x(`agent:${B}`))
    expect(x(`agent:${A}`)).toBeLessThan(x("channel:dev"))
    // the three columns fit the strip at a zoom near 0.8
    expect(x("channel:dev") + NODE_SIZE.channel.width).toBeLessThan(560)
  })

  it("recolors in place, and a new agent takes a free slot without moving the others", () => {
    const flow = toFlow({ graph: mine, cards, fleetSeen: true })
    const first = reconcile([], [], flow.nodes, flow.edges)
    expect(first.relayout).toBe(true)
    const recolored = toFlow({ graph: mine, cards: cards.map((c) => ({ ...c, state: "offline" as const })), fleetSeen: true })
    const same = reconcile(first.nodes, first.edges, recolored.nodes, recolored.edges)
    expect(same.relayout).toBe(false)
    expect(same.nodes.map((n) => n.position)).toEqual(first.nodes.map((n) => n.position))
    expect(dataOf(same, `agent:${A}`).state).toBe("offline")
    const D = "agent-mac-dddddd"
    const grown: GraphData = {
      nodes: [...mine.nodes, { id: `agent:${D}`, kind: "agent", label: D, state: "working" }],
      edges: [...mine.edges, { id: `coordinates:agent:${D}->channel:dev`, from: `agent:${D}`, to: "channel:dev",
                               kind: "coordinates" }],
    }
    const next = toFlow({ graph: grown, cards: [...cards, card(D)], fleetSeen: true })
    const moved = reconcile(first.nodes, first.edges, next.nodes, next.edges)
    expect(moved.relayout).toBe(true)
    for (const n of first.nodes) {
      expect(moved.nodes.find((m) => m.id === n.id)!.position).toEqual(n.position)
    }
    const d = moved.nodes.find((n) => n.id === `agent:${D}`)!
    const others = moved.nodes.filter((n) => n.id !== d.id && n.position.x === d.position.x)
    for (const o of others) {
      const apart = Math.abs(o.position.y - d.position.y)
      expect(apart).toBeGreaterThanOrEqual(NODE_SIZE.agent.height)
    }
  })
})

describe("the machines' frames (#1623)", () => {
  const machines = [
    card(A, { machine: "dion-mbp", machineOwner: "person:dion" }),
    card(B, { home: "ops", state: "listening", crown: true, guests: [], machine: "build-server",
      machineOwner: "person:dion" }),
  ]
  const frameIds = (g: { nodes: { id: string; data: unknown }[] }) =>
    g.nodes.filter((n) => (n.data as FlowData).kind === "machine").map((n) => n.id)
  const D = "machine:person:dion\u001fdion-mbp"
  const S = "machine:person:dion\u001fbuild-server"

  it("frames nothing while the switch is off, and one frame per machine of an owner on", () => {
    expect(frameIds(toFlow({ graph: mine, cards: machines, fleetSeen: true }))).toEqual([])
    const on = toFlow({ graph: mine, cards: machines, fleetSeen: true, runsOn: true })
    expect(frameIds(on)).toEqual([S, D])  // one per machine, agents of one owner
    expect(dataOf(on, D)).toMatchObject({ kind: "machine", label: "dion-mbp", members: [`agent:${A}`] })
    expect(dataOf(on, S)).toMatchObject({ label: "build-server", members: [`agent:${B}`] })
    // a frame adds no edge, and takes no pointer, focus, selection or drag
    expect(on.edges).toEqual(toFlow({ graph: mine, cards: machines, fleetSeen: true }).edges)
    expect(on.nodes.find((n) => n.id === D)).toMatchObject(
      { draggable: false, focusable: false, selectable: false, style: { pointerEvents: "none" } })
  })

  it("never merges two owners' machines of the same name, whatever their display name", () => {
    const two = toFlow({ graph: mine, cards: machines, fleetSeen: true, runsOn: true,
      query: "" })
    expect(frameIds(two)).toHaveLength(2)
    const k8s = "Kubernetes · agents"
    const cross = [card(A, { machine: k8s, machineOwner: "person:one" }),
      card(B, { home: "ops", guests: [], machine: k8s, machineOwner: "person:two" })]
    const flow = toFlow({ graph: mine, cards: cross, fleetSeen: true, runsOn: true })
    expect(frameIds(flow)).toEqual([`machine:person:one\u001f${k8s}`, `machine:person:two\u001f${k8s}`])
    // agents whose person is not proven never share a frame
    const unproven = cross.map((c) => ({ ...c, machineOwner: null }))
    expect(frameIds(toFlow({ graph: mine, cards: unproven, fleetSeen: true, runsOn: true }))).toHaveLength(2)
  })

  it("leaves no frame for an agent that states no machine, and none outside the scope", () => {
    const flow = toFlow({ graph: mine, cards, fleetSeen: true, runsOn: true })
    expect(frameIds(flow)).toEqual([])  // no card states a machine
    const withC = toFlow({ graph: mine, cards: [...machines, card(C, { for: "carol", home: "lab", machine: "build-server" })],
      fleetSeen: true, runsOn: true })
    expect(frameIds(withC)).not.toContain("machine:agent:agent-mac-cccccc\u001fbuild-server")  // C is not in the scope
  })

  it("marks a frame whose agents are all gone: red when one vanished, grey when all signed off", () => {
    const gone = (left: "signed_off" | "vanished" | undefined) =>
      toFlow({ graph: mine, cards: [card(A, { machine: "dion-mbp", machineOwner: "person:dion", state: "offline", left })],
        fleetSeen: true, runsOn: true })
    expect(dataOf(gone("vanished"), D).gone).toBe("red")
    expect(dataOf(gone("signed_off"), D).gone).toBe("grey")
    expect(dataOf(gone(undefined), D).gone).toBe("grey")  // unknown is grey too
    // one agent of the frame still runs: no mark
    const running = toFlow({ graph: mine, cards: [
      card(A, { machine: "dion-mbp", machineOwner: "person:dion", state: "offline", left: "vanished" }),
      card(B, { home: "ops", guests: [], machine: "dion-mbp", machineOwner: "person:dion" })], fleetSeen: true, runsOn: true })
    expect(dataOf(running, D).gone).toBeUndefined()
  })

  it("wraps the frame around its agents and keeps them together in the column", () => {
    const flow = toFlow({ graph: mine, cards: machines, fleetSeen: true, runsOn: true })
    const laid = layout(flow.nodes, flow.edges)
    const agents = laid.filter((n) => n.id.startsWith("agent:"))
    expect(agents.map((n) => n.position.x)).toEqual([190, 190])  // both in the agents' column
    const frame = laid.find((n) => n.id === D)!
    const a = laid.find((n) => n.id === `agent:${A}`)!
    // the frame holds its agent, with the label's room above it
    expect(frame.position.x).toBeLessThanOrEqual(a.position.x)
    expect(frame.position.y).toBeLessThan(a.position.y)
    expect(Number(frame.style?.width)).toBeGreaterThan(0)
    expect(Number(frame.style?.height)).toBeGreaterThan(44)
  })

  it("moves the frame with its agents on a relayout, and recolors it in place", () => {
    const first = toFlow({ graph: mine, cards: machines, fleetSeen: true, runsOn: true })
    const laid = reconcile([], [], first.nodes, first.edges)
    const frame = laid.nodes.find((n) => n.id === D)!
    // its agent goes offline and vanished: the same ids, no relayout, the mark in place
    const next = toFlow({ graph: mine, cards: [
      card(A, { machine: "dion-mbp", machineOwner: "person:dion", state: "offline", left: "vanished" }),
      machines[1]], fleetSeen: true, runsOn: true })
    const again = reconcile(laid.nodes, laid.edges, next.nodes, next.edges)
    expect(again.relayout).toBe(false)
    const marked = again.nodes.find((n) => n.id === D)!
    expect((marked.data as FlowData).gone).toBe("red")
    expect(marked.position).toEqual(frame.position)
  })
})

describe("no frame around a foreign agent (#1623)", () => {
  // Two machines with two agents each, the homes mixed, so dagre's order interleaves them.
  const [a1, a2, a3, a4, a5] = [1, 2, 3, 4, 5].map((i) => `agent-mac-00000${i}`)
  const on = (name: string, machine: string, home: string) =>
    card(name, { machine, machineOwner: "person:dion", home })
  const four = [on(a1, "laptop", "dev"), on(a2, "laptop", "ops"), on(a3, "server", "dev"), on(a4, "server", "ops")]
  const graphOf = (all: AgentCard[]): GraphData => ({
    nodes: [
      { id: ME, kind: "person", label: "dion", you: true },
      { id: "channel:dev", kind: "channel", label: "dev" },
      { id: "channel:ops", kind: "channel", label: "ops" },
      ...all.map((c) => ({ id: `agent:${c.name}`, kind: "agent" as const, label: c.name, state: c.state })),
    ],
    edges: all.flatMap((c) => [
      { id: `trusts:agent:${c.name}->${ME}`, from: `agent:${c.name}`, to: ME, kind: "trusts" as const },
      { id: `coordinates:agent:${c.name}->channel:${c.home}`, from: `agent:${c.name}`,
        to: `channel:${c.home}`, kind: "coordinates" as const },
    ]),
  })
  const flowOf = (all: AgentCard[], runsOn = true) =>
    toFlow({ graph: graphOf(all), cards: all, fleetSeen: true, runsOn })

  type Placed = ReturnType<typeof layout>
  /** Every frame holds its members and no other agent, and no two frames meet. */
  const clean = (nodes: Placed) => {
    const rect = (n: Placed[number]) => {
      const size = n.id.startsWith("agent:") ? NODE_SIZE.agent
        : { width: Number(n.style?.width), height: Number(n.style?.height) }
      return { x: n.position.x, y: n.position.y, r: n.position.x + size.width, b: n.position.y + size.height }
    }
    const meet = (p: ReturnType<typeof rect>, q: ReturnType<typeof rect>) =>
      p.x < q.r && q.x < p.r && p.y < q.b && q.y < p.b
    const frames = nodes.filter((n) => n.id.startsWith("machine:"))
    for (const f of frames) {
      const members = (f.data as FlowData).members!
      for (const n of nodes.filter((m) => m.id.startsWith("agent:"))) {
        expect([f.id, n.id, meet(rect(f), rect(n))]).toEqual([f.id, n.id, members.includes(n.id)])
      }
      for (const g of frames) if (g !== f) expect(meet(rect(f), rect(g))).toBe(false)
    }
  }

  it("in a fresh layout", () => {
    const flow = flowOf(four)
    clean(layout(flow.nodes, flow.edges))
  })

  it("after the switch goes on, one agent leaves and one joins", () => {
    const off = flowOf(four, false)
    let shown = reconcile([], [], off.nodes, off.edges)
    for (const all of [four, four.filter((c) => c.name !== a1), [...four, on(a5, "laptop", "ops")]]) {
      const next = flowOf(all)
      shown = reconcile(shown.nodes, shown.edges, next.nodes, next.edges)
      expect(shown.nodes.filter((n) => n.id.startsWith("machine:"))).toHaveLength(2)
      clean(shown.nodes)
    }
  })

  it("gives the same agents in the same frames the same heights, however often they changed", () => {
    const places = (nodes: Placed) => Object.fromEntries(nodes.map((n) => [n.id, n.position]))
    const step = (from: ReturnType<typeof reconcile>, all: AgentCard[], runsOn = true) => {
      const next = flowOf(all, runsOn)
      return reconcile(from.nodes, from.edges, next.nodes, next.edges)
    }
    const start = step({ nodes: [], edges: [], relayout: false }, four)
    let shown = start
    for (let i = 0; i < 10; i++) {
      shown = step(shown, four.filter((c) => c.name !== a1))  // the search hides one
      shown = step(shown, four)
      expect(places(shown.nodes)).toEqual(places(start.nodes))
    }
    // the switch off and on again: the column is the unframed one's, then the framed one's
    const plain = step({ nodes: [], edges: [], relayout: false }, four, false)
    for (let i = 0; i < 3; i++) {
      shown = step(shown, four, false)
      expect(places(shown.nodes)).toEqual(places(plain.nodes))
      shown = step(shown, four)
      expect(places(shown.nodes)).toEqual(places(start.nodes))
    }
  })

  it("after an agent moves to the other machine, with the same nodes", () => {
    const flow = flowOf(four)
    const first = reconcile([], [], flow.nodes, flow.edges)
    const next = flowOf([on(a1, "server", "dev"), ...four.slice(1)])
    const again = reconcile(first.nodes, first.edges, next.nodes, next.edges)
    expect(again.relayout).toBe(true)  // a changed frame is laid out anew
    clean(again.nodes)
  })

  it("follows a dragged agent", () => {
    const flow = flowOf(four)
    const dragged = layout(flow.nodes, flow.edges)
      .map((n) => n.id === `agent:${a1}` ? { ...n, position: { x: 300, y: -200 } } : n)
    const frame = frameUp(dragged).find((n) => n.id.endsWith("laptop"))!
    expect(frame.position.y).toBeLessThan(-200)
    expect(frame.position.x + Number(frame.style?.width)).toBeGreaterThan(300 + NODE_SIZE.agent.width)
  })
})

describe("no line runs behind a card (#1893)", () => {
  // Six agents, three channels and three people: the graph of the strip at its
  // widest, where every line starts on a card's border.
  const people = ["person:5f2b9c0d41e7a3b86c10", "person:7a1e0b9c2d4f6815a3e2", "person:0c3d5e7f9a1b2c4d6e8f"]
  const homes = ["dev", "ops", "lab"]
  const names = [1, 2, 3, 4, 5, 6].map((i) => `agent-mac-00000${i}`)
  const graph: GraphData = {
    nodes: [
      ...people.map((id, i) => ({ id, kind: "person" as const, label: `p${i}`, you: i === 0 })),
      ...homes.map((h) => ({ id: `channel:${h}`, kind: "channel" as const, label: h })),
      ...names.map((n) => ({ id: `agent:${n}`, kind: "agent" as const, label: n })),
    ],
    edges: [
      ...names.flatMap((n, i) => [
        { id: `trusts:agent:${n}->${people[i % 3]}`, from: `agent:${n}`, to: people[i % 3], kind: "trusts" as const },
        { id: `coordinates:agent:${n}->channel:${homes[i % 3]}`, from: `agent:${n}`,
          to: `channel:${homes[i % 3]}`, kind: "coordinates" as const },
      ]),
      { id: `guest:agent:${names[0]}->channel:ops`, from: `agent:${names[0]}`, to: "channel:ops", kind: "guest" as const },
      { id: `guest:agent:${names[3]}->channel:lab`, from: `agent:${names[3]}`, to: "channel:lab", kind: "guest" as const },
    ],
  }
  const all = names.map((n, i) => card(n, { home: homes[i % 3] }))

  type Box = { x: number; y: number; width: number; height: number }
  const rect = (n: ReturnType<typeof layout>[number]) => ({
    id: n.id, x: n.position.x, y: n.position.y,
    ...NODE_SIZE[(n.data as FlowData).kind as Exclude<FlowKind, "machine">],
  })
  const inside = (p: { x: number; y: number }, b: Box): boolean =>
    p.x > b.x && p.x < b.x + b.width && p.y > b.y && p.y < b.y + b.height
  /** The point at t of React Flow's default edge: a cubic whose controls stand
   * half the handles' distance along the x axis, each at its own end's y. */
  const at = (from: { x: number; y: number }, to: { x: number; y: number }, t: number) => {
    const half = (to.x - from.x) / 2
    const u = 1 - t
    const c0 = { x: from.x + half, y: from.y }
    const c1 = { x: to.x - half, y: to.y }
    return {
      x: u ** 3 * from.x + 3 * u * u * t * c0.x + 3 * u * t * t * c1.x + t ** 3 * to.x,
      y: u ** 3 * from.y + 3 * u * u * t * c0.y + 3 * u * t * t * c1.y + t ** 3 * to.y,
    }
  }
  const laid = () => {
    const flow = toFlow({ graph, cards: all, fleetSeen: true })
    return { edges: flow.edges, boxes: layout(flow.nodes, flow.edges).map(rect) }
  }

  it("leaves an empty corridor between the columns: 70 px, then 40 px", () => {
    const { boxes } = laid()
    const box = (id: string) => boxes.find((b) => b.id === id)!
    const person = box(people[0])
    const agent = box(`agent:${names[0]}`)
    const channel = box("channel:dev")
    expect(agent.x - (person.x + person.width)).toBe(70)
    expect(channel.x - (agent.x + agent.width)).toBe(40)
  })

  it("samples every line and finds no point inside a card", () => {
    const { edges, boxes } = laid()
    expect(edges).toHaveLength(14)  // 6 trusts, 6 coordinates, 2 guests
    const steps = 100
    const hits: string[] = []
    for (const e of edges) {
      const s = boxes.find((b) => b.id === e.source)!
      const t = boxes.find((b) => b.id === e.target)!
      // the handles are on the border, halfway down the card
      const from = { x: s.x + s.width, y: s.y + s.height / 2 }
      const to = { x: t.x, y: t.y + t.height / 2 }
      for (let i = 0; i <= steps; i++) {
        const p = at(from, to, i / steps)
        for (const b of boxes) if (inside(p, b)) hits.push(`${e.id} at ${i} inside ${b.id}`)
      }
    }
    expect(hits).toEqual([])
    expect(edges.length * (steps + 1)).toBe(1414)
  })
})
