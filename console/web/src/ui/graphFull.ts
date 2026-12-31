// The graph's fullscreen mode (#1878). The whole document goes fullscreen, so the detail drawer and anything else
// of the page can be drawn over the graph; the class `graph-full` on the root shows the graph alone
// (GraphStrip.css). Where the browser has no Fullscreen API or refuses, the same class fills the window. Nothing
// is stored.
import { useCallback, useEffect, useRef, useState } from "react"

/** Whether a key leaves the mode. In the browser's fullscreen Esc is the browser's (the page cannot hold it
 * back); in a filled window it closes an open detail first (App), the next one leaves. */
export function escapeLeaves(key: string, nativeFullscreen: boolean, detailOpen: boolean): boolean {
  return key === "Escape" && !nativeFullscreen && !detailOpen
}

const exit = () => { void document.exitFullscreen?.()?.catch(() => {}) }

/** The focus the mode's end leaves behind: the click that entered it left the focus on the toggle, which then
 * keeps the strip's focus frame (GraphStrip.css) over a graph the operator has gone back to, where a Space would
 * go straight in again. The graph cannot take it (its fullscreen canvas goes with the mode, the strip's one is
 * hidden until the next render), so the focus goes to the document: the next Tab starts at the page's own first
 * stop, and nothing is drawn around a button the operator has left. */
function leaveToggleFocus(): void {
  const active = document.activeElement as (Element & { blur: () => void }) | null
  if (active?.classList.contains("graph-strip__full")) active.blur()
}

/** The mode itself: what it sets up while on, and the way back. `left` is called when the browser or Esc ends it. */
function hold(detailOpen: () => boolean, left: () => void): () => void {
  const root = document.documentElement
  let gone = false
  root.classList.add("graph-full")
  // refused: the window stays filled
  root.requestFullscreen?.()?.then(() => { if (gone) exit() }, () => {})
  const leave = () => { leaveToggleFocus(); left() }
  const changed = () => { if (!document.fullscreenElement) leave() }
  // capture: before App's handler closes the detail, so one Esc does one thing
  const key = (event: KeyboardEvent) => {
    if (escapeLeaves(event.key, !!document.fullscreenElement, detailOpen())) leave()
  }
  document.addEventListener("fullscreenchange", changed)
  window.addEventListener("keydown", key, true)
  return () => {
    gone = true
    document.removeEventListener("fullscreenchange", changed)
    window.removeEventListener("keydown", key, true)
    root.classList.remove("graph-full")
    if (document.fullscreenElement) exit()
  }
}

/** The mode of the Agents page's graph: left on its own when the page or the open graph goes. */
export function useGraphFull(view: string, graph: string, detail: boolean): { on: boolean; toggle: () => void } {
  const [wanted, setWanted] = useState(false)
  const shown = view === "agents" && graph === "open"
  const on = wanted && shown
  const detailOpen = useRef(detail)
  detailOpen.current = detail
  useEffect(() => { if (!shown) setWanted(false) }, [shown])
  useEffect(() => (on ? hold(() => detailOpen.current, () => { setWanted(false) }) : undefined), [on])
  const toggle = useCallback(() => { setWanted((was) => !was) }, [])
  return { on, toggle }
}
