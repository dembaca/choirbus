// RT-6.43 step 15 (#1520): how the page learns that the bus is not read, and that it is again.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { Ask, PromptsAnswer, Reading } from "./api/types"

// Just enough of React's hooks to run one hook over several renders without a page.
const cells: unknown[] = []
let at = 0
const cell = (init: unknown) => { const i = at++; if (!(i in cells)) cells[i] = init; return i }
vi.mock("react", () => ({
  useState: (init: unknown) => { const i = cell(init); return [cells[i], (v: unknown) => { cells[i] = v }] },
  useRef: (init: unknown) => cells[cell({ current: init })],
  useCallback: (fn: unknown, deps: unknown[]) => {
    const i = cell(null)
    const was = cells[i] as { fn: unknown; deps: unknown[] } | null
    if (was === null || was.deps.some((d, n) => d !== deps[n])) cells[i] = { fn, deps }
    return (cells[i] as { fn: unknown }).fn
  },
  useEffect: (fn: () => void | (() => void), deps: unknown[]) => {
    const i = cell(null)
    const was = cells[i] as { deps: unknown[]; stop: void | (() => void) } | null
    if (was !== null && was.deps.every((d, n) => d === deps[n])) return
    was?.stop?.()
    cells[i] = { deps, stop: fn() }
  },
}))
const { usePrompts } = await import("./usePrompts")
const { useAsks } = await import("./useAsks")
const { SignedOutError } = await import("./api/http")

beforeEach(() => { cells.length = 0; vi.useFakeTimers() })
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers() })

/** The hook over `ms`, drawn again every 100 ms. */
async function pass<T>(hook: () => T, ms: number): Promise<T> {
  const draw = () => { at = 0; return hook() }
  draw()
  for (let t = 0; t < ms; t += 100) { await vi.advanceTimersByTimeAsync(100); draw() }
  return draw()
}

describe("usePrompts", () => {
  it("reads every 30 s, but every 5 s while the bus is not read, and takes the recovery", async () => {
    let reads = 0
    let says: Reading = "yes"
    const api = { prompts: async (): Promise<PromptsAnswer> => { reads++; return { prompts: [], reading: says } } }
    const hook = () => usePrompts(api, true)
    at = 0
    expect(hook().reading).toBe("wait")            // nothing read yet: neither read nor refused
    expect((await pass(hook, 1_000)).reading).toBe("yes")
    reads = 0
    await pass(hook, 29_500)
    expect(reads).toBe(1)
    says = "ended"
    expect((await pass(hook, 30_000)).reading).toBe("ended")
    reads = 0
    await pass(hook, 20_000)
    expect(reads).toBe(4)
    says = "yes"
    expect((await pass(hook, 5_100)).reading).toBe("yes")
  })

  it("reads nothing while off", async () => {
    let reads = 0
    const api = { prompts: async (): Promise<PromptsAnswer> => { reads++; return { prompts: [], reading: "yes" } } }
    await pass(() => usePrompts(api, false), 40_000)
    expect(reads).toBe(0)
  })

  it("says that nothing is read once no first answer came for 10 s since the first failure, until one comes", async () => {
    let fails = true
    const api = { prompts: async (): Promise<PromptsAnswer> => {
      if (fails) throw new Error("500")
      return { prompts: [], reading: "yes" }
    } }
    const hook = () => usePrompts(api, true)
    expect((await pass(hook, 9_800)).reading).toBe("wait")
    expect((await pass(hook, 400)).reading).toBe("no")
    fails = false
    expect((await pass(hook, 5_100)).reading).toBe("yes")
    fails = true
    expect((await pass(hook, 60_000)).reading).toBe("yes")
  })

  it("says nothing of one short failure", async () => {
    const seen = new Set<Reading>()
    let reads = 0
    const once = { prompts: async (): Promise<PromptsAnswer> => {
      if (reads++ === 0) throw new Error("network")
      return { prompts: [], reading: "yes" }
    } }
    await pass(() => { const got = usePrompts(once, true); seen.add(got.reading); return got }, 20_000)
    expect([...seen]).toEqual(["wait", "yes"])
  })

  it("leaves a session that ended to its own notice", async () => {
    const out = { prompts: (): Promise<PromptsAnswer> => Promise.reject(new SignedOutError()) }
    expect((await pass(() => usePrompts(out, true), 20_000)).reading).toBe("wait")
  })

  it("keeps what it read when a read fails", async () => {
    let fails = false
    const api = { prompts: async (): Promise<PromptsAnswer> => {
      if (fails) throw new Error("503")
      return { prompts: [], reading: "no" }
    } }
    await pass(() => usePrompts(api, true), 1_000)
    fails = true
    expect((await pass(() => usePrompts(api, true), 10_000)).reading).toBe("no")
  })
})

describe("useAsks", () => {
  it("counts as read only what came while the bus was read, and reads again at once when it is", async () => {
    let reads = 0
    let reading: Reading = "no"
    const api = { asks: async (): Promise<Ask[]> => { reads++; return [] } }
    const nothing = () => {}
    const hook = () => useAsks(api, { on: true, reading }, nothing, nothing)
    expect((await pass(hook, 6_000)).loaded).toBe(false)
    reads = 0
    reading = "yes"
    at = 0
    expect(hook().loaded).toBe(false)              // the empty answer of before is no "none"
    expect(reads).toBe(1)
    expect((await pass(hook, 200)).loaded).toBe(true)
    reading = "wait"
    expect((await pass(hook, 200)).loaded).toBe(false)
  })
})
