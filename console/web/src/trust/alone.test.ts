// One tab at a time judges, sends and removes (#1768, RT-6.55 step 5).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { alone, BUSY_TEXT, LOCK_MS } from "./alone"

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

/** The browser's locks, one holder a name. */
function locks() {
  const tails = new Map<string, Promise<unknown>>()
  return { request: (name: string, { signal }: { signal: AbortSignal }, job: () => Promise<unknown>) => {
    const before = tails.get(name) ?? Promise.resolve()
    const mine = new Promise((yes, no) => {
      signal.addEventListener("abort", () => { no(new DOMException("aborted", "AbortError")) })
      void before.catch(() => {}).then(() => { if (!signal.aborted) job().then(yes, no) })
    })
    tails.set(name, mine)
    return mine
  } }
}

describe("RT-6.55 step 5 one tab at a time (#1768)", () => {
  it("runs one job after another for one person, and passes on what it throws", async () => {
    vi.stubGlobal("navigator", { locks: locks() })
    const order: string[] = []
    let done = (): void => {}
    const first = alone("ann", () => new Promise<void>((r) => { order.push("first"); done = r }))
    const second = alone("ann", async () => { order.push("second"); throw new Error("no") }).catch((e: Error) => e.message)
    await alone("bob", async () => { order.push("bob") })
    expect(order).toEqual(["first", "bob"])
    done()
    await first
    expect([await second, order]).toEqual(["no", ["first", "bob", "second"]])
  })
  it("waits no longer than the limit, and never runs the job after it", async () => {
    vi.stubGlobal("navigator", { locks: locks() })
    let done = (): void => {}
    const first = alone("ann", () => new Promise<void>((r) => { done = r }))
    const job = vi.fn(async () => {})
    const second = alone("ann", job).catch((e: Error) => e.message)
    await vi.advanceTimersByTimeAsync(LOCK_MS)
    expect(await second).toBe(BUSY_TEXT)
    done() // a job that began is not cut off
    await first
    expect(job).not.toHaveBeenCalled()
  })
  it("runs at once without the browser's locks", async () => {
    vi.stubGlobal("navigator", {})
    expect(await alone("ann", async () => 1)).toBe(1)
  })
})
