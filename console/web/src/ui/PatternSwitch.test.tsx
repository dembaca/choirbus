import { beforeEach, describe, expect, it, vi } from "vitest"
import { isValidElement, type ReactElement, type ReactNode } from "react"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...await orig<object>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { NO_RIGHT_TIP } from "./useMyAgents"
import type { AgentCard, ConsoleApi, KeysView, Operator, TrustSend } from "../api/types"
import { loads, parse, TERM_MAX, unb64u } from "../trust/signedobj"
import { loadPattern, onPatterns, savePattern } from "../trust/patternStore"
import { forget, leave, pageGlobals, render, listing } from "./hookTestHelper"
import { CLICK_AGAIN } from "./signRun"
import { olderHosts, patternNow, PatternSwitch, tooOld, type PatternBy } from "./PatternSwitch"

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

function page(cards: AgentCard[] = [], sent: TrustSend[] = [], view: KeysView | null = VIEW, noRight?: boolean, fresh?: PatternBy["fresh"],
              me?: () => Promise<Operator>) {
  const by: PatternBy = { api: { ...listing("b2xk"), trustSend: async (b: TrustSend) => { sent.push(b) }, me } as unknown as ConsoleApi, anchor: "hu-dion", view, cards,
    ...(fresh ? { fresh } : {}) }
  const tree = () => all(render(() => PatternSwitch({ home: "alpha", by, tasks: <span id="tasks">Accept tasks from</span>, noRight })))
  const button = (label: string) => tree().find((e) => e.type === "button" && text(e.props.children).includes(label))
  return {
    button, all: tree,
    renew: () => tree().find((e) => e.props["aria-label"] === "Renew"),
    click: (label: string) => { (button(label)?.props.onClick as () => void)() },
    tasks: () => tree().some((e) => e.props.id === "tasks"),
    shown: () => tree().map((e) => typeof e.props.children === "string" ? e.props.children : text(e.props.children)).join("|"),
  }
}

beforeEach(() => {
  forget()
  for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
})

