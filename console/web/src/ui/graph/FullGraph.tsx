// The fullscreen graph (#1878): the strip's model, staged for a large screen (stage.ts). It fits again when the
// screen, its own box (the detail opening) or the places change; a status only recolors in place.
import { useEffect, useMemo, useState } from "react"
import {
  Background, BaseEdge, ReactFlow, ReactFlowProvider, getBezierPath,
  useNodesInitialized, useNodesState, useReactFlow, useStore,
} from "@xyflow/react"
import type { Edge, EdgeProps, EdgeTypes, Node } from "@xyflow/react"
import type { AgentCard, GraphData } from "../../api/types"
import type { Lit } from "../../live"
import type { Theme } from "../../theme"
import { toFlow } from "./model"
import { nodeTypes } from "./nodes"
import { stageFlow, type Screen } from "./stage"

const STILL = "(prefers-reduced-motion: reduce)"
const prefersStill = (): boolean => typeof window !== "undefined" && window.matchMedia?.(STILL).matches === true

function useStill(): boolean {
  const [still, setStill] = useState(prefersStill)
  useEffect(() => {
    const query = window.matchMedia?.(STILL)
    const changed = () => { setStill(prefersStill()) }
    query?.addEventListener("change", changed)
    return () => { query?.removeEventListener("change", changed) }
  }, [])
  return still
}

/** The dot of a lit line: it runs from the home to the agent, or stands in the middle when the system has
 * animations off. */
export function Dot({ path, x, y, still }: { path: string; x: number; y: number; still: boolean }) {
  if (still) return <circle className="graph__dot" r="3.5" cx={x} cy={y} />
  return (
    <circle className="graph__dot" r="3.5">
      <animateMotion dur="1.6s" repeatCount="indefinite" path={path} />
    </circle>
  )
}

function LitEdge(props: EdgeProps) {
  const [path, x, y] = getBezierPath(props)
  return (
    <>
      <BaseEdge id={props.id} path={path} />
      <Dot path={path} x={x} y={y} still={useStill()} />
    </>
  )
}

const edgeTypes: EdgeTypes = { lit: LitEdge }
const stageTypes = { ...nodeTypes, zone: () => <div className="gzone" role="presentation" /> }

const windowSize = (): Screen => ({ width: window.innerWidth, height: window.innerHeight })

function useScreen(): Screen {
  const [screen, setScreen] = useState(windowSize)
  useEffect(() => {
    const changed = () => { setScreen(windowSize()) }
    changed()
    window.addEventListener("resize", changed)
    return () => { window.removeEventListener("resize", changed) }
  }, [])
  return screen
}

export type FullGraphProps = {
  graph: GraphData | null
  cards: AgentCard[]
  fleetSeen: boolean
  query: string
  selected: string | null
  lit?: Lit
  theme: Theme
  onNodeClick: (event: unknown, node: Node) => void
  /** A click beside the agents: the detail closes. */
  onEmpty?: () => void
}

function Stage({ graph, cards, fleetSeen, query, selected, lit, theme, onNodeClick, onEmpty }: FullGraphProps) {
  const screen = useScreen()
  const next = useMemo(() => stageFlow(toFlow({ graph, cards, fleetSeen, query, selected, lit }), screen),
    [graph, cards, fleetSeen, query, selected, lit, screen])
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([])
  useEffect(() => {
    // what React Flow measured stays with its node
    setNodes((old) => {
      const before = new Map(old.map((n) => [n.id, n]))
      return next.nodes.map((n) => ({ ...before.get(n.id), ...n }))
    })
  }, [next, setNodes])

  const { fitView } = useReactFlow()
  const ready = useNodesInitialized()
  const width = useStore((s) => s.width)
  const height = useStore((s) => s.height)
  const places = JSON.stringify(nodes.map((n) => [n.id, n.position.x, n.position.y, n.width, n.height]))
  useEffect(() => {
    if (ready) void fitView({ padding: 0.04, maxZoom: 2.5 })
  }, [ready, places, width, height, fitView])

  if (next.nodes.length === 0) return null
  return (
    <div className="graph__canvas graph__canvas--full" role="group" aria-label="The graph in fullscreen">
      <ReactFlow<Node, Edge>
        id="full"
        nodes={nodes}
        edges={next.edges}
        onNodesChange={onNodesChange}
        onNodeClick={(event, node) => { if (node.type === "agent") onNodeClick(event, node); else onEmpty?.() }}
        onPaneClick={onEmpty}
        nodeTypes={stageTypes}
        edgeTypes={edgeTypes}
        nodesDraggable={false}
        nodesConnectable={false}
        edgesFocusable={false}
        elementsSelectable={false}
        colorMode={theme}
        minZoom={0.05}
        maxZoom={2.5}
      >
        <Background gap={24} size={1} />
      </ReactFlow>
    </div>
  )
}

export default function FullGraph(props: FullGraphProps) {
  return (
    <ReactFlowProvider>
      <Stage {...props} />
    </ReactFlowProvider>
  )
}
