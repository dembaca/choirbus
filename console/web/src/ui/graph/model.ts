import dagre from "@dagrejs/dagre"
import type { Edge, Node } from "@xyflow/react"
import type { AgentCard, AgentState, GraphData } from "../../api/types"
import { agentName } from "../agents"
import { matches } from "../AgentList"
import { agentLight, homeLights, type Light, type Lit } from "../../live"

/** What the graph strip is drawn from (#353, restored from the graph view of
 * #145): the graph endpoint over the list's scope (people, channels, agents and
 * the edges between them), the fleet's live cards and the list's search. */
export type GraphInput = {
  graph: GraphData | null
  cards: AgentCard[]
  /** True once the fleet stream's first snapshot came: from then on an agent
   * without a card is gone. Left out it counts as true once any card is there. */
  fleetSeen?: boolean
  /** The list's search: only the agents it holds, and their people and channels. */
  query?: string
  /** The agent whose detail is open: its node is marked. */
  selected?: string | null
  /** The agents that are lit (#1644). */
  lit?: Lit
  /** #1623: draw a labelled frame around the agents of each machine, grouped by
   * owner, from their cards' `machine`. Off: the graph as it was. */
  runsOn?: boolean
}

export type FlowKind = "person" | "agent" | "channel" | "machine"

/** What a custom node renders. `kind` doubles as the React Flow node type. */
export type FlowData = {
  kind: FlowKind
  label: string
  /** person: the logged-in operator's own node, from the graph endpoint's
   * `you` (ADR-015 point 7), never guessed from a name. */
  you?: boolean
  /** agent */
  state?: AgentState
  crown?: boolean
  /** agent: its stated name is another card's too (#199): marked */
  shared?: boolean
  /** agent: its detail is open */
  selected?: boolean
  /** channel: some shown agent's home, else a guest channel */
  role?: "home" | "guest"
  /** machine: the frame's agents (agent node ids), its box computed from theirs */
  members?: string[]
  /** machine: why the frame is marked, when every agent of it is gone (#1623):
   * `red` when one vanished without signing off, `grey` when all signed off
   * or nothing states a reason; absent while one of them runs. */
  gone?: "grey" | "red"
  /** drawn by the fullscreen graph: lines may end on any side (#1878) */
  staged?: boolean
  /** agent, channel: its light; absent where it has none (#1644) */
  light?: Light
}

export type FlowEdgeKind = "trusts" | "coordinates" | "guest"

/** The column a kind stands in, left to right: people, agents, channels. A machine
 * frame (#1623) stands in none: it is laid out around its agents, not by dagre. */
const COLUMN: Record<Exclude<FlowKind, "machine">, number> = { person: 0, agent: 1, channel: 2 }
const COLUMN_GAP = 190

/** Node sizes for the layout; the CSS gives the nodes the same width. The
 * strip is 400 to 460 px wide: three columns fit it at a zoom near 0.8. A
 * machine frame's size is computed around its agents (frameUp). */
export const NODE_SIZE: Record<Exclude<FlowKind, "machine">, { width: number; height: number }> = {
  person: { width: 120, height: 32 },
  agent: { width: 150, height: 44 },
  channel: { width: 130, height: 30 },
}

/** The room a machine frame leaves around its agents (#1623): enough for the
 * frame's label above them and air on every side. */
const FRAME_PAD = { x: 12, top: 30, bottom: 12 } as const

const machineId = (owner: string, machine: string): string => `machine:${owner}\u001f${machine}`

/** The machine frames of the shown agents (#1623): one per machine an owner's
 * agents name, keyed by the owner's anchor (`machineOwner`, never the display
 * name) so two owners' "Kubernetes" never merge (the owner's decision,
 * n1:ai-agent-bus-dev:58908). An agent whose person is not proven shares no
 * frame. An agent without a machine stands in no frame; a frame whose agents are all gone is marked — red when
 * one of them vanished without signing off, grey when all signed off or
 * nothing states a reason. */
function framesOf(cards: readonly AgentCard[], shown: ReadonlySet<string>):
    Map<string, { label: string, members: string[], gone?: "grey" | "red" }> {
  const groups = new Map<string, { label: string, members: string[], cards: AgentCard[] }>()
  for (const c of cards) {
    if (!c.machine || !shown.has(c.name)) continue
    const id = machineId(c.machineOwner ?? `agent:${c.name}`, c.machine)
    const g = groups.get(id) ?? { label: c.machine, members: [], cards: [] }
    g.members.push(agentId(c.name))
    g.cards.push(c)
    groups.set(id, g)
  }
  const out = new Map<string, { label: string, members: string[] }>()
  for (const [id, g] of groups) {
    const gone = g.cards.every((c) => c.state === "offline")
      ? (g.cards.some((c) => c.left === "vanished") ? "red" : "grey")
      : undefined
    out.set(id, { label: g.label, members: g.members, ...(gone ? { gone } : {}) })
  }
  return out
}