describe("the switch Coordinator / No coordinator of a home (ADR-026 point 3, #807)", () => {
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
    const p = page([card({ version: "0.133.0" })])
    expect(p.tasks()).toBe(true)
    expect(p.button("Save with passkey")).toBeUndefined()
    expect(p.shown()).not.toContain("0.133.0")
    p.click("No coordinator")
    expect(p.tasks()).toBe(false)
    expect(p.button("Save with passkey")).toBeDefined()
    expect(p.shown()).toContain("until ")
    expect(p.shown()).toContain("agent-a")
    expect(p.shown()).toContain("0.133.0")
    p.click("👑")
    expect(p.tasks()).toBe(true)
    expect(p.button("Save with passkey")).toBeUndefined()
  })

  it("signs an ad-hoc record of 90 days with the passkey, sends it to the home and keeps it", async () => {
    const sent: TrustSend[] = []
    const p = page([], sent)
    p.click("No coordinator")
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
    const p = page([], sent, { rp_id: "", keys: [], removed: [] } as unknown as KeysView)
    p.click("No coordinator")
    p.click("Save with passkey")
    await vi.waitFor(() => { expect(p.button("Save with passkey")?.props.disabled).toBe(false) })
    expect(sent).toEqual([])
    expect(loadPattern("hu-dion", "alpha")).toBeNull()
  })

  it("renews a standing \"No coordinator\" with one click, its end date the tooltip", async () => {
    const sent: TrustSend[] = []
    const p = page([card({ pattern: "ad-hoc", patternCounts: true })], sent)
    expect(p.renew()?.props.title).toBe("Renew")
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
    p.click("👑")
    expect(p.renew()).toBeUndefined()
  })

  it("keeps \"No coordinator\" from being set or renewed while the home may not be saved, and says why (#1812)", () => {
    const standing = page([card({ pattern: "ad-hoc", patternCounts: true })], [], VIEW, true)
    expect(standing.renew()?.props).toMatchObject({ disabled: true, title: NO_RIGHT_TIP })
    // the way back to a coordinator ends that record: its button is never disabled, but the bus can refuse it
    standing.click("Coordinator")
    expect(standing.button("Save with passkey")?.props.disabled).toBe(false)
    expect(standing.button("Save with passkey")?.props.title).toBeUndefined()
    const setting = page([], [], VIEW, true)
    setting.click("No coordinator")
    expect(setting.button("Save with passkey")?.props).toMatchObject({ disabled: true, title: NO_RIGHT_TIP })
    // and on again where the right is there: the gate is the page's word, not the switch's
    const free = page([card({ pattern: "ad-hoc", patternCounts: true })], [], VIEW)
    expect(free.renew()?.props.disabled).toBe(false)
  })

  it("gets a login older than 10 minutes its fresh one before the passkey is asked for (#1812)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    vi.stubGlobal("window", { open: () => null, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = []
    const blocked = page([], sent, VIEW, undefined, { me: stale })
    blocked.click("No coordinator")
    blocked.click("Save with passkey")
    await vi.waitFor(() => { expect(blocked.shown()).toContain("Sign-in pop-up blocked.") })
    expect(vi.mocked(sign)).not.toHaveBeenCalled()   // no gesture was asked for
    expect(sent).toEqual([])
    // the pop-up came and went, and /v1/me says a fresh login: the click goes on to the passkey
    forget()
    vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const onMe = vi.fn()
    const fresh = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    const went = page([], sent, VIEW, undefined, { me: stale, onMe }, async () => fresh)
    went.click("No coordinator")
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
    const p = page([], sent, VIEW, undefined, { me: stale }, async () => who)
    const levels = () => p.all().find((e) => e.type === "fieldset")
    const pressed = () => p.all().filter((e) => e.type === "button" && e.props["aria-pressed"] === true).map((e) => text(e.props.children))
    p.click("No coordinator")
    expect(levels()?.props.disabled).toBe(false)
    p.click("Save with passkey")
    expect(levels()?.props.disabled).toBe(true)         // while the pop-up is open nothing is picked anew
    expect(p.button("Save with passkey")?.props.disabled).toBe(true)
    pop.closed = true                                   // the person closes the window without signing in
    await vi.waitFor(() => { expect(p.shown()).toContain("Sign-in closed.") }, 3000)
    expect(levels()?.props.disabled).toBe(false)        // open again, with the choice that stands there
    expect(pressed().join()).toContain("No coordinator")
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

  it("after the pop-up: a page left sends nothing, and a browser that wants a new click is told from a cancel (#1812)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const fresh = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = []
    const read = vi.fn(async () => { leave(); return fresh }) // the page is left while the pop-up is open
    const gone = page([], sent, VIEW, undefined, { me: stale }, read)
    gone.click("No coordinator")
    gone.click("Save with passkey")
    await vi.waitFor(() => { expect(read).toHaveBeenCalled() }, 3000)
    await new Promise((go) => { setTimeout(go, 20) })
    expect(vi.mocked(sign)).not.toHaveBeenCalled()
    expect(sent).toEqual([])
    forget()
    const refuse = (): void => { vi.mocked(sign).mockRejectedValueOnce(new DOMException("needs a click", "NotAllowedError")) }
    refuse()
    const again = page([], sent, VIEW, undefined, { me: stale }, async () => fresh)
    again.click("No coordinator")
    again.click("Save with passkey")
    await vi.waitFor(() => { expect(again.shown()).toContain(CLICK_AGAIN) }, 3000)
    forget()
    refuse()
    const cancelled = page([], sent, VIEW, undefined, { me: fresh })
    cancelled.click("No coordinator")
    cancelled.click("Save with passkey")
    await vi.waitFor(() => { expect(cancelled.shown()).toContain("The gesture was cancelled.") })
    expect(sent).toEqual([])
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
