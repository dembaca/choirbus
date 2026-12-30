import { beforeEach, describe, expect, it, vi } from "vitest"
import { isValidElement, type ReactElement, type ReactNode } from "react"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...await orig<object>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import type { AgentsDraft } from "./Homes"
import { CoordinationSettings } from "./Homes"
import type { ConsoleApi, HomeAct, HomeAgents, HomeRecord, KeysView, TrustSend } from "../api/types"
import { loads, MANDATE_TERM, parse, unb64u } from "../trust/signedobj"
import { loadMandate, onMandates, saveMandate, type SavedMandate } from "../trust/mandateStore"
import { forget, pageGlobals, render } from "./hookTestHelper"
import { MANDATE_DAYS, mandateProblem, mandateSay, mandateUnsignedMark, mandateUntilSec } from "./MandateSign"

const VIEW = { rp_id: "console.example", keys: [{ credential_id: "b2xk" }], removed: [] } as unknown as KeysView
const STANDING: NonNullable<HomeAgents["mandate"]> = { home: "web", until: "2027-01-15", note: "release", by: "dion", at: "2026-12-01T00:00:00Z" }

type Node = ReactElement<{ children?: ReactNode } & Record<string, unknown>>
function all(node: ReactNode, out: Node[] = []): Node[] {
  if (Array.isArray(node)) { node.forEach((n) => all(n, out)); return out }
  if (!isValidElement(node)) return out
  const el = node as Node
  if (typeof el.type === "function") return all((el.type as (p: unknown) => ReactNode)(el.props), out)
  out.push(el)
  return all(el.props.children, out)
}

const textOf = (node: ReactNode): string => {
  if (Array.isArray(node)) return node.map(textOf).join("")
  if (typeof node === "string" || typeof node === "number") return String(node)
  if (!isValidElement(node)) return ""
  if (typeof node.type === "function") return textOf((node.type as (p: unknown) => ReactNode)(node.props))
  return textOf((node.props as { children?: ReactNode }).children)
}

/** The setting on its page, with a passkey of the person's listed; `net.refuse` makes the send fail. */
function page(agents?: HomeAgents, net: { refuse: boolean } = { refuse: false }, noRight?: boolean) {
  const sent: TrustSend[] = []
  const acts: HomeAct[] = []
  const api = { trustSend: async (b: TrustSend) => { if (net.refuse) throw new Error("the login service refused"); sent.push(b) } } as unknown as ConsoleApi
  const home: HomeRecord = { name: "alpha", owner: "dion", public: true, ...(agents ? { agents } : {}) }
  let draft: AgentsDraft = {}
  const setDraft = (patch: Partial<AgentsDraft>): void => { draft = { ...draft, ...patch } }
  const tree = () => all(render(() => CoordinationSettings({
    home, draft, setDraft, onAct: (b) => { acts.push(b) },
    by: { api, anchor: "hu-dion", view: VIEW }, homes: { own: ["web"], member: [] }, noRight,
  })))
  return {
    sent, acts,
    text: () => tree().map((e) => textOf(e)).join("|"),
    button: (word: string) => tree().find((e) => e.type === "button" && textOf(e.props.children).includes(word)),
    pick: (value: string) => {
      const el = tree().find((e) => e.type === "select" && e.props["aria-label"] === "Whose coordinator gives tasks in alpha")
      ;((el as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value } })
    },
  }
}

beforeEach(() => {
  forget()
  for (const [k, v] of Object.entries(pageGlobals())) vi.stubGlobal(k, v)
})

