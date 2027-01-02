// The fullscreen graph's layout (#1878): one area per home with its agents inside in two columns, the homes in a
// grid, their people between them. No dagre: the places follow from who is in which home and from the screen's
// size alone, so a status that changes moves nothing.
import { Position, type Edge, type Node } from "@xyflow/react"
import { NODE_SIZE, type FlowData } from "./model"

export type Screen = { width: number; height: number }
type Flow = { nodes: Node[]; edges: Edge[] }

/** More agents than this in one home: more columns, and only the lit lines are drawn. */
export const MANY = 8
const PAD = { side: 24, top: 16, bottom: 20 } as const
const GAP = { x: 40, y: 34, hub: 36, column: 60, row: 40, lane: 100, person: 12 } as const
/** Wider than in the strip: a name of about 30 characters fits beside the lamp and the crown. */
const AGENT = { ...NODE_SIZE.agent, width: 220 }
const HUB = NODE_SIZE.channel
const PERSON = NODE_SIZE.person
/** The room the head (asks, posts, the button) takes from the screen. */
const HEAD = 58

type Home = { id: string; hub: Node | null; agents: Node[]; columns: number; width: number; height: number }
type Spot = { home: Home; column: number; row: number; x: number; y: number; width: number; height: number }
type Grid = { spots: Spot[]; lanes: Map<string, number>; laneTop: Map<number, number>; width: number; height: number }

const dataOf = (n: Node): FlowData => n.data as FlowData
const push = <K, V>(map: Map<K, V[]>, key: K, value: V) => { map.set(key, [...(map.get(key) ?? []), value]) }

/** The columns of the agents in one home: two, or for many of them about the screen's shape. */
export function agentColumns(count: number, screen: Screen): number {
  if (count <= MANY) return 2
  const shape = (screen.width / screen.height) * ((AGENT.height + GAP.y) / (AGENT.width + GAP.x))
  return Math.max(3, Math.round(Math.sqrt(count * shape)))
}

function homeOf(id: string, hub: Node | null, agents: Node[], screen: Screen): Home {
  const columns = agentColumns(agents.length, screen)
  const across = Math.min(columns, agents.length)
  const rows = Math.ceil(agents.length / columns)
  const inner = Math.max(across * AGENT.width + Math.max(0, across - 1) * GAP.x, HUB.width)
  const below = rows === 0 ? 0 : GAP.hub + rows * AGENT.height + (rows - 1) * GAP.y
  return { id, hub, agents, columns, width: inner + 2 * PAD.side, height: PAD.top + HUB.height + below + PAD.bottom }
}

/** Who is where: each agent's home and owner, from the flow's `coordinates` and `trusts` edges. */
function ties(edges: Edge[]) {
  const home = new Map<string, string>()
  const owners = new Map<string, string[]>()
  const channels = new Map<string, string[]>()
  for (const e of edges) {
    const { kind, from, to } = e.data as { kind: string; from: string; to: string }
    if (kind === "trusts") push(owners, from, to)
    else {
      push(channels, from, to)
      if (kind === "coordinates" && !home.has(from)) home.set(from, to)
    }
  }
  return { home, owners, channels }
}
type Ties = ReturnType<typeof ties>

/** The home's main owner: the person most of its agents are of. */
function ownerOf(home: Home, t: Ties): string {
  const count = new Map<string, number>()
  for (const a of home.agents) for (const p of t.owners.get(a.id) ?? []) count.set(p, (count.get(p) ?? 0) + 1)
  return [...count].sort(([a, m], [b, n]) => n - m || a.localeCompare(b))[0]?.[0] ?? ""
}

/** The homes in the order of the grid: one owner's together (the operator's first), after them the owner whose
 * homes share a guest with those already placed. */
