import { lazy, Suspense, useLayoutEffect, useRef, type KeyboardEvent, type PointerEvent, type ReactNode } from "react"
import { ChevronRight, Maximize2, Minimize2 } from "lucide-react"
import type { AgentCard, GroupsAnswer } from "../api/types"
import { matches } from "./AgentList"
import { GRAPH_HEIGHT, graphHeightOf, type Prefs } from "../prefs"
import type { GraphProps } from "./GraphView"
import { GraphIcon } from "./icons"
import { unknownYet, useReading } from "./BusReading"
import { allPosts, PostCount } from "./PostCount"
import "./GraphStrip.css"

/** The graph and its drawing libraries (React Flow, dagre) as a chunk of their
 * own: imported the first time the strip unfolds, never at the page's load. */
const GraphView = lazy(() => import("./GraphView"))

/** What the list shows of its scope, as one string for the graph's re-read key: the
 * listed agents and the operator's own count. Both change when the login's own record
 * brings the operator's anchor after the first read ("Mine" was empty before it). */
export function listedMark(answer: GroupsAnswer | null): string {
  if (!answer) return ""
  const names = answer.groups.flatMap((g) => g.agents).sort().join(",")
  return `${answer.scope}:${answer.glance.mine.total}:${names}`
}

/** The remembered change a click on the strip makes (prefs.ts, per person). */
export function graphPatch(open: boolean): Pick<Prefs, "graph"> {
  return { graph: open ? "open" : "folded" }
}

/** The remembered change a click on the "Runs on" switch makes (#1623, per person). */
export function runsOnPatch(on: boolean): Pick<Prefs, "runsOn"> {
  return { runsOn: on ? "on" : "off" }
}

/** #1623: whether an agent the graph shows states a machine: one of the list's
 * scope (`names`, left out: every card) that the search holds. */
export function hasMachine(cards: readonly AgentCard[], names: ReadonlySet<string> | undefined, query: string): boolean {
  return cards.some((c) => !!c.machine && (names?.has(c.name) ?? true) && (!query.trim() || matches(c, query)))
}

/** The agents of the list's scope; undefined until the list is read. */
export function listedNames(answer: GroupsAnswer | null): ReadonlySet<string> | undefined {
  return answer ? new Set(answer.groups.flatMap((g) => g.agents)) : undefined
}

/** The remembered height a drag or a key press makes (prefs.ts, per person), or null to go
 * back to filling the window. */
export function graphHeightPatch(px: number | null): Pick<Prefs, "graphHeight"> {
  return { graphHeight: px === null ? null : graphHeightOf(px) }
}

/** A dragged or keyed height held within the bounds the prefs keep: a graph neither
 * smaller than it can be read nor taller than any window. */
export function clampGraphHeight(px: number): number {
  return Math.min(GRAPH_HEIGHT.max, Math.max(GRAPH_HEIGHT.min, Math.round(px)))
}

/** The step of an arrow key on the height handle, of a shifted one, and of PageUp and PageDown. */
export const GRAPH_STEP = { key: 24, shift: 96, page: 96 } as const

/** Keeps the handle's `aria-valuenow` the graph's height now, also while it fills the window
 * (the height is CSS's then, not the prefs'): once at mount and whenever the graph's box changes
 * size. It writes the attribute on the element and never state, so the page does not
 * re-render. It renders only a mark to find the strip by. */
function HeightNow() {
  const mark = useRef<HTMLElement | null>(null)
  useLayoutEffect(() => {
    const strip = mark.current?.closest<HTMLElement>(".graph-strip") ?? null
    const body = strip?.querySelector<HTMLElement>(".graph-strip__body") ?? null
    const grip = strip?.querySelector<HTMLElement>(".graph-strip__grip") ?? null
    if (!body || !grip) return
    const now = () => { grip.setAttribute("aria-valuenow", String(Math.round(body.getBoundingClientRect().height))) }
    now()
    if (typeof ResizeObserver === "undefined") return
    const watch = new ResizeObserver(now)
    watch.observe(body)
    return () => { watch.disconnect() }
  }, [])
  return <i ref={mark} hidden aria-hidden="true" />
}

/** The fullscreen mode (#1878) as the strip needs it: App holds it (useGraphFull). */
export type FullMode = {
  on: boolean
  /** `byMouse`: a click with the mouse (Enter and Space give detail 0), which leaves no focus frame behind. */
  onToggle: (byMouse: boolean) => void
  /** A click on empty space: the detail closes. */
  onEmpty: () => void
  openAsks: number
  asksLoaded: boolean
}

