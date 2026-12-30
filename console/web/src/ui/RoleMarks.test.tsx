import { describe, expect, it } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"

import type { AgentCard } from "../api/types"
import { rolesShown, RowRoles } from "./RoleMarks"
import { roleTitle, wantOn } from "./roles"

const card = (roles: AgentCard["roles"], over: Partial<AgentCard> = {}): AgentCard =>
  ({ name: "a", home: "~alpha", state: "idle", version: "0.134.0", roles, ...over }) as AgentCard

describe("the role symbols (RT-6.70 step 11, #1643)", () => {
  it("draws each state, and nothing for a plain off", () => {
    for (const state of ["wanted", "active", "ending"] as const) {
      const html = renderToStaticMarkup(<RowRoles card={card({ mine: true, crown: { state }, reviewer: { state } })} />)
      expect(html.match(new RegExp(`role-mark--${state}`, "g"))).toHaveLength(2)
    }
    expect(renderToStaticMarkup(<RowRoles card={card({ mine: true, crown: null, reviewer: null })} />)).toBe("")
  })

  it("says until when, or why not", () => {
    expect(roleTitle("reviewer", { state: "wanted", until: 1 })).toMatch(/^Reviewer wanted · until /)
    expect(roleTitle("reviewer", { state: "off", why: "declined", note: "no other agent free" }))
      .toBe("Not assigned: no other agent free")
    expect(roleTitle("crown", { state: "wanted", why: "no_holder" })).toBe("Coordinator wanted · no coordinator holds the crown")
    expect(roleTitle("crown", { state: "active" })).toBe("coordinator")
  })

  it("wishes the end of a lit or dim symbol, the role else", () => {
    expect([null, { state: "off" }, { state: "ending" }, { state: "wanted" }, { state: "active" }]
      .map((m) => wantOn(m as Parameters<typeof wantOn>[0]))).toEqual([true, true, true, false, false])
  })

  it("offers a button only on an own card, and only where it acts", () => {
    const none = { crown: null, reviewer: null }
    expect(rolesShown(card({ mine: false, ...none }), [], "hu", 100)).toEqual([])
    const own = card({ mine: true, ...none })
    expect(rolesShown(own, [own], "hu", 100)).toEqual(["crown"])
    const yes = card({ mine: true, ...none }, { reviewers: true, patternCounts: true })
    expect(rolesShown(yes, [yes], "hu", 100)).toEqual(["crown", "reviewer"])
    const held = card({ mine: true, crown: null, reviewer: { state: "ending" } })
    expect(rolesShown(held, [held], "hu", 100)).toEqual(["crown", "reviewer"])
    const adHoc = card({ mine: true, ...none }, { pattern: "ad-hoc", patternCounts: true })
    expect(rolesShown(adHoc, [adHoc], "hu", 100)).toEqual([])
  })
})