function ordered(homes: Home[], t: Ties, people: Map<string, Node>): Home[] {
  const groups = new Map<string, Home[]>()
  for (const h of homes) push(groups, ownerOf(h, t) || `no owner ${h.id}`, h)
  const you = (key: string) => (people.get(key) && dataOf(people.get(key)!).you ? 0 : 1)
  const pending = [...groups].sort(([a], [b]) => you(a) - you(b) || a.localeCompare(b)).map(([, g]) => g)
  const linked = [...t.channels.values()]
  const tied = (a: Home, b: Home) => linked.some((ids) => ids.includes(a.id) && ids.includes(b.id))
  const out: Home[] = []
  while (pending.length > 0) {
    const next = pending.findIndex((g) => g.some((h) => out.some((placed) => tied(placed, h))))
    out.push(...pending.splice(Math.max(0, next), 1)[0])
  }
  return out
}

/** The grid of `columns` columns, filled from top to bottom, with a lane for the people under a row. */
function gridOf(homes: Home[], columns: number, owned: Map<string, string[]>): Grid {
  const rows = Math.ceil(homes.length / columns)
  const at = (i: number) => ({ column: Math.floor(i / rows), row: i % rows })
  const width: number[] = []
  const height: number[] = []
  homes.forEach((h, i) => {
    const { column, row } = at(i)
    width[column] = Math.max(width[column] ?? 0, h.width)
    height[row] = Math.max(height[row] ?? 0, h.height)
  })
  const lanes = new Map<string, number>()
  for (const [person, ids] of owned) {
    const first = Math.min(...ids.map((id) => at(homes.findIndex((h) => h.id === id)).row))
    lanes.set(person, Math.max(0, Math.min(first, rows - 2)))
  }
  const used = new Set(lanes.values())
  const left: number[] = []
  width.reduce((x, w, c) => { left[c] = x; return x + w + GAP.column }, 0)
  const top: number[] = []
  const laneTop = new Map<number, number>()
  let bottom = 0
  let y = 0
  height.forEach((h, r) => {
    top[r] = y
    bottom = y + h
    if (used.has(r)) { laneTop.set(r, bottom); bottom += GAP.lane }
    y = used.has(r) ? bottom : bottom + GAP.row
  })
  const spots = homes.map((home, i) => {
    const { column, row } = at(i)
    return { home, column, row, x: left[column], y: top[row], width: width[column], height: height[row] }
  })
  return { spots, lanes, laneTop, width: left[width.length - 1] + width[width.length - 1], height: bottom }
}

/** The grid that can be shown largest on this screen. */
function largest(homes: Home[], owned: Map<string, string[]>, screen: Screen): Grid {
  const zoom = (g: Grid) => Math.min(screen.width / g.width, (screen.height - HEAD) / g.height)
  let best = gridOf(homes, 1, owned)
  for (let columns = 2; columns <= homes.length; columns++) {
    const grid = gridOf(homes, columns, owned)
    if (zoom(grid) > zoom(best)) best = grid
  }
  return best
}

type Point = { x: number; y: number }

const staged = (n: Node, size: { width: number; height: number }, at: Point, parentId?: string): Node => ({
  ...n, ...size, position: { x: Math.round(at.x), y: Math.round(at.y) }, draggable: false,
  data: { ...n.data, staged: true }, ...(parentId ? { parentId } : {}),
})

type Side = "l" | "r" | "t" | "b"

/** Where the owners' lines end on an area. Stated here: React Flow would keep the ends it
 * read at the area's earlier size, since restage sets `measured` to the new one. */
const zoneEnds = (width: number, height: number): NonNullable<Node["handles"]> => [
  { id: "t", type: "target", position: Position.Top, x: width / 2 - 0.5, y: 0, width: 1, height: 1 },
  { id: "b", type: "target", position: Position.Bottom, x: width / 2 - 0.5, y: height - 1, width: 1, height: 1 },
]

