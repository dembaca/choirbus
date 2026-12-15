import { afterEach, describe, expect, it, vi } from "vitest"
import type { Operator } from "./api/types"
import { OPERATOR_PLAN, PERSON_PLAN, anchorPlan, keepAnchor, pause, waitForAnchor } from "./anchorWait"

const who = (anchor?: string, over: Partial<Operator> = {}): Operator => ({ username: "ann", displayName: "ann",
  groups: [], build: { version: null, revision: null }, operator: true, ...(anchor ? { anchor } : {}), ...over })
const now = () => Promise.resolve()
const live = new AbortController().signal
const plan = { every: 5_000, tries: 12 }

afterEach(() => { vi.useRealTimers() })

describe("an operator's anchor that comes after the first /v1/me", () => {
  it("is read again until it is there, then the page has it", async () => {
    const answers = [who(), who("dembaca")]
    let asked = 0
    const seen: Operator[] = []
    await waitForAnchor({ me: async () => answers[asked++] }, (m) => seen.push(m), live, plan, now)
    expect(asked).toBe(2)
    expect(seen.at(-1)?.anchor).toBe("dembaca")
  })

  it("stops after its tries, skips a failed read, and stops with the page", async () => {
    let asked = 0
    await waitForAnchor({ me: async () => { asked++; if (asked === 1) throw new Error("503"); return who() } },
                        () => {}, live, { every: 5_000, tries: 3 }, now)
    expect(asked).toBe(3)
    const page = new AbortController()
    asked = 0
    await waitForAnchor({ me: async () => { asked++; page.abort(); return who() } }, () => {}, page.signal, plan, now)
    expect(asked).toBe(1)
  })

  it("clears its pending timer when the page closes, so nothing asks later", async () => {
    vi.useFakeTimers()
    const page = new AbortController()
    let asked = 0
    const run = waitForAnchor({ me: async () => { asked++; return who() } }, () => {}, page.signal, plan)
    expect(vi.getTimerCount()).toBe(1)
    page.abort()
    await run
    expect(vi.getTimerCount()).toBe(0)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(asked).toBe(0)
    page.abort()
    const ended = pause(1_000, page.signal)   // an aborted signal ends a pause at once, without a timer
    expect(vi.getTimerCount()).toBe(0)
    await ended
  })
})

describe("whose anchor the page waits for, and how", () => {
  it("waits for an operator without one, every 5 s for a minute", () => {
    expect(anchorPlan(who())).toBe(OPERATOR_PLAN)
    expect(anchorPlan(who(undefined, { operator: undefined }))).toBe(OPERATOR_PLAN)   // an older server: today's behaviour
    expect(OPERATOR_PLAN.every * OPERATOR_PLAN.tries).toBe(60_000)
  })

  it("waits for nobody whose anchor is there or whose /v1/me is not read yet", () => {
    expect(anchorPlan(who("dembaca"))).toBeNull()
    expect(anchorPlan(who("dembaca", { operator: false, homes: true }))).toBeNull()
    expect(anchorPlan(null)).toBeNull()
  })

  it("waits for a person outside the operators only with the Manage page on, and no more often than the server asks", () => {
    expect(anchorPlan(who(undefined, { operator: false, homes: true }))).toBe(PERSON_PLAN)
    expect(anchorPlan(who(undefined, { operator: false, homes: false }))).toBeNull()
    expect(anchorPlan(who(undefined, { operator: false }))).toBeNull()
    expect(PERSON_PLAN.every).toBeGreaterThanOrEqual(30_000)   // the server asks the login service once a minute (DIRECTORY_EVERY_SEC)
    expect(PERSON_PLAN.every * PERSON_PLAN.tries).toBeGreaterThan(60_000)
  })
})

describe("an answer that says no anchor after the page knows one", () => {
  it("keeps the known anchor of the same login, and takes another login's answer as it is", () => {
    expect(keepAnchor(who("dembaca"), who()).anchor).toBe("dembaca")
    expect(keepAnchor(who("dembaca"), who("other")).anchor).toBe("other")
    expect(keepAnchor(who("dembaca"), who(undefined, { username: "bob" })).anchor).toBeUndefined()
    expect(keepAnchor(null, who()).anchor).toBeUndefined()
    expect(keepAnchor(who(), who()).anchor).toBeUndefined()
  })
})