/** A node's size: as measured, else as styled, else its kind's. */
function sizeOf(n: Node): { w: number; h: number } {
  const kind = (n.data as FlowData).kind as Exclude<FlowKind, "machine">
  return { w: Number(n.measured?.width ?? n.style?.width ?? NODE_SIZE[kind].width),
           h: Number(n.measured?.height ?? n.style?.height ?? NODE_SIZE[kind].height) }
}

/** The frame that holds all of these nodes, with the frame's room around them. */
function boxAround(members: Node[]): { x: number; y: number; width: number; height: number } {
  const x = Math.min(...members.map((m) => m.position.x)) - FRAME_PAD.x
  const y = Math.min(...members.map((m) => m.position.y)) - FRAME_PAD.top
  const width = Math.max(...members.map((m) => m.position.x - x + sizeOf(m).w)) + FRAME_PAD.x
  const height = Math.max(...members.map((m) => m.position.y - y + sizeOf(m).h)) + FRAME_PAD.bottom
  return { x, y, width, height }
}

/** Places the machine frames around their agents, from the agents' places:
 * the box that holds them all, with the label's room above. Nothing for a
 * frame without members (its agents are all hidden by the search). */
export function frameUp(nodes: Node[]): Node[] {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  return nodes.map((n) => {
    const d = n.data as FlowData
    if (d.kind !== "machine") return n
    const members = (d.members ?? []).map((id) => byId.get(id)).filter((m): m is Node => m !== undefined)
    if (members.length === 0) return n
    const { x, y, width, height } = boxAround(members)
    // Unchanged: the same node, so a pass over the nodes starts no new render.
    if (n.position.x === x && n.position.y === y && n.style?.width === width && n.style?.height === height) return n
    return { ...n, position: { x, y }, style: { ...n.style, width, height } }
  })
}

/** Which frame each framed agent stands in: agent node id to frame node id. */
function frameIndex(nodes: Node[]): Map<string, string> {
  const out = new Map<string, string>()
  for (const n of nodes) {
    const d = n.data as FlowData
    if (d.kind === "machine") for (const m of d.members ?? []) out.set(m, n.id)
  }
  return out
}

const heightOf = (n: Node): number => NODE_SIZE[kindOf(n) as Exclude<FlowKind, "machine">].height

/** The agents' column in blocks, from top to bottom: a frame's agents together,
 * any other agent alone. */
function blocksOf(nodes: Node[], frameOf: Map<string, string>): Node[][] {
  const blocks = new Map<string, Node[]>()
  for (const n of nodes) {
    if (kindOf(n) !== "agent") continue
    const key = frameOf.get(n.id) ?? n.id
    blocks.set(key, [...(blocks.get(key) ?? []), n])
  }
  const down = (a: Node, b: Node): number => a.position.y - b.position.y
  return [...blocks.values()].map((b) => [...b].sort(down)).sort((a, b) => down(a[0], b[0]))
}

/** #1623: orders the agents' column by frame, so no frame encloses another's or
 * an unframed agent: the blocks are packed from the column's top edge, each below
 * the one before it with the frames' own room between them. Nothing of an earlier
 * picture stays in the heights. No frame: nothing moves. */
function columnByFrame(nodes: Node[]): Node[] {
  const frameOf = frameIndex(nodes)
  if (frameOf.size === 0) return nodes
  const placed = new Map<string, number>()
  let y = 0
  let below: number | null = null  // the room under the block before; null: the top one
  for (const block of blocksOf(nodes, frameOf)) {
    const framed = frameOf.has(block[0].id)
    if (below !== null) y += below + (framed ? FRAME_PAD.top : 0)
    for (const n of block) {
      placed.set(n.id, y)
      y += heightOf(n) + NODE_GAP
    }
    below = framed ? FRAME_PAD.bottom : 0
  }
  return nodes.map((n) => {
    const at = placed.get(n.id)
    return at === undefined ? n : { ...n, position: { x: n.position.x, y: at } }
  })
}

/** Whether an agent changed its frame between two models of the same nodes. */
function reframed(prev: Node[], next: Node[]): boolean {
  const was = frameIndex(prev)
  const is = frameIndex(next)
  return was.size !== is.size || [...is].some(([agent, frame]) => was.get(agent) !== frame)
}