/** One home's area, its hub and agents, and the side of each agent its line enters by. */
function homeNodes(spot: Spot): { nodes: Node[]; sides: Map<string, Side> } {
  const { home, width } = spot
  const id = `zone:${home.id}`
  // A channel without agents of its own (the lobby) is only its node: no area (#1878).
  if (home.hub && home.agents.length === 0) {
    return { nodes: [staged(home.hub, HUB, { x: spot.x + (width - HUB.width) / 2, y: spot.y + PAD.top })], sides: new Map() }
  }
  const nodes: Node[] = [{
    id, type: "zone", position: { x: spot.x, y: spot.y }, width, height: spot.height, data: {},
    draggable: false, focusable: false, selectable: false, connectable: false, style: { pointerEvents: "none" },
    handles: zoneEnds(width, spot.height),
  }]
  const sides = new Map<string, Side>()
  if (home.hub) nodes.push(staged(home.hub, HUB, { x: (width - HUB.width) / 2, y: PAD.top }, id))
  const { columns, agents } = home
  agents.forEach((agent, i) => {
    const row = Math.floor(i / columns)
    const inRow = Math.min(columns, agents.length - row * columns)
    const single = inRow === 1
    const across = single ? 1 : Math.min(columns, agents.length)
    const span = across * AGENT.width + (across - 1) * GAP.x
    const column = i % columns
    const x = (width - span) / 2 + column * (AGENT.width + GAP.x)
    const y = PAD.top + HUB.height + GAP.hub + row * (AGENT.height + GAP.y)
    sides.set(agent.id, single || columns > 2 ? "t" : column === 0 ? "r" : "l")
    nodes.push(staged(agent, AGENT, { x, y }, id))
  })
  return { nodes, sides }
}

/** The people in their lanes: under the middle of their homes beside the lane, never on one another. */
function peopleNodes(grid: Grid, people: Map<string, Node>, owned: Map<string, string[]>): Node[] {
  const wanted = [...grid.lanes].map(([person, lane]) => {
    const theirs = grid.spots.filter((s) => owned.get(person)!.includes(s.home.id))
    const near = theirs.filter((s) => s.row === lane || s.row === lane + 1)
    const by = near.length > 0 ? near : theirs
    const x = by.reduce((sum, s) => sum + s.x + s.width / 2, 0) / by.length - PERSON.width / 2
    return { person, lane, x }
  }).sort((a, b) => a.lane - b.lane || a.x - b.x || a.person.localeCompare(b.person))
  let lane = -1
  let free = 0
  return wanted.map((w) => {
    const x = w.lane === lane ? Math.max(w.x, free) : w.x
    lane = w.lane
    free = x + PERSON.width + GAP.person
    return staged(people.get(w.person)!, PERSON, { x, y: grid.laneTop.get(w.lane)! + (GAP.lane - PERSON.height) / 2 })
  })
}

/** A line's two nodes and the side of each it ends on. */
type Ends = { source: string; target: string; from: Side; to: Side }

const line = (id: string, kind: string, { source, target, from, to }: Ends, lit = false): Edge => ({
  id, source, target, sourceHandle: from, targetHandle: to, type: lit ? "lit" : "default",
  className: `graph__edge graph__edge--${kind}${lit ? " graph__edge--lit" : ""}`,
})

/** The sides of a guest line's two ends: facing each other between columns; between homes stacked in one column
 * both on the agent's outer side, so the line makes no loop (#1878). */
function guestEnds(own: Spot | undefined, there: Spot, agentSide: Side | undefined): [Side, Side] {
  if (own?.x === there.x) {
    // an agent its home's line enters from the left stands in the right column
    const outer = agentSide === "l" ? "r" : "l"
    return [outer, outer]
  }
  return own !== undefined && there.x > own.x ? ["r", "l"] : ["l", "r"]
}

/** What the lines are drawn from: where the homes, the people and the agents' ends stand. */
type Staging = { grid: Grid; t: Ties; sides: Map<string, Side>; owned: Map<string, string[]> }
type Lines = Staging & { spotOf: Map<string, Spot>; picked: Set<string> }

/** A home's hub to one of its agents; in a home of many columns only a lit one. */
function hubLine(e: Edge, own: Spot, s: Lines): Edge | null {
  const { kind, from, to } = e.data as { kind: string; from: string; to: string }
  const lit = e.className?.includes("graph__edge--lit") === true
  if (!lit && own.home.columns !== 2) return null
  return line(e.id, kind, { source: to, target: from, from: "b", to: s.sides.get(from)! }, lit)
}

