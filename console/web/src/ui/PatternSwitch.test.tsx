import { beforeEach, describe, expect, it, vi } from "vitest"
import type { Found, OwnPatterns, PatternRecord } from "../trust/ownSettings"
import { isValidElement, type ReactElement, type ReactNode } from "react"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...await orig<object>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { NO_RIGHT_TIP } from "./useMyAgents"
import { KeysRefused, type AgentCard, type ConsoleApi, type KeysView, type Operator, type TrustSend } from "../api/types"
import { loads, parse, TERM_MAX, unb64u } from "../trust/signedobj"
import { loadPattern, onPatterns, savePattern, type SavedPattern } from "../trust/patternStore"
import { forget, leave, pageGlobals, render, listing } from "./hookTestHelper"
import { CLICK_AGAIN } from "./signRun"
import { olderHosts, patternNow, patternStated, PatternSwitch, Renew, reviewersNow, signPattern, tooOld, type PatternBy } from "./PatternSwitch"

const card = (over: Partial<AgentCard>): AgentCard =>
  ({ name: "a", displayName: "agent-a", home: "alpha", state: "idle", version: "0.134.0", pattern: null, ...over }) as AgentCard
const VIEW = { rp_id: "console.example", keys: [{ credential_id: "b2xk" }], removed: [] } as unknown as KeysView

type Node = ReactElement<{ children?: ReactNode; tasks?: ReactNode } & Record<string, unknown>>
function all(node: ReactNode): Node[] {
  if (Array.isArray(node)) return node.flatMap(all)
  if (!isValidElement(node)) return []
  const el = node as Node
  if (typeof el.type === "function") return [el, ...all((el.type as (p: unknown) => ReactNode)(el.props))]
  return [el, ...all(el.props.children)]
}
const text = (node: ReactNode): string => Array.isArray(node) ? node.map(text).join("")
  : typeof node === "string" ? node : isValidElement(node) ? all(node).slice(0, 1).map((e) =>
    text(typeof e.type === "function" ? (e.type as (p: unknown) => ReactNode)(e.props) : e.props.children)).join("") : ""

function page(cards: AgentCard[] = [], sent: TrustSend[] = [], own?: OwnPatterns, view: KeysView | null = VIEW,
  reread: () => Promise<OwnPatterns | undefined> = async () => own, noRight?: boolean, fresh?: PatternBy["fresh"],
  me?: () => Promise<Operator>, lost?: PatternBy["lost"]) {
  const by: PatternBy = { api: { ...listing("b2xk"), trustSend: async (b: TrustSend) => { sent.push(b) }, me } as unknown as ConsoleApi, anchor: "hu-dion", view, cards, own, reread,
    ...(fresh ? { fresh } : {}), ...(lost ? { lost } : {}) }
  const tree = () => all(render(() => PatternSwitch({ home: "alpha", by, tasks: <span id="tasks">Accept tasks from</span>, noRight })))
  const button = (label: string) => tree().find((e) => e.type === "button" && text(e.props.children).includes(label))
  const option = (group: string, word: string) => all(tree().find((e) => e.props["aria-label"] === `${group} of alpha`)?.props.children)
    .find((e) => e.type === "button" && text(e.props.children) === word)
  return {
    by,
    button, all: tree,
    pressed: (group: string, word: string) => option(group, word)?.props["aria-pressed"],
    hinted: (group: string, word: string) => option(group, word)?.props.className === "approvals-level--unset",
    renew: () => tree().find((e) => e.props["aria-label"] === "Renew"),
    click: (label: string) => { (button(label)?.props.onClick as () => void)() },
    pick: (group: "Coordinator" | "Reviewers", word: "Yes" | "No") => { (option(group, word)?.props.onClick as () => void)() },
    tasks: () => tree().some((e) => e.props.id === "tasks"),
    shown: () => tree().map((e) => typeof e.props.children === "string" ? e.props.children : text(e.props.children)).join("|"),
  }
}

const record = (over: Partial<PatternRecord> = {}): PatternRecord => ({ home: "alpha", pattern: "ad-hoc", partners: "none",
  signer: "hu.dion", signer_key: "k", iat: 1000, until: 1000 + TERM_MAX, ...over })
/** The own record as read back from the bus, in force. */
const ownOf = (over: Partial<PatternRecord> = {}): OwnPatterns =>
  ({ found: new Map([["alpha", { state: "in-force", record: record(over), at: 0 }]]), full: [] })
const fresh = Math.floor(Date.now() / 1000)

beforeEach(() => {
  forget()
  for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
})