const channelName = (name: string): string => name.replace(/^~/, "")
const channelId = (name: string): string => `channel:${channelName(name)}`
const agentId = (name: string): string => `agent:${name}`
/** The graph endpoint's ids carry their kind (`agent:<name>`, `channel:<name>`,
 * `person:<opaque>`): the name after the first colon is the card's or the channel's. */
const nameOf = (id: string): string => id.slice(id.indexOf(":") + 1)
const personId = (id: string): string => `person:${nameOf(id)}`

/** The edge kinds the strip draws: only these words go into a class name, as wire.ts
 * holds the fixture's words; an edge of any other kind is not drawn. */
const EDGE_KINDS: readonly string[] = ["trusts", "coordinates", "guest"] satisfies FlowEdgeKind[]

const kindOf = (node: Node): FlowKind => (node.data as FlowData).kind

/** The space between two nodes of one column, as dagre's `nodesep`. */
const NODE_GAP = 14

/** Every word of the search in `text` (any order, any case), as the list's plain words; the
 * list's terms (`version<=…`, `harness:…`, `model:…`) need a live card, so a graph node
 * without one reads them as plain words and is hidden by them. */
const holds = (text: string, query: string): boolean =>
  query.trim().toLowerCase().split(/\s+/).filter(Boolean).every((w) => text.toLowerCase().includes(w))

/** The lights over the drawn graph (#1644): on the agents, on the homes of own and trusted agents, and on the
 * line from a lit agent to its home. */
function lightUp(nodes: Node[], edges: Edge[], cards: readonly AgentCard[], lit: Lit | undefined): { nodes: Node[]; edges: Edge[] } {
  const homes = homeLights(cards, lit)
  const lights = new Map<string, Light>([
    ...cards.map((c): [string, Light] => [agentId(c.name), agentLight(c, lit)]),
    ...[...homes].map(([home, light]): [string, Light] => [channelId(home), light]),
  ])
  const on = (id: unknown): boolean => lights.get(String(id)) === "lit"
  return {
    nodes: nodes.map((n) => {
      const light = lights.get(n.id) ?? "none"
      return light === "none" ? n : { ...n, data: { ...n.data, light } }
    }),
    edges: edges.map((e) => e.data?.kind === "coordinates" && on(e.data.from)
      ? { ...e, className: `${e.className} graph__edge--lit` } : e),
  }
}

/** The strip's nodes and edges. The agents are the graph endpoint's, which holds
 * the list's scope (the server filters it); their state, crown and name come
 * from the live card, and an agent the fleet no longer has is left out. The
 * search keeps the agents it holds, as the list's does; a person or channel is
 * shown only when an edge ties it to a shown agent. Every id is derived from a
 * name on the wire, so the same input gives the same ids. Positions are all
 * 0,0: `layout` or `reconcile` places them. */
