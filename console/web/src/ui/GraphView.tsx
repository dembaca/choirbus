import { useCallback, useEffect, useRef, useState } from "react"
import {
  Background, Controls, ReactFlow, ReactFlowProvider,
  useEdgesState, useNodesInitialized, useNodesState, useReactFlow,
} from "@xyflow/react"
import type { Edge, Node, NodeChange } from "@xyflow/react"
import "@xyflow/react/dist/style.css"
import type { AgentCard, ConsoleApi, GraphData, Scope } from "../api/types"
import { frameUp, reconcile, toFlow } from "./graph/model"
import { nodeTypes } from "./graph/nodes"
import type { Theme } from "../theme"
import type { Lit } from "../live"
import { answerShown, unknownYet, useReading, type Read } from "./BusReading"
import FullGraph from "./graph/FullGraph"
import "./GraphView.css"

/** The graph endpoint is read again this long after the agents, their homes,
 * guest channels or owners changed; a burst costs one read. */
const GRAPH_AGAIN_MS = 500

export type GraphProps = {
  api: ConsoleApi
  /** The list's scope: the server answers only its agents. */
  scope: Scope
  /** The list's search. */
  query: string
  /** What the list shows of the scope (GraphStrip's `listedMark` over `/v1/groups`):
   * it changes when the login's own record brings the operator's anchor, so "Mine"
   * and "Trusting me" fill, and the graph is read again with them. */
  listed: string
  cards: AgentCard[]
  fleetSeen: boolean
  /** The agent whose detail is open. */
  selected: string | null
  /** The agents that are lit (#1644): their node, their home and the line between. */
  lit?: Lit
  /** #1623: draw a labelled frame around the agents of each machine; off: the
   * graph as it was. */
  runsOn?: boolean
  /** The theme in use: React Flow draws its controls in it. */
  theme: Theme
  onOpenAgent: (card: AgentCard) => void
  onFail: (what: string, error: unknown) => void
  /** #1878: draw the fullscreen graph in place of the strip's, which stays as it was. */
  full?: boolean
  /** #1878: a click on empty space in fullscreen. */
  onEmpty?: () => void
}

/** The graph in the strip beside the agents list (#353), on React Flow: the
 * people, agents and channels of the list's scope and search, left to right.
 * This module and its drawing libraries load only when the strip unfolds
 * (GraphStrip's dynamic import). The graph endpoint is read on unfolding, when
 * the scope changes and again when the agents change; the fleet's cards keep
 * the nodes live: a status recolors an agent in place. A new layout runs only
 * when a node or an edge comes or goes, and the nodes already shown keep their
 * place. A click on an agent opens the same detail drawer as the list. */
export default function GraphView({
  api, scope, query, listed, cards, fleetSeen, selected, lit, runsOn, theme, onOpenAgent, onFail,
  full = false, onEmpty,
}: GraphProps) {
  const reading = useReading()
  const [got, setGot] = useState<Read<GraphData>>({ answer: null, under: reading })
  const graph = answerShown(got, (got.answer?.nodes.length ?? 0) > 0, reading)
  // read again when an agent, its home, guest channels, owner or trusts change,
  // when the list's scope fills (the operator's anchor came after the first read) and
  // when the bus is read again
  const mark = cards.map((c) => `${c.name}:${c.home}:${c.guests.join("+")}:${c.for}:${c.trusts.join("+")}`)
    .sort().join(",") + `|${listed}`
  const graphRead = useRef(0)
  const loaded = useRef<Scope | null>(null)
  useEffect(() => {
    // Each read is numbered: only the newest answer is shown.
    const mine = ++graphRead.current
    const read = () => {
      api.graph(scope)
        .then((g) => {
          if (mine !== graphRead.current) return
          loaded.current = scope
          setGot({ answer: g, under: reading })
        })
        .catch((error: unknown) => { if (mine === graphRead.current) onFail("graph", error) })
    }
    // The first read and a new scope at once, a changed flock after a short wait.
    const timer = setTimeout(read, loaded.current === scope ? GRAPH_AGAIN_MS : 0)
    return () => { clearTimeout(timer); graphRead.current += 1 }
  }, [api, onFail, scope, mark, reading])

  const onNodeClick = useCallback((_: unknown, node: Node) => {
    const [kind, ...rest] = node.id.split(":")
    if (kind !== "agent") return
    const card = cards.find((c) => c.name === rest.join(":"))
    if (card) onOpenAgent(card)
  }, [cards, onOpenAgent])

  return (
    <ReactFlowProvider>
      <LiveGraph graph={graph} cards={cards} fleetSeen={fleetSeen} query={query} selected={selected}
        lit={lit} runsOn={runsOn} theme={theme} onNodeClick={onNodeClick} hidden={full} />
      {full && <FullGraph graph={graph} cards={cards} fleetSeen={fleetSeen} query={query} selected={selected}
        lit={lit} theme={theme} onNodeClick={onNodeClick} onEmpty={onEmpty} />}
    </ReactFlowProvider>
  )
}

