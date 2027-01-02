import { Fragment } from "react"
import { Handle, Position } from "@xyflow/react"
import type { NodeProps, NodeTypes } from "@xyflow/react"
import type { FlowData } from "./model"
import { CrownIcon } from "../icons"
import { stateText } from "../agents"
import { Led } from "../Led"

const SIDES = [["l", Position.Left], ["r", Position.Right], ["t", Position.Top], ["b", Position.Bottom]] as const

/** The two fixed ends of a node: edges come in on the left, go out on the
 * right; in fullscreen (`staged`, #1878) they may use any side. Read-only:
 * nothing connects by hand. */
function Ends({ staged }: { staged?: boolean }) {
  if (staged) {
    return (
      <>
        {SIDES.map(([id, position]) => (
          <Fragment key={id}>
            <Handle id={id} type="target" position={position} isConnectable={false} />
            <Handle id={id} type="source" position={position} isConnectable={false} />
          </Fragment>
        ))}
      </>
    )
  }
  return (
    <>
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </>
  )
}

const dataOf = (props: NodeProps) => props.data as FlowData

function PersonNode(props: NodeProps) {
  const d = dataOf(props)
  return (
    <div className={`gnode gnode--person${d.you ? " gnode--you" : ""}`}
         title={d.you ? `${d.label} (you)` : d.label}>
      <Ends staged={d.staged} />
      <span className="gnode__label"><span className="gnode__text">{d.label}</span></span>
      {d.you && <span className="gnode__you">you</span>}
    </div>
  )
}

/** An agent's name in two parts: what is cut off where the box is too narrow, and the end that always
 * shows, since agents of one person and project differ only there. The end is the part from the last "-"
 * on, or the last six characters where that part is none or long. */
export function nameParts(name: string): [string, string] {
  const chars = Array.from(name)
  const dash = chars.lastIndexOf("-")
  const at = dash > 0 && dash < chars.length - 1 && chars.length - dash <= 9 ? dash : Math.max(0, chars.length - 6)
  return [chars.slice(0, at).join(""), chars.slice(at).join("")]
}

function AgentName({ name }: { name: string }) {
  const [start, end] = nameParts(name)
  return (
    <span className="gnode__name">
      <span className="gnode__text">{start}</span>
      <span className="gnode__end">{end}</span>
    </span>
  )
}

function AgentNode(props: NodeProps) {
  const d = dataOf(props)
  return (
    <div className={`gnode gnode--agent${d.selected ? " gnode--selected" : ""}`} data-state={d.state}
         title={`${d.label}: ${d.state ? stateText(d.state) : "n/a"}`}>
      <Ends staged={d.staged} />
      <span className="gnode__label">
        {d.light && <Led light={d.light} />}
        {d.crown && <span className="gnode__crown"><CrownIcon size={11} label="coordinator" /></span>}
        <AgentName name={d.label} />
      </span>
      <span className="gnode__meta">
        <span className="gnode__state">{d.state ? stateText(d.state) : "n/a"}</span>
        {d.shared && <span className="gnode__shared" title="another agent states this name too: not confirmed">shared name</span>}
      </span>
    </div>
  )
}

function ChannelNode(props: NodeProps) {
  const d = dataOf(props)
  return (
    <div className={`gnode gnode--channel gnode--${d.role ?? "home"}`} title={`${d.label} (${d.role ?? "home"})`}>
      <Ends staged={d.staged} />
      <span className="gnode__label">
        <span className="gnode__text">{d.label}</span>
        {d.light && <Led light={d.light} />}
      </span>
    </div>
  )
}

/** A machine's frame (#1623): the label and a border around the agents that
 * run on it, drawn behind them. Marked when every agent of it is gone: red
 * when one vanished without signing off, grey when all signed off or nothing
 * states a reason; unmarked while one of them runs. */
function MachineNode(props: NodeProps) {
  const d = dataOf(props)
  return (
    <div className={`gframe${d.gone ? ` gframe--${d.gone}` : ""}`} role="presentation">
      <span className="gframe__label">
        <MachineIcon />
        {d.label}
      </span>
    </div>
  )
}

/** One neutral screen glyph for every kind of machine (the owner's word,
 * n1:ai-agent-bus-dev:58895): no laptop, no rack, nothing that claims more
 * than "a machine". */
function MachineIcon() {
  return (
    <svg className="gframe__icon" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
      <rect x="1.5" y="2.5" width="13" height="9" rx="1.5" fill="none" stroke="currentColor" />
      <path d="M5.5 13.5h5M8 11.5v2" stroke="currentColor" fill="none" />
    </svg>
  )
}

/** A home's area in fullscreen (#1878). The line from its person ends at its top or
 * bottom: without these ends React Flow leaves the line out. */
function ZoneNode() {
  return (
    <div className="gzone" role="presentation">
      {SIDES.filter(([id]) => id === "t" || id === "b").map(([id, position]) =>
        <Handle key={id} id={id} type="target" position={position} isConnectable={false} />)}
    </div>
  )
}

export const nodeTypes: NodeTypes = {
  zone: ZoneNode,
  person: PersonNode,
  agent: AgentNode,
  channel: ChannelNode,
  machine: MachineNode,
}
