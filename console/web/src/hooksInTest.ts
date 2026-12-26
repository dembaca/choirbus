// For tests: just enough of React's hooks to run one hook or component over several renders without a page.
// A test takes them in place of React's with vi.mock("react", …).
import { vi } from "vitest"

type Kept = { deps: readonly unknown[] | undefined; value: unknown }

let cells: unknown[] = []
let at = 0
/** What `useContext` gives: the tests know one context, the reading. */
let context: unknown = "yes"

const cell = (init: () => unknown): number => { const i = at++; if (!(i in cells)) cells[i] = init(); return i }
const same = (was: Kept | null, deps: readonly unknown[] | undefined): boolean =>
  was?.deps !== undefined && deps !== undefined && was.deps.every((d, n) => Object.is(d, deps[n]))

function useMemo(make: () => unknown, deps: readonly unknown[]): unknown {
  const i = cell(() => null)
  if (!same(cells[i] as Kept | null, deps)) cells[i] = { deps, value: make() }
  return (cells[i] as Kept).value
}

function useEffect(run: () => void | (() => void), deps?: readonly unknown[]): void {
  const i = cell(() => null)
  const was = cells[i] as Kept | null
  if (same(was, deps)) return
  if (typeof was?.value === "function") was.value()
  cells[i] = { deps, value: run() }
}

export const hooks = {
  useState: (init: unknown) => {
    const i = cell(() => (typeof init === "function" ? init() : init))
    return [cells[i], (v: unknown) => { cells[i] = typeof v === "function" ? v(cells[i]) : v }]
  },
  useRef: (init: unknown) => cells[cell(() => ({ current: init }))],
  useCallback: (fn: unknown, deps: readonly unknown[]) => useMemo(() => fn, deps),
  useContext: () => context,
  useSyncExternalStore: (_subscribe: unknown, get: () => unknown) => get(),
  useMemo,
  useEffect,
}

/** Forgets every hook; `useContext` gives `reading`. */
export function fresh(reading: unknown = "yes"): void { cells = []; context = reading }
export function provide(reading: unknown): void { context = reading }

export function draw<T>(hook: () => T): T { at = 0; return hook() }

/** The hook over `ms`, drawn again every 100 ms. */
export async function pass<T>(hook: () => T, ms: number): Promise<T> {
  draw(hook)
  for (let t = 0; t < ms; t += 100) { await vi.advanceTimersByTimeAsync(100); draw(hook) }
  return draw(hook)
}
