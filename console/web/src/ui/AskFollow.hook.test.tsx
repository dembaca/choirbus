// The Asks page's read for the follow offers (RT-6.54 step 9): the hook itself, which AskFollow.test.tsx does
// not drive — its gates, its one read, the live flag and the saved follows it hands to offerFor.
import { beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))

import type { ConsoleApi, HomesAnswer, MyAgent, Operator } from "../api/types"
import { loadFollows, saveFollow } from "../trust/followStore"
import { FOLLOW_DEFAULT } from "./TrustFollow"
import { useFollowOffers } from "./AskFollow"
import { forget, leave, pageGlobals, render } from "./hookTestHelper"

const me = { username: "ann", anchor: "ann", homes: true } as unknown as Operator
const HOME = { name: "projekt-x", owner: "sub-alice", owner_anchor: "a.lice", state: "active" } as const
const ANSWER = { owned: [], member: [HOME], offered: [], names: { "sub-alice": "alice" } } as unknown as HomesAnswer
const AGENTS = { agents: [{ name: "agent-a", home: "projekt-x" }] } as unknown as { agents: MyAgent[] }
const VIEW = { rp_id: "console.example", keys: [{ credential_id: "b2xk" }], removed: [] }
const onFollow = (): void => {}

beforeEach(() => {
  forget()
  for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
})

/** The api the read uses; `homes` and `keysList` are spies so a gate can prove no read happened. */
const api = (over: Partial<ConsoleApi> = {}) => ({
  homes: vi.fn(async () => ANSWER),
  myAgents: vi.fn(async () => AGENTS),
  keysList: vi.fn(async () => VIEW),
  ...over,
}) as unknown as ConsoleApi & { homes: ReturnType<typeof vi.fn>; keysList: ReturnType<typeof vi.fn> }

const flush = async (): Promise<void> => { await new Promise((ok) => setTimeout(ok, 0)); await new Promise((ok) => setTimeout(ok, 0)) }

describe("the Asks page's read for the follow offers (RT-6.54 step 9)", () => {
  it("offers nothing while a gate is closed, and reads nothing then", async () => {
    for (const [who, go] of [
      [null, onFollow],
      [{ ...me, homes: false }, onFollow],
      [{ ...me, anchor: "" }, onFollow],
      [me, undefined],
    ] as const) {
      forget()
      const a = api()
      const read = () => render(() => useFollowOffers(a, who, go))
      expect(read()).toBeNull()
      await flush()
      expect(read()).toBeNull()
      expect(a.homes).not.toHaveBeenCalled() // no read behind a closed gate
      expect(a.keysList).not.toHaveBeenCalled()
    }
  })

  it("reads the homes, the names, her own agents and the key state once, and hands the way to the form through", async () => {
    const a = api()
    const read = () => render(() => useFollowOffers(a, me, onFollow))
    expect(read()).toBeNull() // nothing before the read comes
    await vi.waitFor(() => { expect(read()).not.toBeNull() })
    const got = read()
    expect(got).toMatchObject({ member: [HOME], names: { "sub-alice": "alice" }, saved: {}, onFollow })
    expect([...(got?.mine ?? [])]).toEqual(["agent-a"])
    expect(a.keysList).not.toHaveBeenCalled() // no unsigned follow: the key list is not asked
    read()
    expect(a.homes).toHaveBeenCalledTimes(1) // the same deps read once, not on every draw
  })

  it("asks the key list only where an unsigned follow depends on it, and drops that follow once a key exists", async () => {
    saveFollow("ann", "projekt-x", { ...FOLLOW_DEFAULT, on: true, until: Date.now() / 1000 + 60, owner: "a.lice", unsigned: true })
    const a = api()
    const read = () => render(() => useFollowOffers(a, me, onFollow))
    await vi.waitFor(() => { expect(read()).not.toBeNull() })
    expect(a.keysList).toHaveBeenCalledTimes(1)
    expect(read()?.saved).toEqual({}) // a key exists: the unsigned follow holds nowhere (RT-6.64)
    expect(loadFollows("ann")["projekt-x"]?.unsigned).toBe(true) // the store keeps it; the offer does not count it
  })

  it("keeps the unsigned follow in the offer where the key list cannot be read", async () => {
    saveFollow("ann", "projekt-x", { ...FOLLOW_DEFAULT, on: true, until: Date.now() / 1000 + 60, owner: "a.lice", unsigned: true })
    const a = api({ keysList: vi.fn(async () => { throw new Error("down") }) })
    const read = () => render(() => useFollowOffers(a, me, onFollow))
    await vi.waitFor(() => { expect(read()).not.toBeNull() })
    expect(read()?.saved["projekt-x"]?.unsigned).toBe(true) // unread says nothing: the follow still may hold
  })

  it("offers nothing where the homes list has no home of another person, and nothing where a list does not come", async () => {
    // each case draws once so the read starts, waits until it was called, flushes its outcome and only then
    // draws again: a first draw after the flush would see the empty start and prove nothing
    const empty = api({ homes: vi.fn(async () => ({ ...ANSWER, member: [] })) })
    const readEmpty = () => render(() => useFollowOffers(empty, me, onFollow))
    readEmpty()
    await vi.waitFor(() => { expect(empty.homes).toHaveBeenCalled() })
    await flush()
    expect(readEmpty()).toBeNull() // no home of another person: nothing to offer
    forget()
    for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
    const down = api({ homes: vi.fn(async () => { throw new Error("down") }) })
    const readDown = () => render(() => useFollowOffers(down, me, onFollow))
    readDown()
    await vi.waitFor(() => { expect(down.homes).toHaveBeenCalled() })
    await flush()
    expect(readDown()).toBeNull() // an offer is never an error
    forget()
    for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
    const noAgents = api({ myAgents: vi.fn(async () => { throw new Error("down") }) })
    const readNoAgents = () => render(() => useFollowOffers(noAgents, me, onFollow))
    readNoAgents()
    await vi.waitFor(() => { expect(noAgents.homes).toHaveBeenCalled() })
    await flush()
    expect(readNoAgents()).toBeNull() // her own agents unread: the read fails, no offer
  })

  it("sets nothing where the page went while the read ran", async () => {
    let resolveHomes: (h: HomesAnswer) => void = () => {}
    const a = api({ homes: vi.fn(() => new Promise<HomesAnswer>((ok) => { resolveHomes = ok })) })
    const read = () => render(() => useFollowOffers(a, me, onFollow))
    expect(read()).toBeNull()
    leave() // the page goes before the read comes back
    resolveHomes(ANSWER)
    await flush()
    expect(read()).toBeNull() // the late answer sets nothing
    expect(a.homes).toHaveBeenCalledTimes(1)
  })
})
