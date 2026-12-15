import { describe, expect, it } from "vitest"
import type { Operator } from "./api/types"
import { waitForAnchor } from "./anchorWait"

const who = (anchor?: string): Operator => ({ username: "ann", displayName: "ann", groups: [],
  build: { version: null, revision: null }, operator: true, ...(anchor ? { anchor } : {}) })
const now = () => Promise.resolve()

describe("an operator's anchor that comes after the first /v1/me", () => {
  it("is read again until it is there, then the page has it", async () => {
    const answers = [who(), who("dembaca")]
    let asked = 0
    const seen: Operator[] = []
    await waitForAnchor({ me: async () => answers[asked++] }, (m) => seen.push(m), () => false, 5_000, 12, now)
    expect(asked).toBe(2)
    expect(seen.at(-1)?.anchor).toBe("dembaca")
  })

  it("stops after its tries, skips a failed read, and stops with the page", async () => {
    let asked = 0
    await waitForAnchor({ me: async () => { asked++; if (asked === 1) throw new Error("503"); return who() } },
                        () => {}, () => false, 5_000, 3, now)
    expect(asked).toBe(3)
    let gone = false
    asked = 0
    await waitForAnchor({ me: async () => { asked++; gone = true; return who() } }, () => {}, () => gone, 5_000, 12, now)
    expect(asked).toBe(1)
  })
})