/** Why the graph is empty; while the bus or the graph (`read`) is not read nobody knows. */
export function NoNodes({ searching, read = true }: { searching: boolean; read?: boolean }) {
  const reading = useReading()
  if (!read || reading !== "yes") return <p className="hint">{unknownYet(reading, "reading the graph…")}</p>
  return <p className="hint">{searching ? "No agent matches this search." : "No agent in this scope."}</p>
}

/** #1623: a frame follows its agents where they stand. The graph is a picture:
 * its cards are not dragged (nodesDraggable off), so only their measured size
 * moves a frame. */
function useFramesFollow(
  onNodesChange: (changes: NodeChange<Node>[]) => void,
  setNodes: (update: (nodes: Node[]) => Node[]) => void,
) {
  return useCallback((changes: NodeChange<Node>[]) => {
    onNodesChange(changes)
    if (changes.some((c) => c.type === "position" || c.type === "dimensions")) setNodes(frameUp)
  }, [onNodesChange, setNodes])
}

function LiveGraph({ graph, cards, fleetSeen, query, selected, lit, runsOn, theme, onNodeClick, hidden }: {
  graph: GraphData | null
  cards: AgentCard[]
  fleetSeen: boolean
  query: string
  selected: string | null
  lit?: Lit
  runsOn?: boolean
  theme: Theme
  onNodeClick: (event: unknown, node: Node) => void
  /** Kept with its places and view while the fullscreen graph is shown. */
  hidden: boolean
}) {
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([])
  const [edges, setEdges] = useEdgesState<Edge>([])
  const shown = useRef<{ nodes: Node[]; edges: Edge[] }>({ nodes: [], edges: [] })
  shown.current = { nodes, edges }
  // The viewport is fitted when the set of nodes changed (a scope, a search, an
  // agent that came or went); a status change never moves it.
  const fitted = useRef(false)

  useEffect(() => {
    if (!graph) return
    const next = toFlow({ graph, cards, fleetSeen, query, selected, lit, runsOn })
    const r = reconcile(shown.current.nodes, shown.current.edges, next.nodes, next.edges)
    setNodes(r.nodes)
    setEdges(r.edges)
    if (r.relayout) fitted.current = false  // a new set of nodes is fitted again
  }, [graph, cards, fleetSeen, query, selected, lit, runsOn, setNodes, setEdges])

  const onChanges = useFramesFollow(onNodesChange, setNodes)

  const { fitView } = useReactFlow()
  const ready = useNodesInitialized()
  useEffect(() => {
    if (hidden || !ready || fitted.current || nodes.length === 0) return
    // a moment later: a canvas just shown again has no size yet
    const later = setTimeout(() => {
      fitted.current = true
      void fitView({ padding: 0.1 })
    }, 50)
    return () => { clearTimeout(later) }
  }, [hidden, ready, nodes, fitView])

  if (!graph || nodes.length === 0) return <NoNodes searching={query.trim() !== ""} read={graph !== null} />
  return (
    <div className="graph__canvas" hidden={hidden} role="group" aria-label="The graph: people, agents and channels of the list">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        onNodesChange={onChanges}
        onNodeClick={onNodeClick}
        nodeTypes={nodeTypes}
        nodesDraggable={false}
        nodesConnectable={false}
        edgesFocusable={false}
        elementsSelectable={false}
        colorMode={theme}
        minZoom={0.2}
      >
        <Background gap={24} size={1} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  )
}
