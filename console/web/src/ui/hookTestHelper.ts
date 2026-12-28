// Test helper: React's hooks without a page, for the tests of a hook's states (#1494). `render` runs a hook once
// more, as React would after a state change, then the effects whose dependencies changed. Nothing in the app
// imports it; a test file mocks "react" with `hooksOver`.
// one array a page: what a closed page still sets reaches no later one
let slots: unknown[] = []
const effects: (() => void)[] = []
let at = 0

function slot(first: () => unknown): number {
  const i = at++
  if (!(i in slots)) slots[i] = first()
  return i
}
const same = (a: unknown, b: unknown[] | undefined): boolean =>
  Array.isArray(a) && b !== undefined && a.every((v, i) => Object.is(v, b[i]))

/** `react` with the four hooks the Manage page's own hooks use. */
export const hooksOver = (react: object): object => ({
  ...react,
  useState: (first: unknown) => {
    const i = slot(() => typeof first === "function" ? (first as () => unknown)() : first)
    const own = slots
    return [own[i], (next: unknown) => { own[i] = typeof next === "function" ? (next as (was: unknown) => unknown)(own[i]) : next }]
  },
  useRef: (first: unknown) => slots[slot(() => ({ current: first }))],
  useCallback: (f: unknown) => f,
  useMemo: (make: () => unknown) => make(),
  useEffect: (run: () => void, deps?: unknown[]) => {
    const i = slot(() => null)
    if (!same(slots[i], deps)) effects.push(run)
    slots[i] = deps
  },
})

/** A page opened anew. */
export const forget = (): void => { slots = []; effects.length = 0 }

export function render<T>(hook: () => T): T {
  at = 0
  const got = hook()
  for (const run of effects.splice(0)) run()
  return got
}

/** The browser's parts the hooks read: an empty storage, the console's own address. */
export const pageGlobals = (): Record<string, unknown> => {
  const kept = new Map<string, string>()
  return {
    localStorage: { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) } },
    location: { hostname: "console.example" },
    window: { addEventListener: () => {}, removeEventListener: () => {} },
  }
}
