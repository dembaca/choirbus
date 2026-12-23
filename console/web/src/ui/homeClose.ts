import { useCallback, useEffect, useRef } from "react"

/** What a click on the Manage page hit, read off its target. */
export interface Hit {
  /** A drawer or dialog above the page: none of the page's business. */
  overlay: boolean
  /** The home of the row or forms the click was in, null outside every home. */
  home: string | null
  /** In the home's row, not in the forms below it. */
  row: boolean
  /** On a button, field or link: it does its own thing. */
  control: boolean
}

export function hitOf(target: Element): Hit {
  return {
    overlay: target.closest("[role=dialog], [role=alertdialog], .drawer") !== null,
    home: target.closest("[data-home]")?.getAttribute("data-home") ?? null,
    row: target.closest("[data-row]") !== null,
    control: target.closest("button, a, input, select, textarea, label, summary") !== null,
  }
}

/** The home open after a click: a click on a row toggles it (another row switches in one click), a
 * click outside closes; the open home's forms, a row's own buttons, a text selection and a drag
 * that began in the open home leave it as it is. */
export function openAfterClick(open: string | null, hit: Hit, selected: boolean, pressedIn: string | null): string | null {
  if (ignored(open, hit, selected, pressedIn)) return open
  const own = hit.home !== null && hit.home === open
  if (hit.row) return own ? null : hit.home
  return own ? open : null
}

/** A click that never opens or closes: in a drawer, on a row's button, or the end of a selection. */
function ignored(open: string | null, hit: Hit, selected: boolean, pressedIn: string | null): boolean {
  if (hit.overlay || (hit.row && hit.control)) return true
  if (selected && !hit.control) return true
  return open !== null && pressedIn === open && hit.home !== open
}

/** Closing and switching by pointer and Escape (RT-6.50 step 10); the Edit button stays the keyboard's way and takes
 * the same function. A home with unsaved input (`dirty`) stays open, without a question. */
export function useHomeClose(open: string | null, setOpen: (home: string | null) => void, dirty: (home: string) => boolean) {
  const state = useRef({ open, dirty })
  state.current = { open, dirty }
  const ask = useCallback((next: string | null) => {
    const { open: now, dirty: unsaved } = state.current
    if (next === now || (now !== null && unsaved(now))) return false
    setOpen(next)
    return true
  }, [setOpen])
  useEffect(() => listen(() => state.current.open, ask), [ask])
  return ask
}

/** The page's listeners; returns their removal. */
function listen(openNow: () => string | null, ask: (next: string | null) => boolean): () => void {
  let pressed: string | null = null
  const press = (e: Event) => { pressed = e.target instanceof Element ? hitOf(e.target).home : null }
  const click = (e: Event) => {
    const from = pressed
    pressed = null
    if (!(e.target instanceof Element)) return
    const selected = String(window.getSelection() ?? "") !== ""
    ask(openAfterClick(openNow(), hitOf(e.target), selected, from))
  }
  const key = (e: KeyboardEvent) => { escape(e, openNow(), ask) }
  // capture: the target is still on the page, whatever the click's own handler then removes
  document.addEventListener("mousedown", press, true)
  document.addEventListener("click", click, true)
  document.addEventListener("keydown", key)
  return () => {
    document.removeEventListener("mousedown", press, true)
    document.removeEventListener("click", click, true)
    document.removeEventListener("keydown", key)
  }
}

/** Escape closes the open home and leaves the focus on its Edit, unless a drawer takes the key. */
function escape(e: KeyboardEvent, open: string | null, ask: (next: string | null) => boolean) {
  if (e.key !== "Escape" || e.defaultPrevented || open === null) return
  if (document.querySelector("[role=dialog]")) return
  if (ask(null)) document.querySelector<HTMLElement>(`[data-home="${open}"] [data-edit]`)?.focus()
}
