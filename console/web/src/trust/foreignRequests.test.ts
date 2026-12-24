// The shared vectors of "Yes, and here" (tests/vectors/foreign-requests.json), as mcp/tests/test_foreignrequests.py runs them.
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import { approveHere, yesHereOffered } from "./foreignRequests"

type Case = Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
const V = JSON.parse(readFileSync(
  fileURLToPath(new URL("../../../../tests/vectors/foreign-requests.json", import.meta.url)), "utf8")) as Record<string, Case[]>

const markOf = (card: string): { iat: number; record: string } => {
  const line = (JSON.parse(card) as { context: string }).context.split("\n").at(-1) ?? ""
  return JSON.parse(line.slice("foreign_request: ".length)) as { iat: number; record: string }
}

describe("Yes, and here builds on the card's record", () => {
  for (const c of V.approve_here) {
    it(c.why, () => {
      expect(approveHere(c.record, c.home, c.person, c.now)).toEqual(
        { default: c.default, homes: c.homes, until: c.until, iat: c.iat })
    })
  }
  for (const c of V.approve_here_refused) it(`refused: ${c.why}`, () => expect(approveHere(c.record, c.home, c.person, c.now)).toBeNull())
})

describe("Yes, and here only on the newest record", () => {
  for (const c of V.yes_here_offered) {
    it(c.why, () => {
      const m = markOf(c.card)
      expect(yesHereOffered(m.iat, m.record !== "", c.known_iat)).toBe(c.offered)
    })
  }
})
