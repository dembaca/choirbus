import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { TrustRefused } from "../api/types"
import { loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { sendAgain } from "./approvalsSign"
import { RATE_TRIES, RATE_WAIT_MS, type Waiting } from "./rateWait"

// RT-6.52 step 10c (#1603): the page waits at the console's own limit and sends the remaining homes itself.
const NOW = 1_800_000_000
const record: SavedApprovals = {
  default: "most", homes: [], iat: NOW, until: NOW + 1000, envelope: "{signed}", exp: NOW + 1000,
  took: [], old: {}, failed: ["a", "b", "c"],
}

/** Refuses the given home with the given states, one per call, and takes it after. */
function api(refusals: Record<string, string[]>) {
  return { ...mockApi(), trustSend: vi.fn(async ({ home }: { home: string; envelope: string }) => {
    const state = refusals[home]?.shift()
    if (state !== undefined) throw new TrustRefused(state, state === "rate" ? 429 : 403, null)
  }) }
}

const left = new AbortController()
function round(a: ReturnType<typeof api>, patch: Partial<Waiting> = {}, signal = left.signal) {
  const say = vi.fn()
  const done = sendAgain({
    api: a, anchor: "ann", last: record, now: NOW, targets: { required: ["a", "b", "c"], other: [] },
    waiting: { left: signal, freshUntil: Date.now() + 600_000, say, ...patch },
  })
  return { done, say }
}
const sentTo = (a: ReturnType<typeof api>): string[] => a.trustSend.mock.calls.map((c) => c[0].home)

beforeEach(() => {
  vi.useFakeTimers({ now: NOW * 1000 })
  const kept = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) },
  })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe("RT-6.52 the console's limit on the Manage page (#1603)", () => {
  it("waits and sends the remaining homes with the same signed entry", async () => {
    const a = api({ b: ["rate", "rate"] })
    const { done, say } = round(a)
    await vi.advanceTimersByTimeAsync(2 * RATE_WAIT_MS)
    const got = await done
    expect(sentTo(a)).toEqual(["a", "b", "b", "b", "c"])
    expect(new Set(a.trustSend.mock.calls.map((c) => c[0].envelope))).toEqual(new Set(["{signed}"]))
    expect(say.mock.calls.map((c) => c[0])).toEqual([true, false, true, false])
    expect(got.problem).toBeNull()
    expect(got.saved?.took).toEqual(["a", "b", "c"])
    expect(got.saved?.failed).toEqual([])
  })

  it("gives up after its tries and lists every home not reached", async () => {
    const a = api({ b: Array<string>(99).fill("rate") })
    const { done } = round(a)
    await vi.advanceTimersByTimeAsync((RATE_TRIES + 2) * RATE_WAIT_MS)
    const got = await done
    expect(sentTo(a)).toEqual(["a", ...Array<string>(RATE_TRIES + 1).fill("b")])
    expect(got.saved?.failed).toEqual(["b", "c"])
    expect(got.problem).toBe("Too many at once. Send again in a minute.")
  })

  it("does not wait past the login's 10 minutes", async () => {
    const a = api({ a: ["rate"] })
    const { done, say } = round(a, { freshUntil: Date.now() + RATE_WAIT_MS })
    const got = await done
    expect(sentTo(a)).toEqual(["a"])
    expect(say).not.toHaveBeenCalled()
    expect(got.saved?.failed).toEqual(["a", "b", "c"])
  })

  it("retries no other refusal", async () => {
    const a = api({ a: ["unavailable"], b: ["refused"] })
    const { done, say } = round(a)
    const got = await done
    expect(sentTo(a)).toEqual(["a", "b", "c"])
    expect(say).not.toHaveBeenCalled()
    expect(got.saved?.failed).toEqual(["a", "b"])
  })

  it("sends nothing more once the page is left, and has kept what was reached", async () => {
    const page = new AbortController()
    const a = api({ b: ["rate"] })
    const { done } = round(a, {}, page.signal)
    await vi.advanceTimersByTimeAsync(1)
    expect(loadApprovals("ann")?.failed).toEqual(["b", "c"]) // already kept while waiting
    page.abort()
    expect((await done).saved).toBeNull()
    await vi.advanceTimersByTimeAsync(10 * RATE_WAIT_MS)
    expect(sentTo(a)).toEqual(["a", "b"])
    expect(loadApprovals("ann")?.took).toEqual(["a"])
  })

  it.each([
    ["refuses storage", () => { throw new Error("denied") }],
    ["keeps nothing new and holds an older record", () => JSON.stringify({ ...record, envelope: "{older}", iat: NOW - 1 })],
  ])("goes on where the browser %s", async (_what, getItem) => {
    vi.stubGlobal("localStorage", { getItem, setItem: () => { throw new Error("denied") } })
    const a = api({ b: ["rate"] })
    const { done } = round(a)
    await vi.advanceTimersByTimeAsync(RATE_WAIT_MS)
    const got = await done
    expect(sentTo(a)).toEqual(["a", "b", "b", "c"])
    expect(got.saved?.took).toEqual(["a", "b", "c"])
  })

  it("stops, keeping nothing, where another record replaced the kept one during the wait", async () => {
    const a = api({ b: ["rate"] })
    const { done } = round(a)
    await vi.advanceTimersByTimeAsync(1)
    saveApprovals("ann", { ...record, envelope: "{newer}", iat: NOW + 1 })
    await vi.advanceTimersByTimeAsync(RATE_WAIT_MS)
    expect((await done).saved).toBeNull()
    expect(sentTo(a)).toEqual(["a", "b"])
    expect(loadApprovals("ann")?.envelope).toBe("{newer}")
  })
})
