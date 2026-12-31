import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ConsoleApi, MyAgents } from "../api/types"
import { forget, leave, render } from "./hookTestHelper"
import { maySave, mayTake, mayWait, mineOf, NO_AGENT_TIP, signGate, useMyAgents, waitsIn } from "./useMyAgents"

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

describe("RT-6.52 step 1b: a signed setting waits in a home without an agent of hers (#1902)", () => {
  const at = 1_000_000
  const mine = { ...mineOf({ agents: [{ name: "agent-a", home: "dev", last_login: 0 }], trust: { left: 300, covered: ["dev", "lab"], waits: ["lab", "new"] } }), at }

  it("the login's right decides for the two settings that wait, not the agent", () => {
    expect([waitsIn(mine, "lab", at), waitsIn(mine, "dev", at), waitsIn(mine, "ops", at)]).toEqual([true, false, false])
    expect(mayWait(mine, "lab", at)).toBe(true)                  // no agent there, and the credential names the home
    expect(mayWait(mine, "new", at)).toBe(false)                 // the right is still to come with the next credential
    expect(mayWait(mine, "ops", at)).toBe(false)                 // neither an agent nor a right without one
    expect(mayWait(mine, "dev", at)).toBe(true)
    expect(mayWait({ ...mine, trust: { ...mine.trust!, left: 0 } }, "new", at)).toBe(true)   // the pop-up's fresh login brings it
    expect(mayWait(mine, "lab", at + 300_000)).toBeUndefined()   // the window it named is over: no gate
    expect(signGate(mine, ["lab"], at)).toBeNull()
    expect(signGate(mine, ["lab", "new", "ops"], at)).toContain("in new, ops,")
    // nobody's agent runs anywhere: the box's "Sign" still goes while one home may be written
    const none = { ...mine, agents: [] }
    expect(signGate(none, [], at)).toBeNull()
    expect(signGate({ ...none, trust: { left: 300, covered: [], waits: ["new"] } }, [], at)).toBe(NO_AGENT_TIP)
  })

  it("follow, tasks and the pattern still need an agent there", () => {
    expect(maySave(mine, "lab", at)).toBe(false)
    expect(maySave(mine, "dev", at)).toBe(true)
  })

  it("names no such home with a login service before 0.134.0: the gates are those of #1812", () => {
    const old = { ...mineOf({ agents: [], trust: { left: 300, covered: [] } }), at }
    expect([waitsIn(old, "lab", at), mayWait(old, "lab", at)]).toEqual([false, false])
    expect(signGate(old, [], at)).toBe(NO_AGENT_TIP)
    expect(waitsIn(mineOf({ agents: [] }), "lab")).toBeUndefined()   // a console server without the trust state
    expect([mayTake(old, "lab", at), mayTake(mine, "ops", at), mayTake(mine, "lab", at), mayTake(mine, "dev", at)]).toEqual([false, false, true, true])
  })

  it("gates nothing in a home without an agent while the console does not know the login service's list", () => {
    const unknown = { ...mineOf({ agents: [{ name: "agent-a", home: "dev", last_login: 0 }], trust: { left: 300, covered: ["dev"], waits_known: false } }), at }
    expect([waitsIn(unknown, "lab", at), waitsIn(unknown, "dev", at)]).toEqual([undefined, undefined])
    expect([mayWait(unknown, "lab", at), mayWait(unknown, "dev", at)]).toEqual([undefined, true])   // an agent's home is judged as ever
    expect(mayWait({ ...unknown, trust: { ...unknown.trust!, covered: [] } }, "dev", at)).toBe(false)
    expect(maySave(unknown, "lab", at)).toBe(false)               // a follow still needs an agent
    expect([mayTake(unknown, "lab", at), mayTake(unknown, "dev", at)]).toEqual([true, true])   // a refusal there counts
    expect(signGate(unknown, ["lab"], at)).toBeNull()
    // no agent anywhere: "nowhere" is not known either
    expect(signGate({ ...unknown, agents: [], trust: { left: 300, covered: [], waits_known: false } }, [], at)).toBeNull()
  })
})
