import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"

import type { AgentCard } from "../api/types"
import { holderFor, markNow, remember, rolesShown, RoleButton, RowRoles, sentFor, sentMark, underSwitch, underSwitches } from "./RoleMarks"
import { roleText, roleTitle, rowTitle, wantOn } from "./roles"
import { sourceText } from "../sourceText"
import type { ConsoleApi, RoleMark } from "../api/types"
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
    expect(roleTitle("reviewer", { state: "wanted", until: 1 })).toBe(`Waiting, until ${clock(1)}`)
    expect(roleTitle("reviewer", { state: "off", why: "declined", note: "no other agent free" }))
      .toBe("Not assigned: no other agent free")
    expect(roleTitle("crown", { state: "wanted", why: "no_holder" })).toBe("Waiting: no coordinator holds the crown")
    expect(roleTitle("crown", { state: "active" })).toBe("Coordinator")
    expect(roleTitle("reviewer", { state: "off", why: "lapsed", at: 0 })).toBe(`Not assigned: switched off at ${clock(0)}, after the wish`)
    expect(roleTitle("reviewer", { state: "off", why: "lapsed" })).toBe("Not assigned: switched off after the wish")
  })

  const drawn = (role: "crown" | "reviewer", mark: RoleMark | null, holder?: string): string => {
    const own = card({ mine: true, crown: null, reviewer: null, [role]: mark })
    return renderToStaticMarkup(<RoleButton api={{} as ConsoleApi} card={own} role={role} acts holder={holder} onSaid={() => {}} />)
  }
  const css = sourceText("ui/RoleMarks.css").replace(/\/\*[\s\S]*?\*\//g, "")
  /** The declarations of every rule outside an @-block whose selector list names `selector`. */
  const rulesOf = (text: string, selector: string): string => (text.replace(/@[^{]+\{(?:[^{}]*\{[^}]*\})*[^{}]*\}/g, "")
    .match(/[^{}]+\{[^}]*\}/g) ?? []).filter((block) => (block.split("{")[0] ?? "").split(",").some((s) => s.trim() === selector))
    .map((block) => block.split("{")[1] ?? "").join(" ")

  it("words the button by its state, alike for both roles: what a click makes, pending, held, ending", () => {
    const states = [null, { state: "wanted" }, { state: "active" }, { state: "ending" }] as (RoleMark | null)[]
    expect(states.map((m) => roleText("crown", m)))
      .toEqual(["Make coordinator", "Coordinator · pending", "Coordinator", "Coordinator · ending"])
    expect(states.map((m) => roleText("reviewer", m)))
      .toEqual(["Make reviewer", "Reviewer · pending", "Reviewer", "Reviewer · ending"])
    expect(roleText("crown", { state: "off", why: "expired" })).toBe("Make coordinator")
    // the button shows those words, so they are its accessible name and say its state: no `aria-pressed` beside them
    expect(drawn("crown", null)).toMatch(/<\/span> Make coordinator<\/button>$/)
    expect(drawn("reviewer", { state: "wanted" })).toMatch(/<\/span> Reviewer · pending<\/button>$/)
    expect(drawn("reviewer", { state: "active" })).toMatch(/<\/span> Reviewer<\/button>$/)
    expect(drawn("crown", { state: "ending" })).toMatch(/<\/span> Coordinator · ending<\/button>$/)
    for (const state of ["wanted", "active", "ending"] as const) expect(drawn("crown", { state })).not.toContain("aria-pressed")
    expect(drawn("crown", null)).not.toContain("aria-pressed")
    expect(drawn("crown", null)).not.toContain("aria-label")
  })

  it("draws a pending role with the slow pulse and an outline symbol, never dim", () => {
    expect(css).not.toContain("opacity")
    for (const selector of [".role-mark--wanted", ".role-mark--ending", ".role-button--wanted", ".role-button--ending"]) {
      expect(rulesOf(css, selector), selector).toMatch(/animation: role-pulse 2\.4s ease-in-out infinite/)
    }
    expect(drawn("crown", { state: "wanted" })).toMatch(/class="role-button role-button--wanted".*role-mark--wanted.*fill="none"/)
    expect(drawn("crown", { state: "ending" })).toMatch(/role-mark--ending.*fill="currentColor"/)
    expect(drawn("crown", null)).toMatch(/role-mark--off.*fill="none"/)
    expect(drawn("crown", { state: "active" })).toMatch(/role-mark--active.*fill="currentColor"/)
    // inside a button the button pulses, not its symbol
    expect(rulesOf(css, ".role-button .role-mark")).toMatch(/animation: none/)
    // held is filled, what can be assigned an outline
    expect(rulesOf(css, ".role-button--active")).toMatch(/background: var\(--accent\)/)
    expect(rulesOf(css, ".role-button--off")).not.toMatch(/background/)
    const row = renderToStaticMarkup(<RowRoles card={card({ mine: false, crown: { state: "wanted" }, reviewer: null })} />)
    expect(row).toMatch(/role-mark--wanted.*fill="none"/)
  })

  it("keeps a steady ring instead of the pulse under prefers-reduced-motion", () => {
    const reduced = /@media \(prefers-reduced-motion: reduce\) \{((?:[^{}]*\{[^}]*\})*)/.exec(css)?.[1] ?? ""
    for (const selector of [".role-mark--wanted", ".role-mark--ending", ".role-button--wanted", ".role-button--ending"]) {
      const rule = rulesOf(reduced, selector)
      expect(rule, selector).toMatch(/animation: none/)
      expect(rule, selector).toMatch(/box-shadow: 0 0 0 2px var\(--accent\)/)
    }
  })

  it("says in the tooltip what a click does, whom a wish waits for and until when", () => {
    const on = { agent: "6fiy", home: "~ai-agent-bus-dev", holder: "42aq", click: true }
    const until = 1_800_000_000_000
    expect(roleTitle("crown", null, on)).toBe("Click: 6fiy becomes coordinator when 42aq hands over")
    expect(roleTitle("reviewer", null, on)).toBe("Click: 6fiy becomes reviewer when 42aq assigns it")
    expect(roleTitle("reviewer", null, { ...on, holder: undefined })).toBe("Click: 6fiy becomes reviewer") // its host takes it
    expect(roleTitle("crown", null, { ...on, click: false })).toBe("Coordinator")
    expect(roleTitle("crown", { state: "wanted", until }, on)).toBe(`Waiting for 42aq to hand over, until ${clock(until)}. Click to cancel`)
    expect(roleTitle("reviewer", { state: "wanted", until }, on)).toBe(`Waiting for 42aq to assign it, until ${clock(until)}. Click to cancel`)
    expect(roleTitle("reviewer", { state: "wanted", until }, { ...on, holder: undefined }))
      .toBe(`Waiting, until ${clock(until)}. Click to cancel`)
    expect(roleTitle("crown", { state: "wanted", until, why: "no_holder" }, on))
      .toBe(`Waiting: no coordinator holds the crown, until ${clock(until)}. Click to cancel`)
    expect(roleTitle("reviewer", { state: "wanted", until, why: "agent_idle" }, on))
      .toBe(`Waiting: agent is idle, until ${clock(until)}. Click to cancel`)
    // listed by the coordinator and not yet echoed by its host, or the other way round: no end, nobody named
    expect(roleTitle("reviewer", { state: "wanted" }, on)).toBe("Waiting. Click to cancel")
    expect(roleTitle("crown", { state: "active" }, on)).toBe("Coordinator of ~ai-agent-bus-dev. Click to end the role")
    expect(roleTitle("reviewer", { state: "active" }, on)).toBe("Reviewer in ~ai-agent-bus-dev. Click to end the role")
    expect(roleTitle("reviewer", { state: "active", why: "declined", note: "busy" }, on))
      .toBe("Reviewer in ~ai-agent-bus-dev · not ended: busy. Click to end the role")
    // an ending role: a click keeps it (the wish goes again), and says so only where the button takes one
    expect(roleTitle("crown", { state: "ending" }, on)).toBe("Hands over to the next agent. Click to ask to keep it")
    expect(roleTitle("crown", { state: "ending", until }, on)).toBe(`Hands over to the next agent, until ${clock(until)}. Click to ask to keep it`)
    expect(roleTitle("reviewer", { state: "ending", until }, on)).toBe(`Finishes the review in hand, until ${clock(until)}. Click to ask to keep it`)
    expect(roleTitle("reviewer", { state: "ending", until }, { ...on, click: false })).toBe(`Finishes the review in hand, until ${clock(until)}`)
    // "Designated Coordinator: No": nobody takes the crown over, and the button takes no click
    const switched = { state: "ending" as const, why: "no_coordinator" }
    expect(roleTitle("crown", switched, { ...on, holder: undefined, click: false })).toBe("Ends: this home has no coordinator")
    expect(rowTitle("crown", switched, "~alpha")).toBe("Coordinator · ending: Ends: this home has no coordinator")
    expect(roleTitle("crown", { state: "off", why: "expired" }, on)).toBe("Not assigned: expired")
  })

  it("says which agent must be updated first while the coordinator's host is too old to carry the wish out", () => {
    const until = 1_800_000_000_000
    const old = { state: "wanted" as const, until, why: "holder_old", holder: "42aq", needs: "0.134.0" }
    const on = { agent: "6fiy", home: "~ai-agent-bus-dev", holder: "42aq", click: true }
    for (const role of ["crown", "reviewer"] as const) {
      expect(roleTitle(role, old, on)).toBe("42aq must be updated to 0.134.0 first. Click to cancel")
      expect(roleText(role, old)).toMatch(/ · pending$/)      // it still waits, and a click still takes it back
      expect(wantOn(old)).toBe(false)
    }
    // the page's own name for that agent goes first (an alias), the card's else; beside a name only the card's
    expect(roleTitle("crown", old, { ...on, holder: "anna's 42aq" })).toBe("anna's 42aq must be updated to 0.134.0 first. Click to cancel")
    expect(roleTitle("crown", old, { ...on, holder: undefined })).toBe("42aq must be updated to 0.134.0 first. Click to cancel")
    expect(rowTitle("reviewer", old, "~alpha")).toBe("Reviewer · pending: 42aq must be updated to 0.134.0 first")
    expect(drawn("reviewer", old, "42aq")).toContain(`title="42aq must be updated to 0.134.0 first. Click to cancel"`)
    // a card that names no agent or no release claims nothing: the plain waiting words
    const plain = `Waiting for 42aq to hand over, until ${clock(until)}. Click to cancel`
    expect(roleTitle("crown", { ...old, needs: undefined }, on)).toBe(plain)
    expect(roleTitle("crown", { ...old, holder: undefined }, { ...on, holder: undefined }))
      .toBe(`Waiting, until ${clock(until)}. Click to cancel`)
    // an older console server never says it: its plain mark reads as before
    expect(roleTitle("crown", { state: "wanted", until }, on)).toBe(plain)
  })

  it("puts that tooltip on the button, with the card's names", () => {
    const until = Date.now() + 3_600_000
    expect(drawn("crown", null, "42aq")).toContain(`title="Click: a becomes coordinator when 42aq hands over"`)
    expect(drawn("crown", { state: "wanted", until }, "42aq"))
      .toContain(`title="Waiting for 42aq to hand over, until ${clock(until)}. Click to cancel"`)
    expect(drawn("crown", { state: "active" })).toContain(`title="Coordinator of ~alpha. Click to end the role"`)
  })

  it("names as the one a wish waits for the home's coordinator, another agent than the card's, by its shown name", () => {
    const own = card({ mine: true, crown: null, reviewer: null })
    const holder = card(undefined, { name: "h", displayName: "42aq", crown: true })
    const elsewhere = card(undefined, { name: "e", home: "~beta", crown: true })
    expect(holderFor(own, [own, elsewhere, holder], true)).toBe("42aq")
    expect(holderFor(own, [own, elsewhere], true)).toBeUndefined()
    expect(holderFor(own, [own, holder], false)).toBeUndefined()          // no coordinator: the crown takes no wish
    expect(holderFor(holder, [own, holder], true)).toBeUndefined()        // the card's own agent is no other
  })

  it("names the role on a symbol beside a name, which has no words, and offers no click there", () => {
    const until = 1_800_000_000_000
    expect(rowTitle("crown", { state: "wanted", until }, "~alpha")).toBe(`Coordinator · pending: Waiting, until ${clock(until)}`)
    expect(rowTitle("reviewer", { state: "ending", until }, "~alpha"))
      .toBe(`Reviewer · ending: Finishes the review in hand, until ${clock(until)}`)
    expect(rowTitle("reviewer", { state: "active" }, "~alpha")).toBe("Reviewer in ~alpha")
    expect(rowTitle("crown", { state: "off", why: "expired" }, "~alpha")).toBe("Not assigned: expired")
    const row = renderToStaticMarkup(<RowRoles card={card({ mine: false, crown: { state: "active" }, reviewer: null })} />)
    expect(row).toContain(`role="img" aria-label="Coordinator of ~alpha" title="Coordinator of ~alpha"`)
  })

  it("wishes the end of a lit or pending symbol, the role else", () => {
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
    expect(underSwitch("crown", worn, false).roles?.crown).toEqual({ state: "ending", why: "no_coordinator" })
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
      .toEqual({ state: "ending", why: "no_coordinator" })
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
      .toEqual({ state: "ending", why: "no_coordinator" })
    vi.unstubAllGlobals()
  })

  it("draws a worn crown as ending in the list too where the home has no coordinator", () => {
    const worn = card({ mine: true, crown: { state: "active" }, reviewer: null }, { pattern: "ad-hoc", patternCounts: true })
    expect(underSwitches([worn], null, 100)[0]?.roles?.crown).toEqual({ state: "ending", why: "no_coordinator" })
    const plain = card({ mine: true, crown: { state: "active" }, reviewer: null })
    expect(underSwitches([plain], null, 100)[0]).toBe(plain)
  })
})
