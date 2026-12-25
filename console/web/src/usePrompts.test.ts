// RT-6.43 step 15 (#1520): how the page learns that the bus is not read, and that it is again.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { Ask, PromptsAnswer, Reading } from "./api/types"
import { draw, fresh, pass } from "./hooksInTest"

vi.mock("react", async () => (await import("./hooksInTest")).hooks)
const { usePrompts } = await import("./usePrompts")
const { useAsks } = await import("./useAsks")
const { SignedOutError } = await import("./api/http")

beforeEach(() => { fresh(); vi.useFakeTimers() })
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers() })

describe("usePrompts", () => {
  it("reads every 30 s, but every 5 s while the bus is not read, and takes the recovery", async () => {
    let reads = 0
    let says: Reading = "yes"
    const api = { prompts: async (): Promise<PromptsAnswer> => { reads++; return { prompts: [], reading: says } } }
    const hook = () => usePrompts(api, true)
    expect(draw(hook).reading).toBe("wait")            // nothing read yet: neither read nor refused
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
    expect(draw(hook).loaded).toBe(false)              // the empty answer of before is no "none"
    expect(reads).toBe(1)
    expect((await pass(hook, 200)).loaded).toBe(true)
    reading = "wait"
    expect((await pass(hook, 200)).loaded).toBe(false)
  })
})