function FullButton({ full }: { full?: FullMode }) {
  if (!full) return null
  const label = full.on ? "Leave fullscreen" : "Fullscreen"
  return (
    <button type="button" className="graph-strip__toggle graph-strip__full" aria-label={label} title={label}
      onClick={(event) => full.onToggle(event.detail > 0)}>
      {full.on ? <Minimize2 size={15} aria-hidden="true" /> : <Maximize2 size={15} aria-hidden="true" />}
    </button>
  )
}

/** The live signs at the top left in fullscreen: the open asks and today's posts, and while the bus is not read,
 * that it is not. */
function FullSigns({ full, cards }: { full: FullMode; cards: readonly AgentCard[] }) {
  const reading = useReading()
  return (
    <div className="graph-strip__signs">
      {full.asksLoaded && (
        <span className="graph-strip__asks">Asks <b className={full.openAsks > 0 ? "is-open" : undefined}>{full.openAsks}</b></span>
      )}
      <PostCount of={allPosts(cards)} />
      {reading !== "yes" && <span className="hint">{unknownYet(reading, "reading the bus…")}</span>}
    </div>
  )
}

const stripClass = (height: number | null, full: boolean): string =>
  ["graph-strip", height !== null && "graph-strip--sized", full && "graph-strip--full"].filter(Boolean).join(" ")

/** The height a key on the height handle asks for, from the height now; undefined for any other key. */
function keyedHeight(key: string, shift: boolean, now: number): number | undefined {
  const step = shift ? GRAPH_STEP.shift : GRAPH_STEP.key
  const to = new Map<string, number>([
    ["ArrowDown", now + step], ["ArrowUp", now - step],
    ["PageDown", now + GRAPH_STEP.page], ["PageUp", now - GRAPH_STEP.page],
    ["Home", GRAPH_HEIGHT.min], ["End", GRAPH_HEIGHT.max],
  ]).get(key)
  return to === undefined ? undefined : clampGraphHeight(to)
}

// The drag works on the elements themselves, not on state: the page does not re-render
// at every pointer move, and the prefs get the height once, when the drag ends.
const bodyOf = (grip: HTMLElement): HTMLElement | null => grip.previousElementSibling as HTMLElement | null
const stripOf = (grip: HTMLElement): HTMLElement | null => grip.closest(".graph-strip")

function startDrag(e: PointerEvent<HTMLDivElement>) {
  const body = bodyOf(e.currentTarget)
  if (!body) return
  e.currentTarget.setPointerCapture(e.pointerId)
  e.currentTarget.dataset.drag = `${e.clientY}:${body.getBoundingClientRect().height}`
  delete e.currentTarget.dataset.height
  stripOf(e.currentTarget)?.classList.add("graph-strip--sized")
}

function moveDrag(e: PointerEvent<HTMLDivElement>) {
  const [from, base] = (e.currentTarget.dataset.drag ?? "").split(":").map(Number)
  const body = bodyOf(e.currentTarget)
  if (from === undefined || base === undefined || Number.isNaN(from) || !body) return
  const px = clampGraphHeight(base + e.clientY - from)
  body.style.height = `${px}px`
  e.currentTarget.dataset.height = String(px)
}

/** The handle under the graph that sets its height, by drag, keys or a double click. */
function HeightGrip({ shown, onHeight }: { shown: number | null; onHeight: (px: number | null) => void }) {
  const endDrag = (e: PointerEvent<HTMLDivElement>) => {
    if (!e.currentTarget.dataset.drag) return
    const px = Number(e.currentTarget.dataset.height)
    delete e.currentTarget.dataset.drag
    delete e.currentTarget.dataset.height
    if (Number.isFinite(px) && px > 0) onHeight(px)
    else if (shown === null) stripOf(e.currentTarget)?.classList.remove("graph-strip--sized")
  }
  const fill = (grip: HTMLElement) => {   // back to filling the window
    const body = bodyOf(grip)
    if (body) body.style.height = ""
    stripOf(grip)?.classList.remove("graph-strip--sized")
    onHeight(null)
  }
  const keyed = (e: KeyboardEvent<HTMLDivElement>) => {
    const body = bodyOf(e.currentTarget)
    if (!body) return
    const px = keyedHeight(e.key, e.shiftKey, shown ?? body.getBoundingClientRect().height)
    if (px !== undefined) onHeight(px)
    else if (e.key === "Escape") fill(e.currentTarget)
    else return
    e.preventDefault()
  }
  return (
    <div className="graph-strip__grip" role="separator" aria-orientation="horizontal" tabIndex={0}
      aria-label="Graph height" aria-valuemin={GRAPH_HEIGHT.min} aria-valuemax={GRAPH_HEIGHT.max}
      aria-valuenow={shown ?? undefined}
      title="Drag to change the height; arrow and Page keys too, Home the smallest, End the tallest; a double click or Escape fills the window"
      onPointerDown={startDrag} onPointerMove={moveDrag} onPointerUp={endDrag} onPointerCancel={endDrag}
      onKeyDown={keyed} onDoubleClick={(e) => fill(e.currentTarget)} />
  )
}