describe("the record's rules, said before any gesture (#1383)", () => {
  it("gives the record its end: the picked day's start, 7 days with no day, the full term for the end", () => {
    const iat = 1_800_000_000
    expect(mandateUntilSec({ coordinator: "web", untilDay: "2027-01-15", note: "" }, iat)).toBe(Date.parse("2027-01-15T00:00:00Z") / 1000)
    expect(mandateUntilSec({ coordinator: "web", untilDay: "", note: "" }, iat)).toBe(iat + MANDATE_DAYS * 86400)
    expect(mandateUntilSec({ coordinator: "", untilDay: "", note: "" }, iat)).toBe(iat + MANDATE_TERM)
  })

  it("says why a choice cannot be signed: a day in the past, one past 30 days, a note too long", () => {
    const now = 1_700_000_000
    expect(mandateProblem({ coordinator: "web", untilDay: "2020-01-01", note: "" }, now)).toContain("after today")
    const day = new Date((now + 86400) * 1000).toISOString().slice(0, 10) // tomorrow, UTC
    const far = new Date((now + MANDATE_TERM + 86400) * 1000).toISOString().slice(0, 10)
    expect(mandateProblem({ coordinator: "web", untilDay: far, note: "" }, now)).toContain("30 days")
    expect(mandateProblem({ coordinator: "web", untilDay: "", note: "x".repeat(201) }, now)).toContain("note")
    expect(mandateProblem({ coordinator: "web", untilDay: day, note: "release" }, now)).toBeNull()
    expect(mandateProblem({ coordinator: "", untilDay: "", note: "" }, now)).toBeNull()
    expect(mandateSay({ coordinator: "web", untilDay: day, note: "release" }, now))
      .toEqual({ coordinator: "web", day, note: "release" })
  })

  it("marks a standing mandate not signed only where no matching signed record is known", () => {
    const now = 1_800_000_000
    const signed = (coordinator: string, until: number): SavedMandate => ({ coordinator, until, note: "", iat: now })
    expect(mandateUnsignedMark(null, { home: "web" }, true, now)).toBe("due")
    expect(mandateUnsignedMark(signed("web", now + 86400), { home: "web" }, true, now)).toBeNull()
    expect(mandateUnsignedMark(signed("ops", now + 86400), { home: "web" }, true, now)).toBe("due")
    expect(mandateUnsignedMark(signed("web", now - 1), { home: "web" }, true, now)).toBe("due")
    expect(mandateUnsignedMark(null, { home: "web" }, false, now)).toBeNull()
    expect(mandateUnsignedMark(null, undefined, true, now)).toBeNull()
  })
})

