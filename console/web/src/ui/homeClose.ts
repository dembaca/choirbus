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
    overlay: target.closest("[role=dialog], .drawer") !== null,
    home: target.closest("[data-home]")?.getAttribute("data-home") ?? null,
    row: target.closest("[data-row]") !== null,
    control: target.closest("button, a, input, select, textarea, label, summary") !== null,
  }
}

/** The home open after a click: a click on a row toggles it (another row switches in one click), a
 * click outside closes; the open home's forms, a row's own buttons, a text selection and a drag
 * that began in the open home leave it as it is. */
export function openAfterClick(open: string | null, hit: Hit, selected: boolean, pressedIn: string | null): string | null {
  const own = hit.home !== null && hit.home === open
  const dragged = open !== null && pressedIn === open && !own
  if (hit.overlay || dragged || (selected && !hit.control)) return open
  if (hit.row) {
    if (hit.control) return open
    return own ? null : hit.home
  }
  return own ? open : null
}

/** Closing and switching by pointer and Escape (RT-6.50 step 10); the Edit button stays the keyboard's way and takes
 * the same function. A home with unsaved input (`dirty`) stays open, without a question. */
export function useHomeClose(open: string | null, setOpen: (home: string | null) => void, dirty: (home: string) => boolean) {
  const state = useRef({ open, dirty })
  state.current = { open, dirty }
  const pressed = useRef<string | null>(null)
  const ask = useCallback((next: string | null) => {
    const { open: now, dirty: unsaved } = state.current
    if (next === now || (now !== null && unsaved(now))) return false
    setOpen(next)
    return true
  }, [setOpen])
  useEffect(() => {
    const press = (e: Event) => { pressed.current = e.target instanceof Element ? hitOf(e.target).home : null }
    const click = (e: Event) => {
      const from = pressed.current
      pressed.current = null
      if (!(e.target instanceof Element)) return
      const selected = String(window.getSelection() ?? "") !== ""
      ask(openAfterClick(state.current.open, hitOf(e.target), selected, from))
    }
    const key = (e: KeyboardEvent) => {
      const was = state.current.open
      if (e.key !== "Escape" || e.defaultPrevented || was === null || document.querySelector("[role=dialog]")) return
      if (ask(null)) document.querySelector<HTMLElement>(`[data-home="${was}"] [data-edit]`)?.focus()
    }
    // capture: the target is still on the page, whatever the click's own handler then removes
    document.addEventListener("mousedown", press, true)
    document.addEventListener("click", click, true)
    document.addEventListener("keydown", key)
    return () => {
      document.removeEventListener("mousedown", press, true)
      document.removeEventListener("click", click, true)
      document.removeEventListener("keydown", key)
    }
  }, [ask])
  return ask
}
