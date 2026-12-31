// Test helper: React's hooks without a page, for the tests of a hook's states (#1494). `render` runs a hook once
// more, as React would after a state change, then the effects whose dependencies changed. Nothing in the app
// imports it; a test file mocks "react" with `hooksOver`.
// one array a page: what a closed page still sets reaches no later one
import type { KeysView } from "../api/types"

let slots: unknown[] = []
const effects: (() => void)[] = []
// the effects of the open page, to end with it
const ends = new Set<{ end?: (() => void) | undefined }>()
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
  // no provider stands above a page rendered here: a context gives its default
  useContext: (context: { _currentValue: unknown }) => context._currentValue,
  useMemo: (make: () => unknown) => make(),
  useEffect: (run: () => (() => void) | undefined, deps?: unknown[]) => {
    const own = slots[slot(() => ({}))] as { deps?: unknown[]; end?: (() => void) | undefined }
    if (!same(own.deps, deps)) effects.push(() => { own.end?.(); own.end = run() ?? undefined; ends.add(own) })
    own.deps = deps
  },
})

// the hooks of one component of a whole page, by where it stands in the tree
const scopes = new Map<string, unknown[]>()

/** Runs one component of a page's tree with hooks of its own, kept under `id` (its place in the tree): a row
 * that opens brings new components without moving the state of those after it. */
export function scoped<T>(id: string, run: () => T): T {
  const outer = slots, was = at
  let own = scopes.get(id)
  if (own === undefined) scopes.set(id, own = [])
  slots = own
  at = 0
  try { return run() } finally { slots = outer; at = was }
}

/** A page opened anew. */
export const forget = (): void => { slots = []; scopes.clear(); effects.length = 0; ends.clear() }

/** The open page is left: its effects end, as when React takes it away. What it still waits for goes on. */
export const leave = (): void => {
  for (const own of ends) own.end?.()
  ends.clear()
}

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

/** The console's key list as the page asks for it, with these passkeys on it. */
export const listing = (...ids: string[]): { keysList: () => Promise<KeysView> } => ({
  keysList: async () => ({
    rp_id: "console.example", origin: "https://console.example", removed: [],
    keys: ids.map((credential_id) => ({ credential_id, alg: "ES256" as const, public_key: "AA", label: "k", added: 1 })),
  }),
})