export function toFlow(input: GraphInput): { nodes: Node[]; edges: Edge[] } {
  const { graph, cards, query = "", selected = null } = input
  const live = input.fleetSeen === true || cards.length > 0
  const byName = new Map(cards.map((c) => [c.name, c]))
  const nodes = new Map<string, Node>()
  const edges = new Map<string, Edge>()
  // Every person node gets React Flow's own label, so tabbing to it says the
  // name (and whether it is the operator's).
  const add = (id: string, data: FlowData) => {
    if (!nodes.has(id)) nodes.set(id, {
      id, type: data.kind, position: { x: 0, y: 0 }, data, connectable: false,
      ...(data.kind === "person"
        ? { ariaLabel: data.you ? `${data.label}: you, the logged-in operator` : data.label }
        : {}),
    })
  }
  const link = (kind: FlowEdgeKind, from: string, to: string) => {
    if (from === to || !nodes.has(from) || !nodes.has(to)) return
    // Drawn left to right whatever the edge's direction.
    const col = (id: string): number => COLUMN[kindOf(nodes.get(id)!) as Exclude<FlowKind, "machine">]
    const [source, target] = col(from) <= col(to) ? [from, to] : [to, from]
    const id = `${kind}:${from}->${to}`
    if (edges.has(id)) return
    edges.set(id, {
      id, source, target, type: "default", className: `graph__edge graph__edge--${kind}`,
      data: { kind, from, to },
    })
  }

  const raw = new Map((graph?.nodes ?? []).map((n) => [n.id, n]))
  for (const n of graph?.nodes ?? []) {
    if (n.kind !== "agent") continue
    const bare = nameOf(n.id)
    const card = byName.get(bare)
    if (live && !card) continue
    if (query.trim() && !(card ? matches(card, query) : holds(`${bare} ${n.label}`, query))) continue
    const name = card ? agentName(card) : { text: n.label, shared: false }
    add(agentId(bare), {
      kind: "agent", label: name.text, state: card?.state ?? n.state,
      crown: card ? card.crown : n.crown === true,
      ...(name.shared ? { shared: true } : {}),
      ...(selected === bare ? { selected: true } : {}),
    })
  }
  for (const e of graph?.edges ?? []) {
    if (!EDGE_KINDS.includes(e.kind)) continue
    const kind = e.kind as FlowEdgeKind
    const ends = [raw.get(e.from), raw.get(e.to)]
    const agent = ends.find((n) => n?.kind === "agent")
    const other = ends.find((n) => n !== undefined && n.kind !== "agent")
    if (!agent || !other) continue
    const from = agentId(nameOf(agent.id))
    if (!nodes.has(from)) continue
    if (other.kind === "person") {
      if (kind !== "trusts") continue
      // `=== true`: `/v1/graph` is not decoded, so "false" or 1 must not mark anyone
      add(personId(other.id), { kind: "person", label: other.label, ...(other.you === true ? { you: true } : {}) })
      link(kind, from, personId(other.id))
    } else if (other.kind === "channel" && kind !== "trusts") {
      const id = channelId(nameOf(other.id))
      add(id, { kind: "channel", label: `~${channelName(other.label)}`, role: "guest" })
      // a home of any shown agent is a home, a guest channel of all of them a guest's
      if (kind === "coordinates") {
        const node = nodes.get(id)!
        nodes.set(id, { ...node, data: { ...(node.data as FlowData), role: "home" } })
      }
      link(kind, from, id)
    }
  }

  const order = (a: { id: string }, b: { id: string }) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)
  const out = lightUp([...nodes.values()].sort(order), [...edges.values()].sort(order), cards, input.lit)
  // #1623: the frames come with the list's Host grouping, never the graph's own shape.
  return withFrames(out, cards, input.runsOn === true)
}

/** #1623: one labelled frame per machine an owner's shown agents name; `on`
 * false leaves the strip as it was. A frame is a backdrop: it takes no pointer,
 * focus, selection or drag. */
function withFrames(out: { nodes: Node[]; edges: Edge[] }, cards: readonly AgentCard[], on: boolean):
    { nodes: Node[]; edges: Edge[] } {
  if (!on) return out
  const shown = new Set(out.nodes.filter((n) => kindOf(n) === "agent").map((n) => nameOf(n.id)))
  const frames = [...framesOf(cards, shown)].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
  for (const [id, frame] of frames) {
    out.nodes.push({
      id, type: "machine", position: { x: 0, y: 0 }, connectable: false, zIndex: -1,
      draggable: false, focusable: false, selectable: false, style: { pointerEvents: "none" },
      data: { kind: "machine", label: frame.label, members: frame.members, ...(frame.gone ? { gone: frame.gone } : {}) },
    })
  }
  return out
}

/** Places the nodes in three columns, left to right: people, agents, channels.
 * Dagre (LR) orders the nodes inside each column to keep edges from crossing;
 * the column itself is fixed by the node's kind: every edge gets the column
 * distance as its minimum length, and a hidden root ties each node to its
 * column, so a rank is a column. */
export function layout(nodes: Node[], edges: Edge[]): Node[] {
  const g = new dagre.graphlib.Graph()
  g.setGraph({ rankdir: "LR", nodesep: NODE_GAP, ranksep: 60, marginx: 0, marginy: 0 })
  g.setDefaultEdgeLabel(() => ({}))
  const ROOT = "\u0000root"
  g.setNode(ROOT, { width: 1, height: 1 })
  // A machine frame (#1623) is not a column node: dagre places its agents, and
  // frameUp wraps the box around them afterwards.
  const laid = nodes.filter((n) => kindOf(n) !== "machine")
  for (const n of laid) {
    const kind = kindOf(n) as Exclude<FlowKind, "machine">
    g.setNode(n.id, { ...NODE_SIZE[kind] })
    g.setEdge(ROOT, n.id, { minlen: COLUMN[kind] + 1, weight: 1 })
  }
  for (const e of edges) {
    const s = laid.find((n) => n.id === e.source)
    const t = laid.find((n) => n.id === e.target)
    if (!s || !t) continue
    const span = COLUMN[kindOf(t) as Exclude<FlowKind, "machine">] - COLUMN[kindOf(s) as Exclude<FlowKind, "machine">]
    if (span <= 0) continue
    g.setEdge(e.source, e.target, { minlen: span, weight: 2 })
  }
  dagre.layout(g)
  const placed = laid.map((n) => {
    const kind = kindOf(n) as Exclude<FlowKind, "machine">
    const p = g.node(n.id)
    return {
      ...n,
      position: { x: COLUMN[kind] * COLUMN_GAP, y: Math.round(p.y - NODE_SIZE[kind].height / 2) },
    }
  })
  return frameUp(columnByFrame([...placed, ...nodes.filter((n) => kindOf(n) === "machine")]))
}

