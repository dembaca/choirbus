import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ConsoleApi, MyAgents } from "../api/types"
import { forget, leave, render } from "./hookTestHelper"
import { maySave, useMyAgents } from "./useMyAgents"

vi.mock("react", async (original) => (await import("./hookTestHelper")).hooksOver(await original()))

beforeEach(() => { forget(); vi.useFakeTimers() })
afterEach(() => { leave(); vi.useRealTimers() })

describe("her agents and the trust state, read every 30 s (#1812)", () => {
  it("keeps the last answer where a read fails, with the time it came, and its window runs out", async () => {
    let fail = false
    const answer: MyAgents = { agents: [{ name: "agent-a", home: "dev", last_login: 0 }], trust: { left: 60, covered: [] } }
    const api = { myAgents: () => fail ? Promise.reject(new Error("down")) : Promise.resolve(answer) } as unknown as ConsoleApi
    const page = () => render(() => useMyAgents(api, true))
    page()
    await vi.advanceTimersByTimeAsync(0)
    const first = page()
    expect(first).toEqual({ ...answer, at: Date.now() })
    expect(maySave(first, "dev")).toBe(false)             // the credential does not carry dev yet
    fail = true
    await vi.advanceTimersByTimeAsync(59_000)
    expect(page()).toEqual(first)                         // a failed read replaced nothing
    expect(maySave(page(), "dev")).toBe(false)
    await vi.advanceTimersByTimeAsync(1_000)
    expect(maySave(page(), "dev")).toBeUndefined()        // the window it named is over: no gate
  })

  it("leaves the trust state out where the server does", async () => {
    const api = { myAgents: () => Promise.resolve({ agents: [] }) } as unknown as ConsoleApi
    render(() => useMyAgents(api, true))
    await vi.advanceTimersByTimeAsync(0)
    const got = render(() => useMyAgents(api, true))
    expect(got.trust).toBeUndefined()
    expect(maySave(got, "dev")).toBeUndefined()
  })

  it("an older answer that comes late never replaces a newer one", async () => {
    const answer = (home: string): MyAgents => ({ agents: [{ name: "agent-a", home, last_login: 0 }], trust: { left: 300, covered: [home] } })
    const waits: ((got: MyAgents) => void)[] = []
    const api = { myAgents: () => new Promise<MyAgents>((go) => { waits.push(go) }) } as unknown as ConsoleApi
    const page = () => render(() => useMyAgents(api, true))
    page()
    await vi.advanceTimersByTimeAsync(30_000) // the first read still runs when the second starts
    expect(waits.length).toBe(2)
    waits[1]?.(answer("new"))
    await vi.advanceTimersByTimeAsync(0)
    expect(page().agents?.[0]?.home).toBe("new")
    const at = page().at
    await vi.advanceTimersByTimeAsync(5_000)
    waits[0]?.(answer("old")) // 35 s on its way
    await vi.advanceTimersByTimeAsync(0)
    expect(page().agents?.[0]?.home).toBe("new")
    expect(page().at).toBe(at) // nor a fresh time for the old word
    await vi.advanceTimersByTimeAsync(25_000)
    waits[2]?.(answer("newest"))
    await vi.advanceTimersByTimeAsync(0)
    expect(page().agents?.[0]?.home).toBe("newest")
  })
})