/** A guest to the other home's hub; to a channel without agents of its own only for the selected agent (#1878). */
function guestLine(e: Edge, own: Spot | undefined, s: Lines): Edge | null {
  const { from, to } = e.data as { from: string; to: string }
  const there = s.spotOf.get(to)
  if (!there || (there.home.agents.length === 0 && !s.picked.has(from))) return null
  const [out, into] = guestEnds(own, there, s.sides.get(from))
  return line(e.id, "guest", { source: from, target: to, from: out, to: into })
}

function flowLine(e: Edge, s: Lines): Edge | null {
  const { kind, from, to } = e.data as { kind: string; from: string; to: string }
  const own = s.spotOf.get(s.t.home.get(from) ?? "none")
  if (kind === "coordinates" && own?.home.id === to) return hubLine(e, own, s)
  return kind === "trusts" ? null : guestLine(e, own, s)
}

/** The lines: a hub to its agents, a guest to the other home's hub, a person to each home of theirs. */
function lines(flow: Flow, staging: Staging): Edge[] {
  const spotOf = new Map(staging.grid.spots.map((s) => [s.home.id, s]))
  const picked = new Set(flow.nodes.filter((n) => dataOf(n).selected === true).map((n) => n.id))
  const s = { ...staging, spotOf, picked }
  return [...flow.edges.flatMap((e) => flowLine(e, s) ?? []), ...ownerLines(s)]
}

function ownerLines({ grid, owned, spotOf }: Lines): Edge[] {
  return [...grid.lanes].flatMap(([person, lane]) => owned.get(person)!.map((id) => {
    const above = spotOf.get(id)!.row <= lane
    return line(`own:${person}->${id}`, "trusts",
      { source: person, target: `zone:${id}`, from: above ? "t" : "b", to: above ? "b" : "t" })
  }))
}

/** Folds a new layout over the shown nodes. What React Flow knows of a node stays with it,
 * but its measured size is the layout's: React Flow fits by `measured` before `width`, so a
 * size of the window before would fit the graph wrongly until it measured again. */
export function restage(shown: Node[], next: Node[]): Node[] {
  const before = new Map(shown.map((n) => [n.id, n]))
  return next.map((n) => ({ ...before.get(n.id), ...n, measured: { width: n.width!, height: n.height! } }))
}

/** The model's nodes and edges (toFlow, without the machine frames) as the fullscreen graph shows them. */
export function stageFlow(flow: Flow, screen: Screen): Flow {
  const t = ties(flow.edges)
  const people = new Map(flow.nodes.filter((n) => dataOf(n).kind === "person").map((n) => [n.id, n]))
  const agents = flow.nodes.filter((n) => dataOf(n).kind === "agent")
  const hubs = flow.nodes.filter((n) => dataOf(n).kind === "channel")
  const homes = hubs.map((hub) => homeOf(hub.id, hub, agents.filter((a) => t.home.get(a.id) === hub.id), screen))
  const homeless = agents.filter((a) => !t.home.has(a.id))
  if (homeless.length > 0) homes.push(homeOf("none", null, homeless, screen))
  if (homes.length === 0) return { nodes: [], edges: [] }
  // the homes each person has an agent in
  const owned = new Map<string, string[]>()
  for (const h of homes) {
    const of = new Set(h.agents.flatMap((a) => t.owners.get(a.id) ?? []))
    for (const person of of) if (people.has(person)) push(owned, person, h.id)
  }
  const grid = largest(ordered(homes, t, people), owned, screen)
  const parts = grid.spots.map(homeNodes)
  const sides = new Map(parts.flatMap((p) => [...p.sides]))
  return {
    nodes: [...parts.flatMap((p) => p.nodes), ...peopleNodes(grid, people, owned)],
    edges: lines(flow, { grid, t, sides, owned }),
  }
}