describe("the switches Designated Coordinator and Designated Reviewers of a home (ADR-026 point 3, #807)", () => {
  it("counts a host before 0.134.0, or one that states no release, as too old", () => {
    expect(["0.133.9", "0.99.0", ""].map(tooOld)).toEqual([true, true, true])
    expect(["0.134.0", "0.134.1", "1.0.0", "v0.135.0"].map(tooOld)).toEqual([false, false, false, false])
    const cards = [card({ version: "0.133.0" }), card({ name: "b" }), card({ name: "c", version: "0.1.0", state: "offline" }),
      card({ name: "d", version: "0.1.0", home: "beta" })]
    expect(olderHosts(cards, "alpha").map((c) => c.name)).toEqual(["a"])
  })

  it("counts what this browser signed for 5 minutes, then what the owner's agents on current hosts state", () => {
    const mine = { pattern: "coordinator" as const, iat: 1000, until: 1000 + TERM_MAX }
    const adHoc = { pattern: "ad-hoc" as const, iat: 1000, until: 1000 + TERM_MAX }
    const now = (saved: typeof mine | typeof adHoc | null, cards: AgentCard[], at = 1300) => patternNow(saved, cards, "alpha", at)
    const says = card({ pattern: "ad-hoc", patternCounts: true }), silent = card({ patternCounts: true })
    expect(now(mine, [says], 1299)).toBe("coordinator")
    expect(now(mine, [says])).toBe("ad-hoc")
    expect(now(adHoc, [silent], 1299)).toBe("ad-hoc")
    expect(now(adHoc, [silent])).toBe("coordinator")
    // none that could tell runs: an older host, one offline
    for (const c of [card({ patternCounts: true, version: "0.133.0" }), card({ patternCounts: true, state: "offline" })]) {
      expect(now(adHoc, [c])).toBe("ad-hoc")
    }
    expect(now(adHoc, [], 1000 + TERM_MAX)).toBe("coordinator")
    expect(now(null, [says])).toBe("ad-hoc")
    expect(now(null, [])).toBe("coordinator")
  })

  it("keeps the remembered entry while only a member's agent runs, which can state no pattern", () => {
    const saved = { pattern: "ad-hoc" as const, iat: 1000, until: 1000 + TERM_MAX }
    const member = card({ for: "bob", version: "0.134.0", pattern: null, patternCounts: false })
    expect(patternNow(saved, [member], "alpha", 1600)).toBe("ad-hoc")
    expect(patternNow(saved, [member, card({ patternCounts: true })], "alpha", 1600)).toBe("coordinator")
  })

  it("keeps \"Accept tasks from\" with a coordinator only, and offers the save only once switched", () => {
    const p = page([card({ version: "0.133.0" }), card({ name: "b", displayName: "agent-b", patternCounts: true, reviewers: false })])
    expect(p.tasks()).toBe(true)
    expect(p.button("Save with passkey")).toBeUndefined()
    expect(p.shown()).not.toContain("0.133.0")
    p.pick("Coordinator", "No")
    expect(p.tasks()).toBe(false)
    expect(p.button("Save with passkey")).toBeDefined()
    expect(p.shown()).toContain("until ")
    expect(p.shown()).toContain("agent-a")
    expect(p.shown()).toContain("0.133.0")
    p.pick("Coordinator", "Yes")
    expect(p.tasks()).toBe(true)
    expect(p.button("Save with passkey")).toBeUndefined()
  })

  it("signs an ad-hoc record of 90 days with the passkey, sends it to the home and keeps it", async () => {
    const sent: TrustSend[] = []
    const p = page([], sent)
    p.pick("Coordinator", "No")
    p.pick("Reviewers", "No")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(loadPattern("hu-dion", "alpha")).not.toBeNull() })
    expect(sent.map((s) => s.home)).toEqual(["alpha"])
    const env = loads(new TextEncoder().encode(sent[0]?.envelope)) as { object: string }
    const [kind, obj] = parse(unb64u(env.object))
    expect(kind).toBe("pattern")
    expect(obj).toMatchObject({ signer: "hu-dion", home: "alpha", pattern: "ad-hoc", partners: "none" })
    expect(Number(obj.until) - Number(obj.iat)).toBe(TERM_MAX)
    await vi.waitFor(() => { expect(p.button("Save with passkey")).toBeUndefined() })
    expect(p.tasks()).toBe(false)
  })

  it("sends nothing for a person without a passkey", async () => {
    const sent: TrustSend[] = []
    const p = page([], sent, undefined, { rp_id: "", keys: [], removed: [] } as unknown as KeysView)
    p.pick("Coordinator", "No")
    p.pick("Reviewers", "No")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(p.button("Save with passkey")?.props.disabled).toBe(false) })
    expect(sent).toEqual([])
    expect(loadPattern("hu-dion", "alpha")).toBeNull()
  })

  it("renews a standing \"No coordinator\" with one click, its end date the tooltip", async () => {
    const sent: TrustSend[] = []
    const p = page([card({ pattern: "ad-hoc", patternCounts: true, reviewers: false })], sent, ownOf({ iat: fresh - 10, until: fresh + 600 }))
    expect(String(p.renew()?.props.title)).toMatch(/^until /)
    expect(p.button("Save with passkey")).toBeUndefined()
    ;(p.renew()?.props.onClick as () => void)()
    await vi.waitFor(() => { expect(loadPattern("hu-dion", "alpha")).not.toBeNull() })
    const env = loads(new TextEncoder().encode(sent[0]?.envelope)) as { object: string }
    const obj = parse(unb64u(env.object))[1]
    expect(obj).toMatchObject({ pattern: "ad-hoc" })
    expect(Number(obj.until) - Number(obj.iat)).toBe(TERM_MAX)
    await vi.waitFor(() => { expect(p.renew()?.props.disabled).toBe(false) })
    expect(String(p.renew()?.props.title)).toMatch(/^until \d{1,2} [A-Z][a-z]{2} \d{4}$/)
    // switched and not yet saved: the save button's turn, no second way
    p.pick("Coordinator", "Yes")
    expect(p.renew()).toBeUndefined()
  })

  it("takes Renew and Sign away once a switch is changed, and gives the save its turn (#1768)", () => {
    const at = fresh - 10
    savePattern("hu-dion", "alpha", { pattern: "ad-hoc", iat: at, until: fresh + 600 })
    const lost = new Map([["alpha", at]])
    const p = page([card({ pattern: "ad-hoc", patternCounts: true, reviewers: false })], [],
      ownOf({ pattern: "ad-hoc", iat: fresh - 10, until: fresh + 600 }), VIEW, undefined, undefined, undefined, undefined, lost)
    const sign = () => p.all().find((e) => e.type === "button" && String(e.props["aria-label"] ?? "").startsWith("Sign:"))
    expect(p.renew()).toBeDefined() // the standing record, with its term
    expect(sign()).toBeDefined() // the ended record whose key was removed
    p.pick("Reviewers", "Yes") // a change is picked: switched — the term stays, so Renew hides for the change alone
    expect(p.renew()).toBeUndefined()
    expect(sign()).toBeUndefined()
    expect(p.button("Save with passkey")).toBeDefined()
  })

  it("says only \"Renew\" where the record it renews has no end in force (RT-6.70)", () => {
    // through the switch every record Renew is shown for has an end in force (`readPattern`, `term`): its own words
    const title = (saved: SavedPattern | null, read?: SavedPattern | null): unknown =>
      Renew({ saved, read, busy: false, off: false, onRenew: () => undefined }).props.title
    const later = fresh + TERM_MAX
    const past = { iat: fresh - TERM_MAX - 20, until: fresh - 10 }
    // neither "No coordinator" nor "Designated Reviewers": no end applies
    expect(title({ pattern: "coordinator", iat: fresh - 10, until: later })).toBe("Renew")
    expect(title(null, { pattern: "coordinator", iat: fresh - 10, until: later })).toBe("Renew")
    expect(title(null, null)).toBe("Renew")
    // either, with its end passed
    expect(title({ pattern: "ad-hoc", ...past })).toBe("Renew")
    expect(title(null, { pattern: "coordinator", reviewers: true, ...past })).toBe("Renew")
    // the read wins over this browser's copy: an ended read with a live copy says only Renew
    expect(title({ pattern: "ad-hoc", iat: fresh - 10, until: later }, { pattern: "ad-hoc", ...past })).toBe("Renew")
    // and with its end ahead, the end
    expect(String(title({ pattern: "ad-hoc", iat: fresh - 10, until: later }))).toMatch(/^until /)
    expect(String(title(null, { pattern: "coordinator", reviewers: true, iat: fresh - 10, until: later }))).toMatch(/^until /)
  })

  it("signs \"Designated Reviewers: Yes\" into the record and leaves the key out for No (RT-6.70)", async () => {
    const sent: TrustSend[] = []
    const p = page([], sent)
    const record = (at: number): object => {
      const env = loads(new TextEncoder().encode(sent[at]?.envelope)) as { object: string }
      return parse(unb64u(env.object))[1]
    }
    p.pick("Coordinator", "Yes")
    p.pick("Reviewers", "Yes")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(loadPattern("hu-dion", "alpha")?.reviewers).toBe(true) })
    expect(record(0)).toMatchObject({ pattern: "coordinator", reviewers: "designated" })
    await vi.waitFor(() => { expect(p.button("Save with passkey")).toBeUndefined() })
    p.pick("Reviewers", "No")
    expect(p.button("Save with passkey")?.props.disabled).toBe(true) // nothing read back: this browser's copy is no value
    p.pick("Coordinator", "Yes")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(sent).toHaveLength(2) })
    expect(record(1)).not.toHaveProperty("reviewers")
  })

  it("takes Reviewers from the hosts, Yes winning, and knows nothing where none states it", () => {
    const says = (reviewers: boolean | null, over: Partial<AgentCard> = {}) => card({ reviewers, patternCounts: true, ...over })
    const saved = { pattern: "coordinator" as const, iat: 1000, until: 1000 + TERM_MAX, reviewers: true }
    const now = (cards: AgentCard[], at = 1600) => reviewersNow(saved, cards, "alpha", at)
    expect(now([says(false), says(true, { name: "b" })])).toBe(true)
    expect(now([says(false)])).toBe(false)
    expect(now([says(false)], 1100)).toBe(true) // just signed
    for (const none of [[], [says(null)], [says(true, { state: "offline" })], [says(true, { version: "0.133.0" })],
      [says(true, { patternCounts: false })], [says(true, { home: "beta" })]]) expect(now(none)).toBeNull()
  })

  it("presses neither button while unknown and signs only once both switches are chosen", () => {
    const sent: TrustSend[] = []
    const p = page([], sent)
    expect([p.pressed("Reviewers", "Yes"), p.pressed("Reviewers", "No")]).toEqual([false, false])
    p.pick("Coordinator", "No")
    expect(p.button("Save with passkey")?.props.disabled).toBe(true)
    p.click("Save with passkey")
    expect(sent).toEqual([])
    p.pick("Reviewers", "No")
    expect(p.button("Save with passkey")?.props.disabled).toBe(false)
  })

  it("signs no coordinator value nobody said: it is unpressed and must be chosen too", () => {
    const sent: TrustSend[] = []
    const p = page([], sent)
    expect([p.pressed("Coordinator", "Yes"), p.pressed("Coordinator", "No")]).toEqual([false, false])
    expect(p.tasks()).toBe(true)
    p.pick("Reviewers", "Yes")
    expect(p.button("Save with passkey")?.props.disabled).toBe(true)
    p.click("Save with passkey")
    expect(sent).toEqual([])
    p.pick("Coordinator", "Yes")
    expect(p.button("Save with passkey")?.props.disabled).toBe(false)
  })

  it("renews with the reviewers as they stand", async () => {
    const sent: TrustSend[] = []
    const p = page([], sent, ownOf({ iat: fresh - 10, until: fresh + 600, reviewers: "designated" }))
    ;(p.renew()?.props.onClick as () => void)()
    await vi.waitFor(() => { expect(sent).toHaveLength(1) })
    const env = loads(new TextEncoder().encode(sent[0]?.envelope)) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ pattern: "ad-hoc", reviewers: "designated" })
  })

  it("reads the own record back: its values count, also in a second browser; none or ended is Yes and No", () => {
    const record = (over: Partial<PatternRecord> = {}): PatternRecord => ({ home: "alpha", pattern: "ad-hoc", partners: "none",
      reviewers: "designated", signer: "hu.dion", signer_key: "k", iat: 1000, until: 1000 + TERM_MAX, ...over })
    const own = (found: Found<PatternRecord> | null): OwnPatterns => ({ found: new Map(found ? [["alpha", found]] : []), full: [] })
    const hosts = [card({ pattern: "ad-hoc", patternCounts: true, reviewers: true })]
    const at = (o: OwnPatterns | undefined, saved: SavedPattern | null = null, now = 1600) =>
      [patternStated(saved, hosts, "~alpha", now, o), reviewersNow(saved, hosts, "~alpha", now, o)]
    expect(at(own({ state: "in-force", record: record({ pattern: "coordinator" }), at: 0 }))).toEqual(["coordinator", true])
    for (const found of [null, { state: "ended" as const, record: record(), at: 0 }]) expect(at(own(found))).toEqual(["coordinator", false])
    // cannot tell: the hosts' word, as before
    for (const o of [undefined, own({ state: "unknown" }), own({ state: "doubt", why: "suspended", iat: 5 })]) {
      expect(at(o)).toEqual(["ad-hoc", true])
    }
    const just: SavedPattern = { pattern: "coordinator", iat: 1500, until: 1500 + TERM_MAX }
    expect(at(own({ state: "in-force", record: record(), at: 0 }), just)).toEqual(["coordinator", false])
    expect(at(own({ state: "in-force", record: record(), at: 0 }), just, 2000)).toEqual(["ad-hoc", true])
  })

  it("numbers the next record above the one read back", async () => {
    const sent: TrustSend[] = []
    const ahead = Math.floor(Date.now() / 1000) + 30
    const record: PatternRecord = { home: "alpha", pattern: "coordinator", partners: "none", signer: "hu.dion", signer_key: "k",
      iat: ahead, until: ahead + TERM_MAX }
    const p = page([], sent, { found: new Map([["alpha", { state: "in-force", record, at: 0 }]]), full: [] })
    expect([p.pressed("Coordinator", "Yes"), p.pressed("Reviewers", "No")]).toEqual([true, true])
    p.pick("Reviewers", "Yes")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(sent).toHaveLength(1) })
    const env = loads(new TextEncoder().encode(sent[0]?.envelope)) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ iat: ahead + 1 })
  })

  it("signs no switch nobody picked from a guess: the hosts' word or an older copy here is a hint, outlined (RT-6.70)", () => {
    savePattern("hu-dion", "alpha", { pattern: "ad-hoc", iat: fresh - 80 * 86400, until: fresh + 10 * 86400 })
    const sent: TrustSend[] = []
    const p = page([card({ pattern: "ad-hoc", patternCounts: true, reviewers: false })], sent)
    expect([p.pressed("Coordinator", "No"), p.hinted("Coordinator", "No"), p.hinted("Reviewers", "No")]).toEqual([false, true, true])
    expect(p.renew()).toBeUndefined()
    p.pick("Reviewers", "Yes")
    expect(p.button("Save with passkey")?.props.disabled).toBe(true)
    p.click("Save with passkey")
    expect(sent).toEqual([])
    p.pick("Coordinator", "No")
    expect(p.button("Save with passkey")?.props.disabled).toBe(false)
  })

  it("gives each switch its own hint: picking one clears only its own outline (RT-6.70)", () => {
    savePattern("hu-dion", "alpha", { pattern: "ad-hoc", iat: fresh - 80 * 86400, until: fresh + 10 * 86400 })
    const p = page([card({ pattern: "ad-hoc", patternCounts: true, reviewers: false })], [])
    expect([p.hinted("Coordinator", "No"), p.hinted("Reviewers", "No")]).toEqual([true, true])
    p.pick("Reviewers", "Yes")
    expect([p.hinted("Coordinator", "No"), p.hinted("Reviewers", "Yes"), p.pressed("Reviewers", "Yes")]).toEqual([true, false, true])
  })

  it("reads the own record again after the gesture and sends nothing where it changed (RT-6.70)", async () => {
    const { sign } = await import("../trust/passkey")
    const order: string[] = []
    vi.mocked(sign).mockImplementationOnce(async () => {
      order.push("gesture")
      return { authenticator_data: "AA", client_data_json: "AA", signature: "AA" } as never
    })
    const shown = ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600 })
    const moved = ownOf({ pattern: "ad-hoc", iat: fresh - 5, until: fresh + 600 })
    const sent: TrustSend[] = []
    const p = page([], sent, shown, VIEW, async () => { order.push("read"); return moved })
    expect(p.pressed("Coordinator", "Yes")).toBe(true)
    p.pick("Reviewers", "Yes")
    expect(order).toEqual([])
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(p.shown()).toContain("Changed meanwhile") })
    expect(order).toEqual(["gesture", "read"])
    expect(sent).toEqual([])
    expect(loadPattern("hu-dion", "alpha")).toBeNull()
  })

  it("sends nothing where the second read fails or cannot tell (RT-6.70)", async () => {
    const shown = ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600 })
    for (const second of [async () => { throw new Error("503") }, async () => undefined]) {
      forget()
      for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
      const sent: TrustSend[] = []
      const p = page([], sent, shown, VIEW, second)
      p.pick("Reviewers", "Yes")
      p.click("Save with passkey")
      await vi.waitFor(() => { expect(p.shown()).toContain("Not sent: could not read the current setting.") })
      expect(sent).toEqual([])
    }
  })

  it("sends what both switches were picked to where the page had read nothing before: nothing to compare", async () => {
    const sent: TrustSend[] = []
    const p = page([], sent, undefined, VIEW, async () => ownOf({ iat: fresh - 5 }))
    p.pick("Coordinator", "Yes")
    p.pick("Reviewers", "No")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(sent).toHaveLength(1) })
  })

  it("checks the number also when both switches were picked: a newer record sends nothing (RT-6.70)", async () => {
    const shown = ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600 })
    for (const [second, sends] of [[fresh - 5, false], [fresh - 10, true]] as const) {
      forget()
      for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
      const sent: TrustSend[] = []
      const p = page([], sent, shown, VIEW, async () => ownOf({ pattern: "coordinator", iat: second, until: fresh + 600 }))
      p.pick("Coordinator", "No")
      p.pick("Reviewers", "Yes")
      p.click("Save with passkey")
      if (sends) await vi.waitFor(() => { expect(sent).toHaveLength(1) })
      else {
        await vi.waitFor(() => { expect(p.shown()).toContain("Changed meanwhile") })
        expect(sent).toEqual([])
      }
    }
  })

  it("checks the number also where the own state is in doubt and both switches were picked (RT-6.70)", async () => {
    const doubt: OwnPatterns = { found: new Map([["alpha", { state: "doubt", why: "suspended", iat: fresh - 10 }]]), full: [] }
    for (const [second, sends] of [[ownOf({ iat: fresh - 5 }), false], [doubt, true]] as const) {
      forget()
      for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
      const sent: TrustSend[] = []
      const p = page([], sent, doubt, VIEW, async () => second)
      p.pick("Coordinator", "No")
      p.pick("Reviewers", "Yes")
      p.click("Save with passkey")
      if (sends) await vi.waitFor(() => { expect(sent).toHaveLength(1) })
      else {
        await vi.waitFor(() => { expect(p.shown()).toContain("Changed meanwhile") })
        expect(sent).toEqual([])
      }
    }
  })

  it("shows the way to the login where the session ended between the gesture and the send", async () => {
    const { SignedOutError } = await import("../api/http")
    const shown = ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600 })
    for (const [second, send] of [[async () => { throw new SignedOutError() }, async () => {}],
      [async () => shown, async () => { throw new SignedOutError() }]] as const) {
      forget()
      for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
      const p = page([], [], shown, VIEW, second)
      ;(p.by.api as { trustSend: unknown }).trustSend = send
      p.pick("Reviewers", "Yes")
      p.click("Save with passkey")
      await vi.waitFor(() => { expect(p.shown()).toContain("Your console session ended: the page goes to the login. Nothing was sent.") })
      expect(p.shown()).toContain("Sign in again")
    }
  })

  it("shows the refusal's own login link where the send is refused", async () => {
    const { TrustRefused } = await import("../api/types")
    const p = page([], [], ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600 }), VIEW)
    ;(p.by.api as { trustSend: unknown }).trustSend = async () => { throw new TrustRefused("login_stale", 403, "/login?fresh=1") }
    p.pick("Reviewers", "Yes")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(p.shown()).toContain("Your login is older than 10 minutes: sign in again, then send.") })
    expect(p.shown()).toContain("Sign in again")
    expect(p.all().find((e) => e.type === "a")?.props.href).toBe("/login?fresh=1")
  })

  it("saves a second time in the same page before the next poll: the own copy is the number in force (RT-6.70)", async () => {
    const sent: TrustSend[] = []
    const box: { own?: OwnPatterns } = { own: ownOf({ iat: fresh - 1000, until: fresh + 5000, pattern: "coordinator" }) }
    const p = page([], sent, box.own, VIEW, async () => box.own)
    p.pick("Reviewers", "Yes")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(sent).toHaveLength(1) })
    const kept = loadPattern("hu-dion", "alpha")!
    box.own = ownOf({ iat: kept.iat, until: kept.until, pattern: kept.pattern, reviewers: "designated" } as never)
    p.pick("Reviewers", "No")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(sent).toHaveLength(2) })
    expect(p.shown()).not.toContain("Changed meanwhile")
  })

  it("compares the number in force at the click only with the bus's: equal sends, smaller is unread, larger moved (RT-6.70)", async () => {
    const bus = ownOf({ pattern: "coordinator", iat: fresh - 50, until: fresh + 600 })
    for (const [second, shown] of [[fresh - 40, ""], [fresh - 50, "Not sent: could not read the current setting."],
      [fresh - 30, "Changed meanwhile"]] as const) {
      forget()
      for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
      savePattern("hu-dion", "alpha", { pattern: "coordinator", iat: fresh - 40, until: fresh + TERM_MAX })
      const sent: TrustSend[] = []
      const p = page([], sent, bus, VIEW, async () => ownOf({ pattern: "coordinator", iat: second, until: fresh + 600 }))
      p.pick("Reviewers", "Yes")
      p.click("Save with passkey")
      if (shown === "") await vi.waitFor(() => { expect(sent).toHaveLength(1) })
      else {
        await vi.waitFor(() => { expect(p.shown()).toContain(shown) })
        expect(sent).toEqual([])
      }
    }
  })

  it("reads what stands and its number at one moment: at the 5-minute mark no \"Changed meanwhile\" comes (RT-6.70)", async () => {
    const signed = fresh - 299                    // this browser's record, one second before it stops counting first
    savePattern("hu-dion", "alpha", { pattern: "coordinator", iat: signed, until: fresh + TERM_MAX })
    const sent: TrustSend[] = []
    const p = page([], sent, ownOf({ pattern: "coordinator", iat: fresh - 1000, until: fresh + 5000 }), VIEW,
      async () => ownOf({ pattern: "coordinator", iat: signed, until: fresh + 5000 }))
    p.pick("Reviewers", "Yes")
    let calls = 0
    const clock = vi.spyOn(Date, "now").mockImplementation(() => (++calls <= 3 ? fresh : fresh + 1) * 1000)
    try { p.click("Save with passkey") } finally { clock.mockRestore() }
    await vi.waitFor(() => { expect(sent).toHaveLength(1) })
    expect(p.shown()).not.toContain("Changed meanwhile")
  })

  it("sends nothing where the number at the click is null but a switch was co-signed (RT-6.70)", async () => {
    const sent: TrustSend[] = []
    const by: PatternBy = { api: { ...listing("b2xk"), trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi,
      anchor: "hu-dion", view: VIEW, reread: async () => ownOf({ iat: fresh - 5, until: fresh + 600 }) }
    await expect(signPattern(by, "alpha", "coordinator", fresh, true, { reviewers: true, iat: null }))
      .rejects.toThrow("Not sent: could not read the current setting.")
    expect(sent).toEqual([])
  })

  it("sends nothing where the second read cannot tell and a switch was co-signed (RT-6.70)", async () => {
    const shown = ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600 })
    const doubt: OwnPatterns = { found: new Map([["alpha", { state: "doubt", why: "suspended", iat: fresh - 10 }]]), full: [] }
    const sent: TrustSend[] = []
    const p = page([], sent, shown, VIEW, async () => doubt)
    p.pick("Reviewers", "Yes") // the coordinator switch is co-signed from what was read
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(p.shown()).toContain("Not sent: could not read the current setting.") })
    expect(sent).toEqual([])
  })

  it("sends nothing where only the reviewers were co-signed and the second read cannot tell (#1892)", async () => {
    // the mirror of the row above, for the other co-signed switch: the coordinator was picked, the
    // reviewers come from what was read, and a read in doubt is no read to send on either
    const shown = ownOf({ pattern: "ad-hoc", iat: fresh - 10, until: fresh + 600 })
    const doubt: OwnPatterns = { found: new Map([["alpha", { state: "doubt", why: "suspended", iat: fresh - 10 }]]), full: [] }
    const sent: TrustSend[] = []
    const p = page([], sent, shown, VIEW, async () => doubt)
    p.pick("Coordinator", "Yes") // switched from the ad-hoc that stands; the reviewers switch is co-signed
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(p.shown()).toContain("Not sent: could not read the current setting.") })
    expect(sent).toEqual([])
  })

  it("compares the co-signed switches with the bus's second read, not with a copy a second tab stored meanwhile (#1892)", async () => {
    // the crown's case: another tab of this browser shares the store and signs a newer record while
    // this tab's gesture is out. `stillStands` asks the bus, so that copy decides nothing here and
    // the page sends; passing it to `readPattern` as `saved` would refuse its own co-signed switch
    const shown = ownOf({ pattern: "ad-hoc", iat: fresh - 10, until: fresh + 600 })
    const sent: TrustSend[] = []
    const p = page([], sent, shown, VIEW, async () => {
      savePattern("hu-dion", "alpha", { pattern: "coordinator", iat: fresh - 5, until: fresh + 900, reviewers: true })
      return shown
    })
    p.pick("Coordinator", "Yes") // the reviewers switch is co-signed, at the No that stands
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(sent).toHaveLength(1) }, 3000)
    expect(sent[0]?.home).toBe("alpha") // the page sent its own gesture, not the other tab's record
  })

  it("sends nothing where the co-signed reviewers flipped in the second read (RT-6.70)", async () => {
    const shown = ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600, reviewers: "designated" })
    const sent: TrustSend[] = []
    const p = page([], sent, shown, VIEW, async () => ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600 }))
    p.pick("Coordinator", "No") // the reviewers switch is co-signed from what was read
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(p.shown()).toContain("Changed meanwhile") })
    expect(sent).toEqual([])
  })

  it("compares a co-signed pattern with the second read's none as \"coordinator\", and moves on ad-hoc (RT-6.70)", async () => {
    const endedOwn = (over: Partial<PatternRecord>): OwnPatterns =>
      ({ found: new Map([["alpha", { state: "ended" as const, record: record(over), at: 0 }]]), full: [] })
    // the read says none since: a co-signed "coordinator" still matches the default and the save goes,
    // a co-signed "ad-hoc" against the same none is a change and nothing is sent
    for (const [standing, sends] of [["coordinator", true], ["ad-hoc", false]] as const) {
      forget()
      for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
      const sent: TrustSend[] = []
      const p = page([], sent, ownOf({ pattern: standing, iat: fresh - 10, until: fresh + 600 }), VIEW,
        async () => endedOwn({ iat: fresh - 10 }))
      p.pick("Reviewers", "Yes") // the coordinator switch is co-signed from what was read
      p.click("Save with passkey")
      if (sends) {
        await vi.waitFor(() => { expect(sent).toHaveLength(1) })
        expect(p.shown()).not.toContain("Changed meanwhile")
      } else {
        await vi.waitFor(() => { expect(p.shown()).toContain("Changed meanwhile") })
        expect(sent).toEqual([])
      }
    }
  })

  it("reads the own copy only where it is newer than the read, in term and within the settle (RT-6.70)", () => {
    const hosts = [card({ pattern: "ad-hoc", patternCounts: true, reviewers: true })]
    const at = (saved: SavedPattern | null, own: OwnPatterns | undefined, now = 1600) =>
      [patternStated(saved, hosts, "alpha", now, own), reviewersNow(saved, hosts, "alpha", now, own)]
    const read = (over: Partial<PatternRecord> = {}): OwnPatterns => ownOf({ iat: 1500, until: 1500 + TERM_MAX, ...over })
    // the read is newer than this browser's copy: the read wins, not the copy
    expect(at({ pattern: "ad-hoc", iat: 1400, until: 1400 + TERM_MAX }, read({ pattern: "coordinator" }))).toEqual(["coordinator", false])
    // the copy is past its term: it counts nowhere, and the read's none stands as the default
    const ended: OwnPatterns = { found: new Map([["alpha", { state: "ended" as const, record: record({ iat: 500 }), at: 0 }]]), full: [] }
    expect(at({ pattern: "ad-hoc", iat: 1500, until: 1590 }, ended, 1600)).toEqual(["coordinator", false])
    // an in-force read without reviewers says No, whatever the hosts state
    expect(at(null, read({ pattern: "coordinator" }))).toEqual(["coordinator", false])
  })

  it("states nothing from another home's agents, and co-signs the default where the read says none (RT-6.70)", async () => {
    const foreign = [card({ home: "beta", pattern: "ad-hoc", patternCounts: true, reviewers: true })]
    expect([patternStated(null, foreign, "alpha", 1600), reviewersNow(null, foreign, "alpha", 1600)]).toEqual([null, null])
    // the read says none (ended): an unpicked switch co-signs the default "coordinator", and the save signs it
    const ended: OwnPatterns = { found: new Map([["alpha", { state: "ended" as const, record: record({ iat: fresh - 10 }), at: 0 }]]), full: [] }
    const sent: TrustSend[] = []
    const p = page([], sent, ended, VIEW)
    p.pick("Reviewers", "Yes")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(sent).toHaveLength(1) })
    const env = loads(new TextEncoder().encode(sent[0]?.envelope)) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ pattern: "coordinator", reviewers: "designated" })
  })

  it("renews nothing while Reviewers is unknown", () => {
    expect(page([card({ pattern: "ad-hoc", patternCounts: true })]).renew()).toBeUndefined()
  })

  it("keeps \"No coordinator\" from being set or renewed while the home may not be saved, and says why (#1812)", () => {
    const standing = page([], [], ownOf({ iat: fresh - 10, until: fresh + 600 }), VIEW, undefined, true)
    expect(standing.renew()?.props).toMatchObject({ disabled: true, title: NO_RIGHT_TIP })
    // the way back to a coordinator ends that record: its button is never disabled, but the bus can refuse it
    standing.pick("Coordinator", "Yes")
    standing.pick("Reviewers", "No")
    expect(standing.button("Save with passkey")?.props.disabled).toBe(false)
    expect(standing.button("Save with passkey")?.props.title).toBeUndefined()
    const setting = page([], [], undefined, VIEW, undefined, true)
    setting.pick("Coordinator", "No")
    setting.pick("Reviewers", "No")
    expect(setting.button("Save with passkey")?.props).toMatchObject({ disabled: true, title: NO_RIGHT_TIP })
    // and on again where the right is there: the gate is the page's word, not the switch's
    const free = page([], [], ownOf({ iat: fresh - 10, until: fresh + 600 }), VIEW)
    expect(free.renew()?.props.disabled).toBe(false)
  })

  it("gets a login older than 10 minutes its fresh one before the passkey is asked for (#1812)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    vi.stubGlobal("window", { open: () => null, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = []
    const blocked = page([], sent, undefined, VIEW, undefined, undefined, { me: stale })
    blocked.pick("Coordinator", "No")
    blocked.pick("Reviewers", "No")
    blocked.click("Save with passkey")
    await vi.waitFor(() => { expect(blocked.shown()).toContain("Sign-in pop-up blocked.") })
    expect(vi.mocked(sign)).not.toHaveBeenCalled()   // no gesture was asked for
    expect(sent).toEqual([])
    // the pop-up came and went, and /v1/me says a fresh login: the click goes on to the passkey
    forget()
    vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const onMe = vi.fn()
    const fresh = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    const went = page([], sent, undefined, VIEW, undefined, undefined, { me: stale, onMe }, async () => fresh)
    went.pick("Coordinator", "No")
    went.pick("Reviewers", "No")
    went.click("Save with passkey")
    await vi.waitFor(() => { expect(sent.length).toBe(1) }, 3000)
    expect(onMe).toHaveBeenCalledWith(expect.objectContaining({ loginFreshUntil: fresh.loginFreshUntil }))
  })

  it("is locked while the fresh login's pop-up is open: what is signed is what stands there (#1812)", async () => {
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const pop = { closed: false }
    vi.stubGlobal("window", { open: () => pop, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = []
    let who = stale
    const p = page([], sent, undefined, VIEW, undefined, undefined, { me: stale }, async () => who)
    const levels = () => p.all().find((e) => e.type === "fieldset")
    const pressed = () => p.all().filter((e) => e.type === "button" && e.props["aria-pressed"] === true).map((e) => text(e.props.children))
    p.pick("Coordinator", "No")
    p.pick("Reviewers", "No")
    expect(levels()?.props.disabled).toBe(false)
    p.click("Save with passkey")
    expect(levels()?.props.disabled).toBe(true)         // while the pop-up is open nothing is picked anew
    expect(p.button("Save with passkey")?.props.disabled).toBe(true)
    pop.closed = true                                   // the person closes the window without signing in
    await vi.waitFor(() => { expect(p.shown()).toContain("Sign-in closed.") }, 3000)
    expect(levels()?.props.disabled).toBe(false)        // open again, with the choice that stands there
    expect(pressed().join()).toBe("No,No")
    expect(sent).toEqual([])
    pop.closed = false
    p.click("Save with passkey")
    expect(levels()?.props.disabled).toBe(true)
    who = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    pop.closed = true
    await vi.waitFor(() => { expect(sent.length).toBe(1) }, 3000)
    const env = loads(new TextEncoder().encode(sent[0]?.envelope)) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ pattern: "ad-hoc" }) // exactly what was seen
  })

  it("locks the reviewers' switch with the coordinator's while a save runs (#1812)", async () => {
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const pop = { closed: false }
    vi.stubGlobal("window", { open: () => pop, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const p = page([], [], undefined, VIEW, undefined, undefined, { me: stale }, async () => stale)
    const fieldset = (group: string) => p.all().find((e) => e.type === "fieldset" && e.props["aria-label"] === `${group} of alpha`)
    p.pick("Coordinator", "No")
    p.pick("Reviewers", "No")
    expect([fieldset("Coordinator")?.props.disabled, fieldset("Reviewers")?.props.disabled]).toEqual([false, false])
    p.click("Save with passkey")
    expect([fieldset("Coordinator")?.props.disabled, fieldset("Reviewers")?.props.disabled]).toEqual([true, true])
    pop.closed = true // the person closes the window without signing in
    await vi.waitFor(() => { expect(p.shown()).toContain("Sign-in closed.") }, 3000)
    expect([fieldset("Coordinator")?.props.disabled, fieldset("Reviewers")?.props.disabled]).toEqual([false, false])
  })

  it("opens the window inside the click, then checks the page, then asks the passkey, then sends (#1812)", async () => {
    const events: string[] = []
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const freshMe = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    const pop = { closed: false }
    vi.stubGlobal("window", { open: () => { events.push("window"); return pop }, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    vi.mocked(sign).mockImplementation(async () => { events.push("passkey"); return { authenticator_data: "AA", client_data_json: "AA", signature: "AA" } })
    const sent: TrustSend[] = []
    const push = sent.push.bind(sent)
    sent.push = (...a: TrustSend[]) => { events.push("send"); return push(...a) }
    const p = page([], sent, undefined, VIEW, undefined, undefined, { me: stale }, async () => { events.push("me"); return freshMe })
    p.pick("Coordinator", "No")
    p.pick("Reviewers", "No")
    p.click("Save with passkey")
    expect(events).toEqual(["window"]) // the pop-up opens inside the click: nothing is awaited before it
    expect(vi.mocked(sign)).not.toHaveBeenCalled()
    pop.closed = true // the pop-up closes; /v1/me says the login is fresh now
    await vi.waitFor(() => { expect(sent).toHaveLength(1) }, 3000)
    expect(events).toEqual(["window", "me", "passkey", "send"])
    // the page left while the window stood open: the check stops the save before the passkey
    events.length = 0
    vi.mocked(sign).mockClear()
    pop.closed = false
    leave()
    p.pick("Coordinator", "Yes") // a change the saved record does not stand for
    p.pick("Reviewers", "No")
    p.click("Save with passkey")
    expect(events).toEqual(["window"])
    pop.closed = true
    await vi.waitFor(() => { expect(events).toContain("me") }, 3000)
    expect(events).toEqual(["window", "me"])
    expect(vi.mocked(sign)).not.toHaveBeenCalled()
    expect(sent).toHaveLength(1) // still only the first save's
  })

  it("after the pop-up: a page left sends nothing, and a browser that wants a new click is told from a cancel (#1812)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const fresh = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = []
    const read = vi.fn(async () => { leave(); return fresh }) // the page is left while the pop-up is open
    const gone = page([], sent, undefined, VIEW, undefined, undefined, { me: stale }, read)
    gone.pick("Coordinator", "No")
    gone.pick("Reviewers", "No")
    gone.click("Save with passkey")
    await vi.waitFor(() => { expect(read).toHaveBeenCalled() }, 3000)
    await new Promise((go) => { setTimeout(go, 20) })
    expect(vi.mocked(sign)).not.toHaveBeenCalled()
    expect(sent).toEqual([])
    forget()
    const refuse = (): void => { vi.mocked(sign).mockRejectedValueOnce(new DOMException("needs a click", "NotAllowedError")) }
    refuse()
    const again = page([], sent, undefined, VIEW, undefined, undefined, { me: stale }, async () => fresh)
    again.pick("Coordinator", "No")
    again.pick("Reviewers", "No")
    again.click("Save with passkey")
    await vi.waitFor(() => { expect(again.shown()).toContain(CLICK_AGAIN) }, 3000)
    forget()
    refuse()
    const cancelled = page([], sent, undefined, VIEW, undefined, undefined, { me: fresh })
    cancelled.pick("Coordinator", "No")
    cancelled.pick("Reviewers", "No")
    cancelled.click("Save with passkey")
    await vi.waitFor(() => { expect(cancelled.shown()).toContain("The gesture was cancelled.") })
    expect(sent).toEqual([])
  })

  it("takes the gesture's start after the window, not at the click: a slow pop-up still reads click again (#1812)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    vi.mocked(sign).mockRejectedValueOnce(new DOMException("needs a click", "NotAllowedError"))
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const freshMe = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    // the pop-up costs five seconds of the clock, advanced in its /v1/me reread: begun after the window, the
    // cancel lands within a second of it and reads click again; begun at the click, it would read as a cancel
    let fake = Date.now()
    const clock = vi.spyOn(Date, "now").mockImplementation(() => fake)
    try {
      const sent: TrustSend[] = []
      const p = page([], sent, undefined, VIEW, undefined, undefined, { me: stale }, async () => { fake += 5000; return freshMe })
      p.pick("Coordinator", "No")
      p.pick("Reviewers", "No")
      p.click("Save with passkey")
      await vi.waitFor(() => { expect(p.shown()).toContain(CLICK_AGAIN) }, 3000)
      expect(sent).toEqual([])
    } finally { clock.mockRestore() }
  })

  it("reads the key list once after the gesture, a 429 waited out, and judges the second read with it (#1768, RT-6.70 step 8)", async () => {
    const sent: TrustSend[] = [], lists: string[] = [], given: (KeysView | null)[] = []
    let refuse = true
    const keysList = async (): Promise<KeysView> => {
      lists.push("list")
      if (refuse) { refuse = false; throw new KeysRefused(429, "too fast", "rate") }
      return await listing("b2xk").keysList()
    }
    const own = ownOf({ iat: fresh - 10, until: fresh + 600, reviewers: "designated" })
    const by: PatternBy = { api: { keysList, trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi, anchor: "hu-dion",
      view: VIEW, own, reread: async (keys) => { given.push(keys); return own } }
    const tree = () => all(render(() => PatternSwitch({ home: "alpha", by, tasks: null })))
    const pick = (group: string, word: string) => (all(tree().find((e) => e.props["aria-label"] === `${group} of alpha`)?.props.children)
      .find((e) => e.type === "button" && text(e.props.children) === word)?.props.onClick as () => void)()
    pick("Coordinator", "Yes")                     // Reviewers not picked: co-signed, so the record is read again
    ;(tree().find((e) => e.type === "button" && text(e.props.children).includes("Save with passkey"))?.props.onClick as () => void)()
    await vi.waitFor(() => { expect(sent).toHaveLength(1) }, 5000)
    expect(lists).toEqual(["list", "list"])        // the 429, then the one list both checks use
    expect(given).toHaveLength(1)
    expect(given[0]?.keys.map((k) => k.credential_id)).toEqual(["b2xk"])
  })

  it("tells the page when a pattern was kept", () => {
    const read = vi.fn()
    const end = onPatterns(read)
    savePattern("hu-dion", "alpha", { pattern: "ad-hoc", iat: 1, until: 2 })
    end()
    savePattern("hu-dion", "alpha", { pattern: "ad-hoc", iat: 3, until: 4 })
    expect(read).toHaveBeenCalledTimes(1)
  })

  it("signs anew what ended with the passkey that signed it, above that key's mark (#1768)", async () => {
    // `page()` never sets `by.lost`, so no test reached SignRemoved/endedWithKey/signAgain before.
    for (const c of [
      { saved: { pattern: "ad-hoc" as const }, word: "No coordinator: passkey removed",
        signed: { pattern: "ad-hoc" }, reviewers: false },
      { saved: { pattern: "coordinator" as const, reviewers: true }, word: "Designated Reviewers: passkey removed",
        signed: { pattern: "coordinator", reviewers: "designated" }, reviewers: true },
    ]) {
      forget()
      for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
      const mark = fresh - 10                       // the record the removed key signed, still within its term
      savePattern("hu-dion", "alpha", { ...c.saved, iat: mark, until: mark + TERM_MAX })
      const sent: TrustSend[] = []
      const p = page([], sent)
      p.by.lost = new Map([["alpha", mark]])
      expect(p.shown()).toContain(c.word)
      const sign = p.all().find((e) => e.type === "button" && String(e.props["aria-label"] ?? "").startsWith("Sign: "))
      expect(sign).toBeDefined()
      ;(sign?.props.onClick as () => void)()
      await vi.waitFor(() => { expect(sent).toHaveLength(1) })
      const env = loads(new TextEncoder().encode(sent[0]?.envelope)) as { object: string }
      const obj = parse(unb64u(env.object))[1] as Record<string, unknown>
      expect(obj).toMatchObject({ home: "alpha", ...c.signed })   // the ended record's own values, signed anew
      if (!c.reviewers) expect(obj).not.toHaveProperty("reviewers")
      expect(Number(obj.iat)).toBeGreaterThan(mark)                 // above the removed key's mark, or it counts nowhere
      expect(Number(obj.until) - Number(obj.iat)).toBe(TERM_MAX)
      await vi.waitFor(() => { expect(p.shown()).not.toContain("passkey removed") })
      expect(loadPattern("hu-dion", "alpha")?.iat).toBeGreaterThan(mark)
    }
  })

  it("clears the \"Not sent\" note when a switch is picked anew", async () => {
    const shown = ownOf({ pattern: "coordinator", iat: fresh - 10, until: fresh + 600 })
    const sent: TrustSend[] = []
    const p = page([], sent, shown, VIEW, async () => undefined)   // the second read cannot tell
    p.pick("Reviewers", "Yes")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(p.shown()).toContain("Not sent: could not read the current setting.") })
    expect(sent).toEqual([])
    p.pick("Coordinator", "No")                                     // picking clears the note
    expect(p.shown()).not.toContain("Not sent")
    p.click("Save with passkey")                                    // the next failed save brings it back
    await vi.waitFor(() => { expect(p.shown()).toContain("Not sent: could not read the current setting.") })
    p.pick("Reviewers", "No")
    expect(p.shown()).not.toContain("Not sent")
  })

  it("offers no Sign line where the record is past its term or the copy is older than the mark (#1768)", () => {
    // endedWithKey's two negative branches, unpinned until now (tmzu's residual silences).
    const cases: { saved: SavedPattern; mark: number }[] = [
      { saved: { pattern: "ad-hoc", iat: fresh - 10, until: fresh - 1 }, mark: fresh - 10 },      // past its term
      { saved: { pattern: "ad-hoc", iat: fresh - 20, until: fresh + TERM_MAX }, mark: fresh - 10 }, // copy older than the mark
    ]
    for (const c of cases) {
      forget()
      for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
      savePattern("hu-dion", "alpha", c.saved)
      const p = page([], [])
      p.by.lost = new Map([["alpha", c.mark]])
      expect(p.shown()).not.toContain("passkey removed")
      expect(p.all().find((e) => e.type === "button" && String(e.props["aria-label"] ?? "").startsWith("Sign: "))).toBeUndefined()
    }
  })
})