type Box = { x: number; y: number; width: number; height: number }

/** Where a node stands and how big it is: React Flow's measure, else the
 * layout's size. */
const box = (n: Node): Box => ({
  x: n.position.x,
  y: n.position.y,
  width: n.measured?.width ?? NODE_SIZE[kindOf(n) as Exclude<FlowKind, "machine">].width,
  height: n.measured?.height ?? NODE_SIZE[kindOf(n) as Exclude<FlowKind, "machine">].height,
})

/** The y nearest to `want.y` at which `want` overlaps none of `taken` (with
 * NODE_GAP around it): dagre's own place if free, else just above or below
 * a node in the way. Only nodes whose x range meets want's take part. */
const freeY = (want: Box, taken: Box[]): number => {
  const inColumn = taken.filter((t) => t.x < want.x + want.width && want.x < t.x + t.width)
  const fits = (y: number) => inColumn.every((t) =>
    y + want.height + NODE_GAP <= t.y || t.y + t.height + NODE_GAP <= y)
  const candidates = [want.y]
  for (const t of inColumn) {
    candidates.push(t.y - want.height - NODE_GAP, t.y + t.height + NODE_GAP)
  }
  const free = candidates.filter(fits).sort((a, b) => Math.abs(a - want.y) - Math.abs(b - want.y) || a - b)
  // Below every node is always free; the candidates include it.
  return free[0]
}

const sameIds = (a: { id: string }[], b: { id: string }[]): boolean => {
  if (a.length !== b.length) return false
  const ids = new Set(a.map((x) => x.id))
  return b.every((x) => ids.has(x.id))
}

/** Folds a new model into the shown one. The same nodes and edges: next's
 * data (a status recolors in place) at prev's positions, no layout. A node
 * or edge came or went: a new layout, in which the nodes that were there
 * keep where they stood, so only the new ones take dagre's place and nothing
 * jumps. With frames on (#1623), before or now, a change of nodes, edges or
 * of an agent's frame takes the new layout whole: the agents move together
 * again. */
export function reconcile(
  prev: Node[], prevEdges: Edge[], next: Node[], nextEdges: Edge[],
): { nodes: Node[]; edges: Edge[]; relayout: boolean } {
  const before = new Map(prev.map((n) => [n.id, n]))
  const keep = (n: Node): Node => {
    const old = before.get(n.id)
    return old ? { ...old, ...n, position: old.position } : n
  }
  if (sameIds(prev, next) && sameIds(prevEdges, nextEdges)) {
    if (!reframed(prev, next)) return { nodes: frameUp(next.map(keep)), edges: nextEdges, relayout: false }
  }
  const placed = layout(next, nextEdges)
  // #1623: with frames on, before or now, the new layout is taken whole: kept
  // places would leave a foreign agent inside a frame, or gaps that stay.
  if (frameIndex(prev).size > 0 || frameIndex(next).size > 0) {
    const anew = placed.map((n) => ({ ...keep(n), position: n.position, ...(n.style ? { style: n.style } : {}) }))
    const order = new Map(next.map((n, i) => [n.id, i]))
    anew.sort((a, b) => order.get(a.id)! - order.get(b.id)!)
    return { nodes: anew, edges: nextEdges, relayout: true }
  }
  // The nodes that stay are held where they were; a new node takes the free
  // slot of its column nearest to dagre's place.
  const held = placed.filter((n) => before.has(n.id)).map(keep)
  const fresh = placed.filter((n) => !before.has(n.id))
  const taken = held.map(box)
  for (const n of fresh) {
    const b = box(n)
    const y = freeY(b, taken)
    taken.push({ ...b, y })
    held.push({ ...n, position: { x: b.x, y } })
  }
  const order = new Map(next.map((n, i) => [n.id, i]))
  held.sort((a, b) => order.get(a.id)! - order.get(b.id)!)
  return { nodes: held, edges: nextEdges, relayout: true }
}
