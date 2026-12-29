import { beforeEach, describe, expect, it, vi } from "vitest"
import { isValidElement, type ReactElement, type ReactNode } from "react"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...await orig<object>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import type { AgentCard, ConsoleApi, KeysView, TrustSend } from "../api/types"
import { loads, parse, TERM_MAX, unb64u } from "../trust/signedobj"
import { loadPattern } from "../trust/patternStore"
import { forget, pageGlobals, render } from "./hookTestHelper"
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

function page(cards: AgentCard[] = [], sent: TrustSend[] = [], view: KeysView | null = VIEW) {
  const by: PatternBy = { api: { trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi, anchor: "hu-dion", view, cards }
  const tree = () => all(render(() => PatternSwitch({ home: "alpha", by, tasks: <span id="tasks">Accept tasks from</span> })))
  const button = (label: string) => tree().find((e) => e.type === "button" && text(e.props.children).includes(label))
  return {
    button,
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

  it("shows what this browser signed while it runs, else what the agents state", () => {
    const cards = [card({ pattern: "ad-hoc" })]
    expect(patternNow(null, cards, "alpha", 10)).toBe("ad-hoc")
    expect(patternNow(null, [], "alpha", 10)).toBe("coordinator")
    expect(patternNow({ pattern: "coordinator", iat: 1, until: 100 }, cards, "alpha", 10)).toBe("coordinator")
    expect(patternNow({ pattern: "coordinator", iat: 1, until: 5 }, cards, "alpha", 10)).toBe("ad-hoc")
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
})