describe("the mandate of a home signed by the person's passkey (ADR-025's amendment of 2026-12-30, #1383)", () => {
  it("signs the standing mandate again: the record first, then the same choice over the login service", async () => {
    const p = page({ mandate: STANDING })
    expect(p.text()).toContain("not signed") // the bridge's entry stands, nothing of the person's here
    expect(p.button("End mandate")).toBeUndefined()
    expect(p.button("Save with passkey")).toBeDefined()
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    expect(p.text()).toContain("After signing")
    expect(p.text()).toContain("of web until 2027-01-15, release")
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => {
      expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: { home: "web", until: "2027-01-15", note: "release" } }])
    })
    expect(p.sent.map((s) => s.home)).toEqual(["alpha"])
    const env = loads(new TextEncoder().encode(p.sent[0]?.envelope)) as { object: string }
    const [kind, obj] = parse(unb64u(env.object))
    expect(kind).toBe("mandate")
    expect(obj).toMatchObject({ signer: "hu-dion", home: "alpha", coordinator: "web", note: "release" })
    expect(Number(obj.until)).toBe(Date.parse("2027-01-15T00:00:00Z") / 1000)
    expect(loadMandate("hu-dion", "alpha")?.coordinator).toBe("web")
    await vi.waitFor(() => { expect(p.text()).not.toContain("not signed") })
    expect(p.text()).toContain("Sent.")
  })

  it("ends the mandate through \"This home's coordinator\": the record that names nobody", async () => {
    const p = page({ mandate: STANDING })
    p.pick("")
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    expect(p.text()).toContain("This home's coordinator")
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: null }]) })
    const env = loads(new TextEncoder().encode(p.sent[0]?.envelope)) as { object: string }
    const [, obj] = parse(unb64u(env.object))
    expect(obj).toMatchObject({ home: "alpha", coordinator: "", note: "" })
    expect(Number(obj.until) - Number(obj.iat)).toBe(MANDATE_TERM)
  })

  it("sends nothing on where the signed record fails, and a later click tries both again", async () => {
    const net = { refuse: true }
    const p = page(undefined, net)
    p.pick("web")
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(p.text()).toContain("the login service refused") })
    expect(p.acts).toEqual([]) // nothing was set over the login service
    expect(p.sent).toEqual([]) // nothing reached the trust subject either
    expect(loadMandate("hu-dion", "alpha")).toBeNull()
    net.refuse = false
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: { home: "web" } }]) })
    expect(p.sent).toHaveLength(1)
  })

  it("goes over the login service as today for a person without a passkey", () => {
    const bare = { rp_id: "", keys: [], removed: [] } as unknown as KeysView
    const sent: TrustSend[] = []
    const acts: HomeAct[] = []
    const api = { trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi
    const home: HomeRecord = { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } }
    const tree = () => all(render(() => CoordinationSettings({
      home, draft: {}, setDraft: () => {}, onAct: (b) => { acts.push(b) },
      by: { api, anchor: "hu-dion", view: bare }, homes: { own: ["web"], member: [] },
    })))
    expect(tree().some((e) => textOf(e.props.children).includes("Save with passkey"))).toBe(false)
    expect(tree().some((e) => textOf(e.props.children).includes("not signed"))).toBe(false)
    const save = tree().find((e) => e.type === "button" && e.props["aria-label"] === "Save the mandate of alpha")
    ;(save?.props as { onClick: () => void }).onClick()
    expect(acts).toEqual([{ act: "agents", home: "alpha", mandate: { home: "web", until: "2027-01-15", note: "release" } }])
    expect(sent).toEqual([])
  })

  it("keeps what this browser signed, the newest by iat, and tells the page", () => {
    const read = vi.fn()
    const end = onMandates(read)
    saveMandate("hu-dion", "alpha", { coordinator: "web", until: 20, note: "", iat: 2 })
    expect(loadMandate("hu-dion", "alpha")).toEqual({ coordinator: "web", until: 20, note: "", iat: 2 })
    saveMandate("hu-dion", "alpha", { coordinator: "ops", until: 30, note: "", iat: 1 }) // older: not kept
    expect(loadMandate("hu-dion", "alpha")?.coordinator).toBe("web")
    expect(loadMandate("hu-dion", "beta")).toBeNull()
    end()
    saveMandate("hu-dion", "alpha", { coordinator: "", until: 40, note: "", iat: 3 })
    expect(read).toHaveBeenCalledTimes(1)
  })

  it("keeps the passkey's Save off while the home may not be saved; the login service's own way stays on (#1812)", () => {
    const gated = page({ mandate: STANDING }, { refuse: false }, true)
    expect(gated.button("Save with passkey")?.props.disabled).toBe(true)
    // without a passkey the setting goes over the login service as today: the owner's right, never gated
    const acts: HomeAct[] = []
    const bare = { rp_id: "", keys: [], removed: [] } as unknown as KeysView
    const api = { trustSend: async () => {} } as unknown as ConsoleApi
    const tree = () => all(render(() => CoordinationSettings({
      home: { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } },
      draft: {}, setDraft: () => {}, onAct: (b) => { acts.push(b) },
      by: { api, anchor: "hu-dion", view: bare }, homes: { own: ["web"], member: [] }, noRight: true,
    })))
    const save = tree().find((e) => e.type === "button" && e.props["aria-label"] === "Save the mandate of alpha")
    ;(save?.props as { onClick: () => void }).onClick()
    expect(save?.props.disabled).toBe(false)
    expect(acts).toEqual([{ act: "agents", home: "alpha", mandate: { home: "web", until: "2027-01-15", note: "release" } }])
  })
})
