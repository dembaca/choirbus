import { describe, expect, it } from "vitest"
import type { AgentCard } from "../api/types"
import { matches } from "./AgentList"
import { wildcard } from "./agentSearch"

// Only the fields the search reads; the rest of a card is not looked at here.
function card(over: Partial<AgentCard>): AgentCard {
  return {
    name: "n".repeat(25), displayName: "agent-one", statedName: null, alias: null, home: "home", guests: [], for: "alice",
    project: "", branch: null, task: "", pr: null, harness: "claude-code", model: "claude-sonnet-5-5",
    version: "0.119.0", ...over,
  } as AgentCard
}

describe("the Agents page search: version, harness and model terms (0.120.0, RT-6.43)", () => {
  const a = card({})
  it("compares a version numerically with each operator", () => {
    expect(matches(a, "version<=0.119.0")).toBe(true)
    expect(matches(a, "version<0.119.0")).toBe(false)
    expect(matches(a, "version=0.119.0")).toBe(true)
    expect(matches(a, "version>=0.119.0")).toBe(true)
    expect(matches(a, "version>0.119.0")).toBe(false)
    expect(matches(a, "version>0.9.0")).toBe(true) // numeric, not text: 119 > 9
    expect(matches(a, "version<0.120.0")).toBe(true)
    expect(matches(a, "version<=v0.119.0")).toBe(true) // a leading v is allowed
    expect(matches(card({ version: "v0.119.0 unchecked" }), "version=0.119.0")).toBe(true)
  })

  it("never matches a version comparison for an unknown version", () => {
    for (const v of ["", "n/a", "unknown"]) {
      const c = card({ version: v })
      expect(matches(c, "version<=0.119.0")).toBe(false)
      expect(matches(c, "version>=0.0.0")).toBe(false)
      expect(matches(c, "version=0.0.0")).toBe(false)
    }
  })

  it("matches the harness by id and by label, as a substring", () => {
    expect(matches(a, "harness:claude")).toBe(true)
    expect(matches(a, "harness:Claude-Code")).toBe(true)
    expect(matches(a, "harness:code")).toBe(true)
    expect(matches(a, "harness:codex")).toBe(false)
    expect(matches(card({ harness: null }), "harness:claude")).toBe(false)
    expect(matches(card({ harness: "opencode" }), "harness:opencode")).toBe(true)
  })

  it("matches the model with a wildcard, any case, or as a substring without one", () => {
    expect(matches(a, "model:sonnet*")).toBe(true) // found anywhere in the model, as a substring is
    expect(matches(a, "model:*sonnet*")).toBe(true)
    expect(matches(a, "model:opus*")).toBe(false)
    expect(matches(a, "model:claude*sonnet*5")).toBe(true)
    expect(matches(a, "model:sonnet*claude")).toBe(false) // the pieces in order
    expect(matches(a, "model:claude*5")).toBe(true)
    expect(matches(a, "model:SONNET")).toBe(true) // no `*`: a substring, any case
    expect(matches(a, "model:opus")).toBe(false)
    expect(matches(card({ model: "Sonnet-5" }), "model:sonnet*")).toBe(true)
  })

  it("combines terms and plain words with AND", () => {
    expect(matches(a, "alice version<=0.119.0 harness:claude model:*sonnet*")).toBe(true)
    expect(matches(a, "alice version<=0.118.0")).toBe(false)
    expect(matches(a, "bob version<=0.119.0")).toBe(false)
    expect(matches(a, "harness:claude model:opus")).toBe(false)
  })

  it("treats a malformed term as a plain word: it filters, it never raises", () => {
    expect(matches(a, "version<=abc")).toBe(false)
    expect(matches(a, "version<=0.119")).toBe(false)
    expect(matches(a, "version<>0.119.0")).toBe(false)
    expect(matches(a, "harness:")).toBe(false)
    expect(matches(a, "model:")).toBe(false)
    expect(matches(a, "colour:red")).toBe(false)
    // a malformed term that is found as plain text in the haystack still matches
    expect(matches(card({ task: "colour:red wanted" }), "colour:red")).toBe(true)
  })

  it("takes regular-expression characters literally", () => {
    expect(wildcard("a.c*", "a.cde")).toBe(true)
    expect(wildcard("a.c*", "abcde")).toBe(false)
    expect(wildcard("(x)*", "(x)y")).toBe(true)
  })

  it("stays linear: many pieces against the longest model text return at once", () => {
    const t0 = Date.now()
    expect(wildcard("*a".repeat(20) + "*b", "a".repeat(64))).toBe(false)
    expect(wildcard("*-".repeat(30) + "*x", "-".repeat(64))).toBe(false)
    expect(wildcard("*a".repeat(20), "a".repeat(64))).toBe(true)
    expect(Date.now() - t0).toBeLessThan(200)
  })
})
