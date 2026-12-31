import { describe, expect, it } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"

import type { AgentCard } from "../api/types"
import { markNow, remember, rolesShown, RoleButton, RowRoles, sentFor, sentMark, underSwitch, underSwitches } from "./RoleMarks"
import { roleTitle, wantOn } from "./roles"
import { clock } from "../clock"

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
    expect(roleTitle("reviewer", { state: "off", why: "lapsed", at: 0 })).toBe(`Not assigned: switched off at ${clock(0)}, after the wish`)
    expect(roleTitle("reviewer", { state: "off", why: "lapsed" })).toBe("Not assigned: switched off after the wish")
  })

  it("wishes the end of a lit or dim symbol, the role else", () => {
    expect([null, { state: "off" }, { state: "ending" }, { state: "wanted" }, { state: "active" }]
      .map((m) => wantOn(m as Parameters<typeof wantOn>[0]))).toEqual([true, true, true, false, false])
  })

  it("shows the wish just sent, and no \"wanted\" past its time", () => {
    const sent = { state: "wanted" as const, until: 2000 }
    expect(markNow(null, sent, 1000)).toEqual(sent)
    expect(wantOn(markNow(null, sent, 1000))).toBe(false) // a second click is no new wish
    expect(markNow(null, sent, 2000)).toBeNull()
    expect(markNow({ state: "wanted", until: 2000 }, undefined, 2000)).toEqual({ state: "off", why: "expired" })
    expect(markNow({ state: "wanted" }, undefined, 2000)).toEqual({ state: "wanted" })
  })

  it("forgets the sent wish once the card differs, also when the card later reads as before", () => {
    const sent = { state: "wanted" as const, until: 9e9 }
    remember("a:reviewer", null, sent, 0)
    expect(sentFor("a:reviewer", null, 1)).toEqual(sent)
    expect(sentFor("a:reviewer", { state: "active" }, 2)).toBeUndefined()
    expect(sentFor("a:reviewer", null, 3)).toBeUndefined() // the role ended: a click wishes it again
    remember("a:reviewer", null, sent, 0)
    expect(sentFor("a:reviewer", null, 60_000)).toBeUndefined() // never drawn in between
  })

  it("shows a second click on a held or ending role as ending", () => {
    for (const state of ["active", "ending"] as const) expect(sentMark("end", { state }, 5).state).toBe("ending")
    expect(sentMark("end", { state: "wanted" }, 5).state).toBe("off")
    expect(sentMark("on", { state: "ending" }, 5).state).toBe("wanted")
  })

  it("shows a crown still worn without a coordinator as ending, and keeps its button", () => {
    const worn = card({ mine: true, crown: { state: "active" }, reviewer: null }, { pattern: "ad-hoc", patternCounts: true })
    expect(rolesShown(worn, [worn], "hu", 100)).toEqual(["crown"])
    expect(underSwitch("crown", worn, false).roles?.crown).toEqual({ state: "ending" })
    expect(underSwitch("crown", worn, true)).toBe(worn)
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
    const waiting = card({ mine: true, crown: null, reviewer: { state: "wanted" } }) // reviewers unknown
    expect(rolesShown(waiting, [waiting], "hu", 100)).toEqual(["crown", "reviewer"])
  })

  it("draws a worn crown as ending in the list too where the home has no coordinator", () => {
    const worn = card({ mine: true, crown: { state: "active" }, reviewer: null }, { pattern: "ad-hoc", patternCounts: true })
    expect(underSwitches([worn], null, 100)[0]?.roles?.crown).toEqual({ state: "ending" })
    const plain = card({ mine: true, crown: { state: "active" }, reviewer: null })
    expect(underSwitches([plain], null, 100)[0]).toBe(plain)
  })
})
