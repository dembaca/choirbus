import { beforeEach, describe, expect, it, vi } from "vitest"
import type { Found, OwnPatterns, PatternRecord } from "../trust/ownSettings"
import { isValidElement, type ReactElement, type ReactNode } from "react"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...await orig<object>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import type { AgentCard, ConsoleApi, KeysView, TrustSend } from "../api/types"
import { loads, parse, TERM_MAX, unb64u } from "../trust/signedobj"
import { loadPattern, onPatterns, savePattern, type SavedPattern } from "../trust/patternStore"
import { forget, pageGlobals, render } from "./hookTestHelper"
import { olderHosts, patternNow, patternStated, PatternSwitch, reviewersNow, tooOld, type PatternBy } from "./PatternSwitch"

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
  reread: () => Promise<OwnPatterns | undefined> = async () => own) {
  const by: PatternBy = { api: { trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi, anchor: "hu-dion", view, cards, own, reread }
  const tree = () => all(render(() => PatternSwitch({ home: "alpha", by, tasks: <span id="tasks">Accept tasks from</span> })))
  const button = (label: string) => tree().find((e) => e.type === "button" && text(e.props.children).includes(label))
  const option = (group: string, word: string) => all(tree().find((e) => e.props["aria-label"] === `${group} of alpha`)?.props.children)
    .find((e) => e.type === "button" && text(e.props.children) === word)
  return {
    by,
    button,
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

  it("renews nothing while Reviewers is unknown", () => {
    expect(page([card({ pattern: "ad-hoc", patternCounts: true })]).renew()).toBeUndefined()
  })

  it("tells the page when a pattern was kept", () => {
    const read = vi.fn()
    const end = onPatterns(read)
    savePattern("hu-dion", "alpha", { pattern: "ad-hoc", iat: 1, until: 2 })
    end()
    savePattern("hu-dion", "alpha", { pattern: "ad-hoc", iat: 3, until: 4 })
    expect(read).toHaveBeenCalledTimes(1)
  })
})
