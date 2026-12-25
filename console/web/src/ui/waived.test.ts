import { describe, expect, it } from "vitest"
import type { Ask, MyAgent } from "../api/types"
import { waivedOf } from "./waived"

const ask: Ask = {
  id: "n1:dev:7", by: "agent-x", displayName: "x", home: "dev", kind: "approval", human: "dion",
  need: "Comment?", at: 0, end: "open", forMe: true, mayAnswer: true,
  agentGone: false, threadId: "n1:dev:7", answers: [], chosen: null,
}
const NOW = 1_800_000_000
const DAY = 86400
const agent = (name: string, asks?: string[], until?: number): MyAgent =>
  ({ name, approvals: { level: "host", until, ...(asks ? { asks } : {}) } }) as MyAgent
const isWaived = (mine: readonly MyAgent[] | null | undefined, a: Ask): boolean => waivedOf(mine, a, NOW) !== null

describe("an ask an unsigned approval is enough for (RT-6.52 step 1c)", () => {
  it("is one the asking agent's own presence names", () => {
    expect(isWaived([agent("agent-x", ["n1:dev:7"])], ask)).toBe(true)
  })

  it("is none without the list, without the agents, or by another agent's word", () => {
    expect(isWaived([agent("agent-x")], ask)).toBe(false)
    expect(isWaived([{ name: "agent-x" } as MyAgent], ask)).toBe(false)
    expect(isWaived(null, ask)).toBe(false)
    expect(isWaived(undefined, ask)).toBe(false)
    expect(isWaived([agent("agent-y", ["n1:dev:7"])], ask)).toBe(false)
    expect(isWaived([agent("agent-x", ["n1:dev:8"])], ask)).toBe(false)
  })

  it("is an open approval only", () => {
    const mine = [agent("agent-x", ["n1:dev:7"])]
    expect(isWaived(mine, { ...ask, kind: "question" })).toBe(false)
    expect(isWaived(mine, { ...ask, end: "answered" })).toBe(false)
    expect(isWaived(mine, { ...ask, end: "expired" })).toBe(false)
  })

  it("names the setting's end in its last 7 days only (#1493)", () => {
    const at = (until?: number) => waivedOf([agent("agent-x", ["n1:dev:7"], until)], ask, NOW)
    expect(at(NOW + 7 * DAY)).toEqual({ until: NOW + 7 * DAY })
    expect(at(NOW + 60)).toEqual({ until: NOW + 60 })
    expect(at(NOW + 7 * DAY + 1)).toEqual({ until: null })
  })

  it("names no end where none is stated, and is none once it has passed (#1493)", () => {
    const at = (until?: number) => waivedOf([agent("agent-x", ["n1:dev:7"], until)], ask, NOW)
    expect(at(undefined)).toEqual({ until: null })
    expect(at(NOW)).toBeNull()
    expect(at(NOW - DAY)).toBeNull()
  })
})
