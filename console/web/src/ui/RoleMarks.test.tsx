import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"

import type { AgentCard } from "../api/types"
import { markNow, remember, rolesShown, RoleButton, RowRoles, sentFor, sentMark, underSwitch, underSwitches } from "./RoleMarks"
import { roleTitle, wantOn } from "./roles"
import { clock } from "../clock"
import { savePattern } from "../trust/patternStore"
import { TERM_MAX } from "../trust/signedobj"
import type { OwnPatterns, PatternRecord } from "../trust/ownSettings"
import { pageGlobals } from "./hookTestHelper"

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

  it("follows the setting the home's switch counts: none gone with its passkey, the records read back (RT-6.70)", () => {
    for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
    const now = Math.floor(Date.now() / 1000)
    const own = card({ mine: true, crown: null, reviewer: null })
    // this browser signed "Designated Reviewers" just now; no host states the home's switches yet
    savePattern("hu", "alpha", { pattern: "coordinator", reviewers: true, iat: now - 10, until: now + TERM_MAX })
    expect(rolesShown(own, [own], "hu", now)).toEqual(["crown", "reviewer"])
    // its passkey was removed: the reviewer's button that only that record allowed goes
    const lost = new Map([["alpha", now - 10]])
    expect(rolesShown(own, [own], "hu", now, { lost })).toEqual(["crown"])
    // the hosts' read back wins over this browser's copy and the hosts' statements
    const read = (over: Partial<PatternRecord>): OwnPatterns => ({ found: new Map([["alpha", { state: "in-force", at: 0,
      record: { home: "alpha", pattern: "coordinator", partners: "none", signer: "hu.dion", signer_key: "k", iat: now - 10,
        until: now + TERM_MAX, ...over } }]]), full: [] })
    expect(rolesShown(own, [own], "hu", now, { lost, patterns: read({ pattern: "ad-hoc" }), at: now })).toEqual([])
    const stating = card({ mine: true, crown: null, reviewer: null }, { pattern: "ad-hoc", patternCounts: true, reviewers: false })
    expect(rolesShown(stating, [stating], "hu", now, { lost, patterns: read({ reviewers: "designated" }), at: now }))
      .toEqual(["crown", "reviewer"])
    // the list draws a worn crown by the read too
    const worn = card({ mine: true, crown: { state: "active" }, reviewer: null })
    expect(underSwitches([worn], { anchor: "hu" } as never, now, { patterns: read({ pattern: "ad-hoc" }), at: now })[0]?.roles?.crown)
      .toEqual({ state: "ending" })
    vi.unstubAllGlobals()
  })

  it("follows the Manage page's reading only while it is fresh, then the hosts (RT-6.70 step 11)", () => {
    for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
    const now = Math.floor(Date.now() / 1000)
    // "Designated Reviewers: Yes" signed here 400 s ago; the last reading is older and has no reviewers; the hosts say Yes
    savePattern("hu", "alpha", { pattern: "coordinator", reviewers: true, iat: now - 400, until: now + TERM_MAX })
    const record = (over: Partial<PatternRecord>): OwnPatterns => ({ found: new Map([["alpha", { state: "in-force", at: 0,
      record: { home: "alpha", pattern: "coordinator", partners: "none", signer: "hu.dion", signer_key: "k", iat: now - 1000,
        until: now + TERM_MAX, ...over } }]]), full: [] })
    const stating = card({ mine: true, crown: null, reviewer: null }, { patternCounts: true, reviewers: true })
    const old = record({})
    expect(rolesShown(stating, [stating], "hu", now, { patterns: old, at: now - 400 })).toEqual(["crown", "reviewer"])
    expect(rolesShown(stating, [stating], "hu", now, { patterns: old })).toEqual(["crown", "reviewer"]) // no time: not fresh
    // a fresh reading still wins over the hosts
    expect(rolesShown(stating, [stating], "hu", now, { patterns: old, at: now - 30 })).toEqual(["crown"])
    // the list's crown alike: an old reading of ad-hoc no longer ends a crown in a home the hosts say has a coordinator
    const worn = card({ mine: true, crown: { state: "active" }, reviewer: null }, { patternCounts: true })
    const adHoc = record({ pattern: "ad-hoc" })
    expect(underSwitches([worn], { anchor: "hu" } as never, now, { patterns: adHoc, at: now - 400 })[0]).toBe(worn)
    expect(underSwitches([worn], { anchor: "hu" } as never, now, { patterns: adHoc, at: now - 30 })[0]?.roles?.crown)
      .toEqual({ state: "ending" })
    vi.unstubAllGlobals()
  })

  it("draws a worn crown as ending in the list too where the home has no coordinator", () => {
    const worn = card({ mine: true, crown: { state: "active" }, reviewer: null }, { pattern: "ad-hoc", patternCounts: true })
    expect(underSwitches([worn], null, 100)[0]?.roles?.crown).toEqual({ state: "ending" })
    const plain = card({ mine: true, crown: { state: "active" }, reviewer: null })
    expect(underSwitches([plain], null, 100)[0]).toBe(plain)
  })
})