// Plain functions, not components: their buttons stand in GraphStrip's own element tree,
// and the folded strip stays the same <aside> element when it unfolds.
function foldedStrip(onUnfold: () => void) {
  return (
    <aside className="graph-strip graph-strip--folded" aria-label="Graph, folded">
      <button type="button" className="graph-strip__toggle" aria-expanded={false}
        aria-label="Unfold the graph" title="Graph" onClick={onUnfold}>
        <GraphIcon />
      </button>
    </aside>
  )
}

/** #1623: the "Runs on" frames, off at start; the switch is not there at
 * all when no shown agent states a machine (a member who may see none). */
function RunsOnSwitch({ cards, names, query, on, onChange }: {
  cards: readonly AgentCard[]
  names?: ReadonlySet<string>
  query: string
  on: boolean
  onChange?: (on: boolean) => void
}) {
  if (!hasMachine(cards, names, query)) return null
  return (
    <label className="graph-strip__runs" title="Group the graph by the machine each agent runs on">
      <input type="checkbox" checked={on} onChange={(e) => onChange?.(e.target.checked)} />
      Runs on
    </label>
  )
}

function foldButton(onFold: () => void) {
  return (
    <button type="button" className="graph-strip__toggle" aria-expanded={true}
      aria-label="Fold the graph" title="Fold the graph" onClick={onFold}>
      <ChevronRight size={15} aria-hidden="true" />
    </button>
  )
}

/** The open strip's head; `runs` is the "Runs on" switch, not there in fullscreen, which draws no frames (#1878). */
function stripHead(fullscreen: FullMode | undefined, cards: readonly AgentCard[], onFold: () => void, runs: ReactNode) {
  const inFull = fullscreen?.on === true
  return (
    <div className="graph-strip__head">
      {inFull ? <FullSigns full={fullscreen!} cards={cards} /> : <h2>Graph</h2>}
      {!inFull && runs}
      <FullButton full={fullscreen} />
      {!inFull && foldButton(onFold)}
    </div>
  )
}

/** The graph as a strip at the right edge of the Agents page (#353, the owner's
 * design note of 2026-11-28): folded, a narrow unlabeled strip with one icon;
 * a click unfolds the graph from the right, 400 to 460 px wide, with the
 * people, channels and agents of the list's scope and search. A click on an
 * agent opens the detail drawer, which lies over the graph. Not in the menu:
 * the strip belongs to the Agents page. */
export function GraphStrip({ open, onToggle, height = null, onHeight, runsOn, onRunsOn, names, cards, fullscreen, ...graph }: GraphProps & {
  fullscreen?: FullMode
  open: boolean
  onToggle: (open: boolean) => void
  /** The height the operator dragged the graph to (px, null: it fills the window's height). */
  height?: number | null
  /** The height to remember after a drag or a key press; null: back to filling the window. */
  onHeight?: (px: number | null) => void
  /** #1623: whether the graph frames the agents by the machine they run on;
   * the frames are off at start (the pref's default). */
  runsOn?: boolean
  /** The agents of the list's scope: the switch is there only when one shown states a machine. */
  names?: ReadonlySet<string>
  /** The pick to remember after a click on the "Runs on" switch. */
  onRunsOn?: (on: boolean) => void
}) {
  const inFull = fullscreen?.on === true
  const shown = inFull ? null : height
  if (!open) return foldedStrip(() => onToggle(true))
  return (
    <aside className={stripClass(shown, inFull)} aria-label="Graph">
      {stripHead(fullscreen, cards, () => onToggle(false),
        <RunsOnSwitch cards={cards} names={names} query={graph.query} on={runsOn === true} onChange={onRunsOn} />)}
      {!inFull && (
        <p className="hint graph-strip__hint">
          People, homes and agents of the list beside it. A click on an agent opens its detail.
        </p>
      )}
      <HeightNow />
      <div className="graph-strip__body" style={shown !== null ? { height: shown } : undefined}>
        <Suspense fallback={<p className="hint">loading the graph…</p>}>
          <GraphView {...graph} cards={cards} runsOn={runsOn} full={inFull} onEmpty={fullscreen?.onEmpty} />
        </Suspense>
      </div>
      {onHeight && !inFull && <HeightGrip shown={shown} onHeight={onHeight} />}
    </aside>
  )
}
