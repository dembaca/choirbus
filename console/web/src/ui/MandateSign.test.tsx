import { beforeEach, describe, expect, it, vi } from "vitest"
import { isValidElement, type ReactElement, type ReactNode } from "react"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...await orig<object>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { NO_RIGHT_TIP } from "./useMyAgents"
import type { AgentsDraft } from "./Homes"
import { actFailure, CoordinationSettings, SIGNED_OUT } from "./Homes"
import { SignedOutError } from "../api/http"
import { TrustRefused } from "../api/types"
import type { ConsoleApi, HomeAct, HomeAgents, HomeRecord, KeysView, Operator, TrustSend } from "../api/types"
import { loads, MANDATE_TERM, parse, unb64u } from "../trust/signedobj"
import { endNoted, loadMandate, noteEnd, onMandates, saveMandate, type SavedMandate } from "../trust/mandateStore"
import { loadPattern } from "../trust/patternStore"
import { KEYS_UNREAD } from "../trust/unsigned"
import { CHANGED_TEXT } from "./standing"
import { forget, leave, pageGlobals, render, listing } from "./hookTestHelper"
import { CLICK_AGAIN } from "./signRun"
import { MANDATE_DAYS, MANDATE_END_PENDING, mandateProblem, mandateSay, mandateUnsignedMark, mandateUntilSec } from "./MandateSign"

const VIEW = { rp_id: "console.example", keys: [{ credential_id: "b2xk" }], removed: [] } as unknown as KeysView
// off the clock: a fixed day ran out on 2026-12-31, 30 days after its fixed `at` (mandateEnd), and the page
// then says "expired" instead of "not signed"
const UNTIL = new Date(Date.now() + 20 * 86_400_000).toISOString().slice(0, 10)
const STANDING: NonNullable<HomeAgents["mandate"]> = {
  home: "web", until: UNTIL, note: "release", by: "dion", at: new Date(Date.now() - 86_400_000).toISOString(),
}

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

/** The setting on its page, with a passkey of the person's listed; `net.refuse` makes the send fail.
 * `view` is the key list the page opened with; the api reads it back unless `net` says otherwise. */
function page(agents?: HomeAgents, net: { refuse: boolean; left?: KeysView; unread?: boolean } = { refuse: false }, noRight?: boolean, lostMandate?: Map<string, number>, view: KeysView = VIEW) {
  const sent: TrustSend[] = []
  const acts: HomeAct[] = []
  const seen: KeysView[] = []
  const api = { ...listing("b2xk"), ...(view === VIEW ? {} : { keysList: async () => view }), ...(net.left ? { keysList: async () => net.left } : {}), ...("unread" in net ? { keysList: async () => { if (net.unread) throw new Error("down"); return listing("b2xk").keysList() } } : {}), trustSend: async (b: TrustSend) => { if (net.refuse) throw new Error("the login service refused"); sent.push(b) } } as unknown as ConsoleApi
  const home: HomeRecord = { name: "alpha", owner: "dion", public: true, ...(agents ? { agents } : {}) }
  let draft: AgentsDraft = {}
  const setDraft = (patch: Partial<AgentsDraft>): void => { draft = { ...draft, ...patch } }
  const tree = () => all(render(() => CoordinationSettings({
    home, draft, setDraft, onAct: (b) => { acts.push(b) },
    by: { api, anchor: "hu-dion", view, lostMandate, onKeys: (v) => { seen.push(v) } }, homes: { own: ["web"], member: [] }, noRight,
  })))
  return {
    sent, acts, seen,
    tree,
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
    expect(p.text()).toContain(`of web until ${UNTIL}, release`)
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => {
      expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: { home: "web", until: UNTIL, note: "release" } }])
    })
    expect(p.sent.map((s) => s.home)).toEqual(["alpha"])
    const env = loads(new TextEncoder().encode(p.sent[0]?.envelope)) as { object: string }
    const [kind, obj] = parse(unb64u(env.object))
    expect(kind).toBe("mandate")
    expect(obj).toMatchObject({ signer: "hu-dion", home: "alpha", coordinator: "web", note: "release" })
    expect(Number(obj.until)).toBe(Date.parse(`${UNTIL}T00:00:00Z`) / 1000)
    expect(loadMandate("hu-dion", "alpha")?.coordinator).toBe("web")
    await vi.waitFor(() => { expect(p.text()).not.toContain("not signed") })
    expect(p.text()).toContain("Sent.")
  })

  it("names in the record the key that signed: the first listed where this browser holds none", async () => {
    const p = page()
    p.pick("web")
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(p.sent).toHaveLength(1) })
    const env = loads(new TextEncoder().encode(p.sent[0]?.envelope)) as { object: string }
    const [, obj] = parse(unb64u(env.object))
    expect(obj).toMatchObject({ signer: "hu-dion", signer_key: "b2xk" })
  })

  it("names in the record this browser's own key while it is listed, not the first listed", async () => {
    localStorage.setItem("cb.trust.key.hu-dion", JSON.stringify({ cred: "c2Vjb25k", pub: "x", alg: "ES256", label: "k" }))
    const both = { rp_id: "console.example", keys: [{ credential_id: "b2xk" }, { credential_id: "c2Vjb25k" }], removed: [] } as unknown as KeysView
    const p = page(undefined, { refuse: false }, undefined, undefined, both)
    p.pick("web")
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(p.sent).toHaveLength(1) })
    const env = loads(new TextEncoder().encode(p.sent[0]?.envelope)) as { object: string }
    const [, obj] = parse(unb64u(env.object))
    expect(obj).toMatchObject({ signer_key: "c2Vjb25k" })
  })

  it("a second click while a save runs starts no second passkey request", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    let release: () => void = () => {}
    vi.mocked(sign).mockImplementationOnce(async () => {
      await new Promise<void>((ok) => { release = ok })
      return { authenticator_data: "AA", client_data_json: "AA", signature: "AA" }
    })
    const p = page()
    p.pick("web")
    const click = (word: string): void => { (p.button(word)?.props as { onClick: () => void }).onClick() }
    click("Save with passkey"); click("Sign") // the first save starts and hangs in the gesture
    await vi.waitFor(() => { expect(vi.mocked(sign)).toHaveBeenCalledTimes(1) })
    expect((p.button("Save with passkey")?.props as { disabled: boolean }).disabled).toBe(true) // the locked look, not only the guard
    click("Save with passkey"); click("Sign") // a second click while the first still runs
    expect(vi.mocked(sign)).toHaveBeenCalledTimes(1) // no second gesture was asked for
    release()
    await vi.waitFor(() => { expect(p.acts).toHaveLength(1) })
    expect([p.sent.length, vi.mocked(sign).mock.calls.length]).toEqual([1, 1]) // one send, one entry act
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

  it("keeps \"Save with passkey\" off while the choice breaks a rule, and says the rule beside the button (#1892)", () => {
    const p = page()
    p.pick("web")
    const until = p.tree().find((e) => e.type === "input" && e.props["aria-label"] === "Mandate of alpha until (optional)")
    ;((until as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value: "2020-01-01" } }) // a day in the past
    expect(p.text()).toContain("The end date must lie after today.") // the rule's own word, where the button stands
    expect((p.button("Save with passkey")?.props as { disabled: boolean }).disabled).toBe(true) // off while the choice breaks a rule
  })

  it("names the right thing in the last line: a set says \"take this mandate\", an end says \"end the mandate\" (#1892)", async () => {
    const set = page()
    set.pick("web")
    ;(set.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(set.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(set.acts).toHaveLength(1) })
    expect(set.text()).toContain("take this mandate")
    expect(set.text()).not.toContain("end the mandate")
    const end = page({ mandate: STANDING })
    end.pick("")
    ;(end.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(end.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(end.acts).toHaveLength(1) })
    expect(end.text()).toContain("end the mandate")
    expect(end.text()).not.toContain("take this mandate")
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
    const api = { ...listing("b2xk"), trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi
    const home: HomeRecord = { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } }
    const tree = () => all(render(() => CoordinationSettings({
      home, draft: {}, setDraft: () => {}, onAct: (b) => { acts.push(b) },
      by: { api, anchor: "hu-dion", view: bare }, homes: { own: ["web"], member: [] },
    })))
    expect(tree().some((e) => textOf(e.props.children).includes("Save with passkey"))).toBe(false)
    expect(tree().some((e) => textOf(e.props.children).includes("not signed"))).toBe(false)
    const save = tree().find((e) => e.type === "button" && e.props["aria-label"] === "Save the mandate of alpha")
    ;(save?.props as { onClick: () => void }).onClick()
    expect(acts).toEqual([{ act: "agents", home: "alpha", mandate: { home: "web", until: UNTIL, note: "release" } }])
    expect(sent).toEqual([])
  })

  it("ends a mandate without the bridge's record too: the picked end is always something to save (#1383)", async () => {
    const p = page(undefined) // no entry of the bridge stands
    p.pick("")
    expect((p.button("Save with passkey")?.props as { disabled: boolean }).disabled).toBe(false)
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: null }]) })
    const env = loads(new TextEncoder().encode(p.sent[0]?.envelope)) as { object: string }
    const [, obj] = parse(unb64u(env.object))
    expect(obj).toMatchObject({ home: "alpha", coordinator: "" })
  })

  it("ends over the login service even where the record fails, and the line names it (#1383)", async () => {
    const p = page({ mandate: STANDING }, { refuse: true })
    p.pick("")
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => {
      expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: null }]) // both steps, always
    })
    await vi.waitFor(() => {
      expect(p.text()).toContain("The record could not be signed: the login service refused")
      expect(p.text()).toContain("was ended anyway")
    })
  })

  it("shows the refusal's own login link where the send is refused: a failed end, and both steps failed (#1812)", async () => {
    const refused = new TrustRefused("refused", 403, "/login?fresh=1")
    const build = (second: string | null) => {
      const acts: HomeAct[] = []
      const api = { ...listing("b2xk"), trustSend: async () => { throw refused } } as unknown as ConsoleApi
      const home: HomeRecord = { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } }
      let draft: AgentsDraft = {}
      const tree = () => all(render(() => CoordinationSettings({
        home, draft, setDraft: (patch: Partial<AgentsDraft>) => { draft = { ...draft, ...patch } },
        onAct: async (b: HomeAct) => { acts.push(b); return second },
        by: { api, anchor: "hu-dion", view: VIEW }, homes: { own: ["web"], member: [] },
      })))
      const link = () => tree().find((e) => e.type === "a" && e.props.href === "/login?fresh=1")
      const words = () => tree().map((e) => textOf(e.props.children)).join("|")
      const pick = (value: string) => {
        const el = tree().find((e) => e.type === "select" && e.props["aria-label"] === "Whose coordinator gives tasks in alpha")
        ;((el as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value } })
      }
      const click = (word: string): void => { (tree().find((e) => e.type === "button" && textOf(e.props.children).includes(word))?.props as { onClick: () => void }).onClick() }
      return { acts, link, words, pick, click }
    }
    // a failed end: the record could not be signed, the entry is ended anyway, and the link shows
    const end = build(null)
    end.pick("")
    end.click("Save with passkey")
    end.click("Sign")
    await vi.waitFor(() => { expect(end.acts).toEqual([{ act: "agents", home: "alpha", mandate: null }]) })
    expect(end.link()).toBeDefined()
    expect(textOf(end.link()?.props.children)).toBe("Sign in again")
    expect(end.words()).toContain("The record could not be signed")
    expect(end.words()).toContain("was ended anyway")
    // both steps failed: the link shows there too
    const both = build("the login service refused")
    both.pick("")
    both.click("Save with passkey")
    both.click("Sign")
    await vi.waitFor(() => { expect(both.acts).toHaveLength(1) })
    expect(both.link()).toBeDefined()
    expect(textOf(both.link()?.props.children)).toBe("Sign in again")
    expect(both.words()).toContain("Nothing was ended")
  })

  it("shows the refusal's own login link where a set's record is refused, and sends nothing on (#1812)", async () => {
    const refused = new TrustRefused("refused", 403, "/login?fresh=1")
    const acts: HomeAct[] = []
    const sent: TrustSend[] = []
    const api = { ...listing("b2xk"), trustSend: async (b: TrustSend) => { sent.push(b); throw refused } } as unknown as ConsoleApi
    const home: HomeRecord = { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } }
    let draft: AgentsDraft = {}
    const tree = () => all(render(() => CoordinationSettings({
      home, draft, setDraft: (patch: Partial<AgentsDraft>) => { draft = { ...draft, ...patch } },
      onAct: async (b: HomeAct) => { acts.push(b); return null },
      by: { api, anchor: "hu-dion", view: VIEW }, homes: { own: ["web"], member: [] },
    })))
    const link = () => tree().find((e) => e.type === "a" && e.props.href === "/login?fresh=1")
    const words = () => tree().map((e) => textOf(e.props.children)).join("|")
    const pick = (value: string) => {
      const el = tree().find((e) => e.type === "select" && e.props["aria-label"] === "Whose coordinator gives tasks in alpha")
      ;((el as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value } })
    }
    const click = (word: string): void => { (tree().find((e) => e.type === "button" && textOf(e.props.children).includes(word))?.props as { onClick: () => void }).onClick() }
    pick("web") // a set, not an end: the record fails, nothing is sent on
    click("Save with passkey")
    click("Sign")
    await vi.waitFor(() => { expect(words()).toContain("The bus refused it") })
    expect(link()).toBeDefined() // the refusal's own login link, on the set's row too
    expect(textOf(link()?.props.children)).toBe("Sign in again")
    expect(acts).toEqual([]) // nothing was sent on for a setting
    expect(sent).toHaveLength(1) // the record was tried once
  })

  it("shows no working button while the key list is not read, and the old ones only where no key ever was", () => {
    const api = {} as unknown as ConsoleApi
    const home: HomeRecord = { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } }
    const tree = (view: KeysView | null) => all(render(() => CoordinationSettings({
      home, draft: {}, setDraft: () => {}, onAct: () => {},
      by: { api, anchor: "hu-dion", view }, homes: { own: ["web"], member: [] },
    })))
    const save = (t: ReturnType<typeof tree>) => t.find((e) => e.type === "button" && e.props["aria-label"] === "Save the mandate of alpha")
    expect((save(tree(null))?.props as { disabled: boolean }).disabled).toBe(true) // unread: a disabled one
    const never = { rp_id: "console.example", keys: [], removed: [] } as unknown as KeysView
    expect((save(tree(never))?.props as { disabled: boolean }).disabled).toBe(false) // never: the old buttons
    const end = (t: ReturnType<typeof tree>) => t.find((e) => e.type === "button" && e.props["aria-label"] === "End the mandate of alpha")
    expect(end(tree(null))).toBeDefined() // the disabled one is still there, with the End beside it
    expect((end(tree(null))?.props as { disabled?: boolean }).disabled ?? false).toBe(true)
    expect((end(tree(never))?.props as { disabled?: boolean }).disabled ?? false).toBe(false)
  })

  it("gets a login too old its fresh one before the passkey is asked for, and says where none came (#1383, #1812)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    vi.stubGlobal("window", { open: () => null, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = []
    const api = { ...listing("b2xk"), trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi
    const home: HomeRecord = { name: "alpha", owner: "dion", public: true }
    let draft: AgentsDraft = {}
    const tree = () => all(render(() => CoordinationSettings({
      home, draft, setDraft: (patch: Partial<AgentsDraft>) => { draft = { ...draft, ...patch } }, onAct: () => {},
      by: { api, anchor: "hu-dion", view: VIEW, fresh: { me: stale } },
      homes: { own: ["web"], member: [] },
    })))
    const button = (word: string) => tree().find((e) => e.type === "button" && textOf(e.props.children).includes(word))
    const pick = (value: string) => {
      const el = tree().find((e) => e.type === "select" && e.props["aria-label"] === "Whose coordinator gives tasks in alpha")
      ;((el as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value } })
    }
    pick("web")
    ;(button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(textOf(tree())).toContain("Sign-in pop-up blocked.") })
    expect(vi.mocked(sign)).not.toHaveBeenCalled() // no gesture was asked for
    expect(sent).toEqual([]) // nothing sent
    expect(tree().some((e) => (e.props as { href?: string }).href === "/login?fresh=1")).toBe(true)
  })

  it("opens the window inside the click, then checks the page, then asks the passkey, then sends (#1812)", async () => {
    const events: string[] = []
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const freshMe = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    const pop = { closed: false }
    vi.stubGlobal("window", { open: () => { events.push("window"); return pop }, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = []
    const push = sent.push.bind(sent)
    sent.push = (...a: TrustSend[]) => { events.push("send"); return push(...a) }
    const api = { ...listing("b2xk"), me: async () => { events.push("me"); return freshMe }, trustSend: async (b: TrustSend) => { sent.push(b) } } as unknown as ConsoleApi
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    vi.mocked(sign).mockImplementation(async () => { events.push("passkey"); return { authenticator_data: "AA", client_data_json: "AA", signature: "AA" } })
    const home: HomeRecord = { name: "alpha", owner: "dion", public: true }
    let draft: AgentsDraft = {}
    const tree = () => all(render(() => CoordinationSettings({
      home, draft, setDraft: (patch: Partial<AgentsDraft>) => { draft = { ...draft, ...patch } }, onAct: () => {},
      by: { api, anchor: "hu-dion", view: VIEW, fresh: { me: stale } }, homes: { own: ["web"], member: [] },
    })))
    const button = (word: string) => tree().find((e) => e.type === "button" && textOf(e.props.children).includes(word))
    const pick = (value: string) => {
      const el = tree().find((e) => e.type === "select" && e.props["aria-label"] === "Whose coordinator gives tasks in alpha")
      ;((el as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value } })
    }
    const click = (word: string): void => { (button(word)?.props as { onClick: () => void }).onClick() }
    pick("web")
    click("Save with passkey")
    click("Sign")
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
    pick("ops") // a change the saved mandate does not stand for
    click("Save with passkey")
    click("Sign")
    expect(events).toEqual(["window"])
    pop.closed = true
    await vi.waitFor(() => { expect(events).toContain("me") }, 3000)
    expect(events).toEqual(["window", "me"])
    expect(vi.mocked(sign)).not.toHaveBeenCalled()
    expect(sent).toHaveLength(1) // still only the first save's
  })

  it("locks its fields while the fresh login's pop-up is open: what is signed is what stands there (#1812)", async () => {
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const pop = { closed: false }
    vi.stubGlobal("window", { open: () => pop, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = []
    let who = stale
    const api = { ...listing("b2xk"), trustSend: async (b: TrustSend) => { sent.push(b) }, me: async () => who } as unknown as ConsoleApi
    let draft: AgentsDraft = {}
    const tree = () => all(render(() => CoordinationSettings({
      home: { name: "alpha", owner: "dion", public: true }, draft,
      setDraft: (patch: Partial<AgentsDraft>) => { draft = { ...draft, ...patch } }, onAct: () => {},
      by: { api, anchor: "hu-dion", view: VIEW, fresh: { me: stale } }, homes: { own: ["web"], member: [] },
    })))
    const button = (word: string) => tree().find((e) => e.type === "button" && textOf(e.props.children).includes(word))
    const fields = () => ["Whose coordinator gives tasks in alpha", "Mandate of alpha until (optional)", "Note of the mandate of alpha (optional)"]
      .map((label) => tree().find((e) => e.props["aria-label"] === label)?.props as { disabled?: boolean; value: string })
    const start = (): void => {
      ;(button("Save with passkey")?.props as { onClick: () => void }).onClick()
      ;(button("Sign")?.props as { onClick: () => void }).onClick()
    }
    ;(fields()[0] as unknown as { onChange: (e: { target: { value: string } }) => void }).onChange({ target: { value: "web" } })
    expect(fields().map((f) => f.disabled ?? false)).toEqual([false, false, false])
    start()
    expect(fields().map((f) => f.disabled)).toEqual([true, true, true]) // while the pop-up is open nothing is typed
    pop.closed = true // the person closes the window without signing in
    await vi.waitFor(() => { expect(textOf(tree())).toContain("Sign-in closed.") }, 3000)
    expect(fields().map((f) => f.disabled)).toEqual([false, false, false]) // open again, with what stands there
    expect(fields()[0]?.value).toBe("web")
    expect(sent).toEqual([])
    pop.closed = false
    start()
    expect(fields().map((f) => f.disabled)).toEqual([true, true, true])
    who = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    pop.closed = true
    await vi.waitFor(() => { expect(sent.length).toBe(1) }, 3000)
    const env = loads(new TextEncoder().encode(sent[0]?.envelope)) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ coordinator: "web" }) // exactly what was seen
  })

  it("after the pop-up: a page left sends nothing, and a browser that wants a new click is told from a cancel (#1812)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockClear()
    const stale = { username: "dion", anchor: "hu-dion", loginFreshUntil: Date.now() - 1000, freshLogin: "/login?fresh=1" } as unknown as Operator
    const fresh = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
    vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    const sent: TrustSend[] = [], acts: HomeAct[] = []
    const open = (me: () => Promise<Operator>) => {
      const api = { ...listing("b2xk"), trustSend: async (b: TrustSend) => { sent.push(b) }, me } as unknown as ConsoleApi
      let draft: AgentsDraft = {}
      const tree = () => all(render(() => CoordinationSettings({
        home: { name: "alpha", owner: "dion", public: true }, draft,
        setDraft: (patch: Partial<AgentsDraft>) => { draft = { ...draft, ...patch } }, onAct: (b) => { acts.push(b) },
        by: { api, anchor: "hu-dion", view: VIEW, fresh: { me: stale } }, homes: { own: ["web"], member: [] },
      })))
      const button = (word: string) => tree().find((e) => e.type === "button" && textOf(e.props.children).includes(word))
      const el = tree().find((e) => e.type === "select" && e.props["aria-label"] === "Whose coordinator gives tasks in alpha")
      ;((el as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value: "web" } })
      ;(button("Save with passkey")?.props as { onClick: () => void }).onClick()
      ;(button("Sign")?.props as { onClick: () => void }).onClick()
      return () => textOf(tree())
    }
    const read = vi.fn(async () => { leave(); return fresh }) // the page is left while the pop-up is open
    open(read)
    await vi.waitFor(() => { expect(read).toHaveBeenCalled() }, 3000)
    await new Promise((go) => { setTimeout(go, 20) })
    expect(vi.mocked(sign)).not.toHaveBeenCalled()
    expect([sent, acts]).toEqual([[], []])
    forget()
    vi.mocked(sign).mockRejectedValueOnce(new DOMException("needs a click", "NotAllowedError"))
    const text = open(async () => fresh)
    await vi.waitFor(() => { expect(text()).toContain(CLICK_AGAIN) }, 3000)
    expect(text()).not.toContain("The gesture was cancelled.")
    expect([sent, acts]).toEqual([[], []]) // as a cancelled gesture: neither step went on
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

  it("ends a mandate this browser signed from a fresh page too, and the row shows it (#1383)", async () => {
    saveMandate("hu-dion", "alpha", { coordinator: "web", until: Date.now() / 1000 + 86400, note: "", iat: 2 })
    const p = page(undefined) // no entry of the bridge stands, nothing picked: the select says the end already
    expect(p.text()).toContain("signed:") // the saved mandate stands in the row
    expect(p.text()).toContain("web")
    expect((p.button("Save with passkey")?.props as { disabled: boolean }).disabled).toBe(false)
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: null }]) })
    const stale = page(undefined) // an expired saved mandate is no end to pick from a fresh page
    expect((stale.button("Save with passkey")?.props as { disabled: boolean }).disabled).toBe(true)
  })

  it("an expired saved mandate alone does not enable the end", () => {
    saveMandate("hu-dion", "alpha", { coordinator: "web", until: Date.now() / 1000 - 10, note: "", iat: 2 })
    const p = page(undefined)
    expect((p.button("Save with passkey")?.props as { disabled: boolean }).disabled).toBe(true)
    expect(p.text()).not.toContain("signed:") // what ran out is not shown as standing
  })

  it("a cancelled gesture changes nothing: neither step goes on (#1383)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockImplementationOnce(
      () => Promise.reject(new DOMException("cancelled by the person", "NotAllowedError")))
    const p = page({ mandate: STANDING })
    p.pick("")
    ;(p.button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(p.button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => { expect(p.text()).toContain("The gesture was cancelled.") })
    expect(p.acts).toEqual([]) // the entry without a signature was not ended either
    expect(p.sent).toEqual([]) // nothing reached the trust subject
  })

  const click = (p: ReturnType<typeof page>, word: string): void => { (p.button(word)?.props as { onClick: () => void }).onClick() }
  const off = (p: ReturnType<typeof page>): boolean => (p.button("Save with passkey")?.props as { disabled: boolean }).disabled

  it("keeps an end whose record did not arrive to be signed again, after a reload too, until it arrives (#1383)", async () => {
    const net = { refuse: true }
    const p = page({ mandate: STANDING }, net) // this browser never signed the mandate: no saved copy
    p.pick("")
    click(p, "Save with passkey"); click(p, "Sign")
    await vi.waitFor(() => { expect(p.text()).toContain("was ended anyway") })
    expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: null }])
    expect(loadMandate("hu-dion", "alpha")).toBeNull()
    // the page as its `act` leaves it: the draft cleared, no entry any more
    const again = page(undefined, net)
    expect(off(again)).toBe(false)
    expect(again.text()).toContain(MANDATE_END_PENDING)
    click(again, "Save with passkey"); click(again, "Sign")
    await vi.waitFor(() => { expect(again.acts).toEqual([{ act: "agents", home: "alpha", mandate: null }]) })
    expect(again.sent).toEqual([]) // refused once more
    // a reload: a fresh page, the storage kept, nothing typed
    forget()
    net.refuse = false
    const fresh = page(undefined, net)
    expect(off(fresh)).toBe(false)
    expect(fresh.text()).toContain(MANDATE_END_PENDING)
    click(fresh, "Save with passkey"); click(fresh, "Sign")
    await vi.waitFor(() => { expect(fresh.acts).toEqual([{ act: "agents", home: "alpha", mandate: null }]) })
    const env = loads(new TextEncoder().encode(fresh.sent[0]?.envelope)) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ home: "alpha", coordinator: "" })
    // the end arrived: nothing is left to save
    const after = page(undefined)
    expect(off(after)).toBe(true)
    expect(after.text()).not.toContain(MANDATE_END_PENDING)
  })

  it("drops the end still to sign once a new mandate is signed, and after 30 days (#1383)", async () => {
    const now = Math.floor(Date.now() / 1000)
    noteEnd("hu-dion", "alpha", now)
    const p = page(undefined)
    expect(off(p)).toBe(false)
    p.pick("web")
    click(p, "Save with passkey"); click(p, "Sign")
    await vi.waitFor(() => { expect(p.sent).toHaveLength(1) })
    expect(endNoted("hu-dion", "alpha", now)).toBe(false)
    expect(p.text()).not.toContain(MANDATE_END_PENDING)
    noteEnd("hu-dion", "beta", now - MANDATE_TERM) // 30 days ago: it no longer counts
    expect(endNoted("hu-dion", "beta", now)).toBe(false)
    noteEnd("hu-dion", "alpha", now - MANDATE_TERM)
    // the mandate signed above is ended here, so only the note could keep the button on
    saveMandate("hu-dion", "alpha", { coordinator: "", until: now + 60, note: "", iat: now + 5 })
    const late = page(undefined)
    expect(off(late)).toBe(true)
    expect(late.text()).not.toContain(MANDATE_END_PENDING)
    noteEnd("hu-dion", "beta", now - MANDATE_TERM + 60)
    expect(endNoted("hu-dion", "beta", now)).toBe(true)
  })

  it("notes no end where the gesture was cancelled or the storage cannot be used (#1383)", async () => {
    const { sign } = await import("../trust/passkey")
    vi.mocked(sign).mockImplementationOnce(
      () => Promise.reject(new DOMException("cancelled by the person", "NotAllowedError")))
    const p = page({ mandate: STANDING })
    p.pick("")
    click(p, "Save with passkey"); click(p, "Sign")
    await vi.waitFor(() => { expect(p.text()).toContain("The gesture was cancelled.") })
    expect(endNoted("hu-dion", "alpha", Math.floor(Date.now() / 1000))).toBe(false)
    vi.stubGlobal("localStorage", {
      getItem: () => { throw new Error("no storage") }, setItem: () => { throw new Error("no storage") },
    })
    noteEnd("hu-dion", "alpha", Math.floor(Date.now() / 1000)) // throws nothing
    expect(endNoted("hu-dion", "alpha", Math.floor(Date.now() / 1000))).toBe(false)
    const bare = page(undefined)
    expect(off(bare)).toBe(true) // as before: nothing to save
    expect(bare.text()).not.toContain(MANDATE_END_PENDING)
  })

  it("takes the passkey call's own cancel as a cancel too: an end changes nothing (#1383)", async () => {
    const { sign, PasskeyError } = await import("../trust/passkey")
    vi.mocked(sign).mockImplementationOnce(() => Promise.reject(new PasskeyError("cancelled", "no gesture was made")))
    const p = page({ mandate: STANDING })
    p.pick("")
    click(p, "Save with passkey"); click(p, "Sign")
    await vi.waitFor(() => { expect(p.text()).toContain("no gesture was made") })
    expect(p.text()).not.toContain("was ended anyway")
    expect(p.acts).toEqual([]) // the entry without a signature was not ended
    expect(p.sent).toEqual([])
    expect(endNoted("hu-dion", "alpha", Math.floor(Date.now() / 1000))).toBe(false)
  })

  it("does not say sent where the session ended before the second step (#1383)", async () => {
    expect(actFailure(new SignedOutError())).toBe(SIGNED_OUT) // what the page's act answers then
    expect(actFailure(new Error("the console is down"))).toBe("the console is down")
    for (const [agents, pickHome, word] of [[{ mandate: STANDING }, "", "could not be ended"], [undefined, "web", "failed"]] as const) {
      forget()
      const api = { ...listing("b2xk"), trustSend: async () => {} } as unknown as ConsoleApi
      const home: HomeRecord = { name: "alpha", owner: "dion", public: true, ...(agents ? { agents } : {}) }
      let draft: AgentsDraft = {}
      const tree = () => all(render(() => CoordinationSettings({
        home, draft, setDraft: (patch: Partial<AgentsDraft>) => { draft = { ...draft, ...patch } },
        onAct: async () => actFailure(new SignedOutError()),
        by: { api, anchor: "hu-dion", view: VIEW }, homes: { own: ["web"], member: [] },
      })))
      const button = (w: string) => tree().find((e) => e.type === "button" && textOf(e.props.children).includes(w))
      const el = tree().find((e) => e.type === "select" && e.props["aria-label"] === "Whose coordinator gives tasks in alpha")
      ;((el as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value: pickHome } })
      ;(button("Save with passkey")?.props as { onClick: () => void }).onClick()
      ;(button("Sign")?.props as { onClick: () => void }).onClick()
      await vi.waitFor(() => { expect(textOf(tree())).toContain(`the entry without a signature ${word}: ${SIGNED_OUT}`) })
      expect(textOf(tree())).not.toContain("Sent.")
    }
  })

  it("says the entry was not ended either where both steps of an end fail (#1383)", async () => {
    const api = { ...listing("b2xk"), trustSend: async () => { throw new Error("the login service refused") } } as unknown as ConsoleApi
    const home: HomeRecord = { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } }
    let draft: AgentsDraft = {}
    const tree = () => all(render(() => CoordinationSettings({
      home, draft, setDraft: (patch: Partial<AgentsDraft>) => { draft = { ...draft, ...patch } },
      onAct: async () => "the console is down",
      by: { api, anchor: "hu-dion", view: VIEW }, homes: { own: ["web"], member: [] },
    })))
    const button = (word: string) => tree().find((e) => e.type === "button" && textOf(e.props.children).includes(word))
    const pick = (value: string) => {
      const el = tree().find((e) => e.type === "select" && e.props["aria-label"] === "Whose coordinator gives tasks in alpha")
      ;((el as unknown as { props: { onChange: (e: { target: { value: string } }) => void } })?.props.onChange)({ target: { value } })
    }
    pick("")
    ;(button("Save with passkey")?.props as { onClick: () => void }).onClick()
    ;(button("Sign")?.props as { onClick: () => void }).onClick()
    await vi.waitFor(() => {
      expect(textOf(tree())).toContain("The entry without a signature failed too")
      expect(textOf(tree())).toContain("Nothing was ended")
    })
    expect(textOf(tree())).not.toContain("was ended anyway")
  })

  it("says of removed passkeys what keeps the buttons off, not that the list is unread (#1383)", () => {
    const gone = { rp_id: "console.example", keys: [], removed: ["b2xk"] } as unknown as KeysView
    const home: HomeRecord = { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } }
    const tree = all(render(() => CoordinationSettings({
      home, draft: {}, setDraft: () => {}, onAct: () => {},
      by: { api: {} as unknown as ConsoleApi, anchor: "hu-dion", view: gone }, homes: { own: ["web"], member: [] },
    })))
    const title = (label: string) => (tree.find((e) => e.type === "button"
      && e.props["aria-label"] === label)?.props as { title?: string }).title
    expect(title("Save the mandate of alpha")).toContain("All your passkeys were removed")
    expect(title("End the mandate of alpha")).not.toContain("not read yet")
  })

  it("keeps the passkey's Save off while the home may not be saved; the login service's own way stays on (#1812)", () => {
    const gated = page({ mandate: STANDING }, { refuse: false }, true)
    expect(gated.button("Save with passkey")?.props).toMatchObject({ disabled: true, title: NO_RIGHT_TIP })
    // the button that ends a mandate is never disabled, also without an agent of hers in the home; the bus
    // can still refuse the signed end
    gated.pick("")
    expect(gated.button("Save with passkey")?.props.disabled).toBe(false)
    expect(gated.button("Save with passkey")?.props.title).toBeUndefined()
    // without a passkey the setting goes over the login service as today: the owner's right, never gated
    const acts: HomeAct[] = []
    const bare = { rp_id: "", keys: [], removed: [] } as unknown as KeysView
    const api = { ...listing("b2xk"), trustSend: async () => {} } as unknown as ConsoleApi
    const tree = () => all(render(() => CoordinationSettings({
      home: { name: "alpha", owner: "dion", public: true, agents: { mandate: STANDING } },
      draft: {}, setDraft: () => {}, onAct: (b) => { acts.push(b) },
      by: { api, anchor: "hu-dion", view: bare }, homes: { own: ["web"], member: [] }, noRight: true,
    })))
    const save = tree().find((e) => e.type === "button" && e.props["aria-label"] === "Save the mandate of alpha")
    ;(save?.props as { onClick: () => void }).onClick()
    expect(save?.props.disabled).toBe(false)
    expect(acts).toEqual([{ act: "agents", home: "alpha", mandate: { home: "web", until: UNTIL, note: "release" } }])
  })
})

/** Picks Yes or No of a switch of the pattern (`Coordinator`, `Reviewers`, RT-6.70 step 8). */
function choose(p: ReturnType<typeof page>, group: string, word: "Yes" | "No"): void {
  const set = p.tree().find((e) => e.type === "fieldset" && e.props["aria-label"] === `${group} of alpha`)
  const button = (set?.props.children as { props: { children: ReactNode; onClick: () => void } }[]).find((b) => textOf(b.props.children) === word)
  button?.props.onClick()
}

describe("RT-6.55 step 5 a passkey removed in another tab during the gesture, another one is left (#1768)", () => {
  const left = { ...VIEW, keys: [{ credential_id: "c2Vjb25k" }], removed: [{ credential_id: "b2xk", at: 1 }] } as unknown as KeysView
  const click = (p: ReturnType<typeof page>, word: string): void => { (p.button(word)?.props as { onClick: () => void }).onClick() }

  it("the mandate: nothing is sent or kept, and the page gets the new list", async () => {
    const p = page(undefined, { refuse: false, left })
    p.pick("web")
    click(p, "Save with passkey")
    click(p, "Sign")
    await vi.waitFor(() => { expect(p.text()).toContain(CHANGED_TEXT) })
    expect([p.sent, p.acts, p.seen, loadMandate("hu-dion", "alpha")]).toEqual([[], [], [left], null])
  })

  it("the list changed between opening and signing, the key that signs still on it: the send goes through, naming the same key", async () => {
    const changed = { ...VIEW, keys: [{ credential_id: "b2xk" }, { credential_id: "c2Vjb25k" }], removed: [] } as unknown as KeysView
    const p = page(undefined, { refuse: false, left: changed })
    p.pick("web")
    click(p, "Save with passkey")
    click(p, "Sign")
    await vi.waitFor(() => { expect(p.acts).toHaveLength(1) })
    expect(p.sent).toHaveLength(1)
    const env = loads(new TextEncoder().encode(p.sent[0]?.envelope)) as { object: string }
    const [, obj] = parse(unb64u(env.object))
    expect(obj).toMatchObject({ signer_key: "b2xk" })
    expect(p.seen).toEqual([]) // the key still listed: no new list is pushed to the page
  })

  it("the coordinator switch does the same", async () => {
    const p = page(undefined, { refuse: false, left })
    choose(p, "Coordinator", "No")
    choose(p, "Reviewers", "No")
    click(p, "Save with passkey")
    await vi.waitFor(() => { expect(p.text()).toContain(CHANGED_TEXT) })
    expect([p.sent, p.seen, loadPattern("hu-dion", "alpha")]).toEqual([[], [left], null])
  })
})

describe("RT-6.55 step 5 the key list cannot be read after the gesture (#1768)", () => {
  const click = (p: ReturnType<typeof page>, word: string): void => { (p.button(word)?.props as { onClick: () => void }).onClick() }
  const nowS = (): number => Math.floor(Date.now() / 1000)

  it("a mandate: nothing is sent, kept, noted or passed on to the login service, and a second click sends what was picked", async () => {
    const net = { refuse: false, unread: true }, p = page(undefined, net)
    p.pick("web")
    click(p, "Save with passkey")
    click(p, "Sign")
    await vi.waitFor(() => { expect(p.text()).toContain(KEYS_UNREAD) })
    expect([p.sent, p.acts, p.seen, loadMandate("hu-dion", "alpha"), endNoted("hu-dion", "alpha", nowS())]).toEqual([[], [], [], null, false])
    expect(p.text()).not.toContain(MANDATE_END_PENDING)
    net.unread = false
    click(p, "Save with passkey")
    click(p, "Sign")
    await vi.waitFor(() => { expect(p.acts).toHaveLength(1) })
    expect([p.sent.length, loadMandate("hu-dion", "alpha")?.coordinator]).toEqual([1, "web"])
  })

  it("the end of a mandate goes both ways", async () => {
    saveMandate("hu-dion", "alpha", { coordinator: "web", until: nowS() + 5 * 86400, note: "", iat: nowS() - 5 })
    const p = page(undefined, { refuse: false, unread: true })
    click(p, "Save with passkey")
    click(p, "Sign")
    await vi.waitFor(() => { expect(p.acts).toHaveLength(1) })
    expect([p.sent.length, loadMandate("hu-dion", "alpha")?.coordinator, endNoted("hu-dion", "alpha", nowS())]).toEqual([1, "", false])
  })

  it("the coordinator switch keeps what is picked, and a second click sends it", async () => {
    const net = { refuse: false, unread: true }, p = page(undefined, net)
    choose(p, "Coordinator", "No")
    choose(p, "Reviewers", "No")
    click(p, "Save with passkey")
    await vi.waitFor(() => { expect(p.text()).toContain(KEYS_UNREAD) })
    expect([p.sent, p.seen, loadPattern("hu-dion", "alpha")]).toEqual([[], [], null])
    net.unread = false
    click(p, "Save with passkey")
    await vi.waitFor(() => { expect(loadPattern("hu-dion", "alpha")?.pattern).toBe("ad-hoc") })
    expect(p.sent).toHaveLength(1)
  })
})

describe("RT-6.55 step 5 a mandate whose passkey was removed (#1768)", () => {
  const NOW = Math.floor(Date.now() / 1000), at = NOW + 40 // above this browser's clock
  const day = new Date((NOW + 9 * 86400) * 1000).toISOString().slice(0, 10), until = Date.parse(`${day}T00:00:00Z`) / 1000
  const lost = new Map([["alpha", at]])
  const SIGN = "Sign: the mandate of alpha"
  const kept = (over: Partial<SavedMandate> = {}): void => { saveMandate("hu-dion", "alpha", { coordinator: "web", until, note: "release", iat: at, ...over }) }
  const click = (p: ReturnType<typeof page>, word: string): void => { (p.button(word)?.props as { onClick: () => void }).onClick() }

  it("says so instead of the signed one, and \"Sign\" fills the fields to sign it anew to the same end date", async () => {
    kept()
    expect(page().text()).toContain("signed: ")
    const p = page(undefined, undefined, undefined, lost)
    expect(p.text()).not.toContain("signed: ")
    expect(p.text()).toContain("of web: passkey removed")
    expect(p.button("Save with passkey")?.props.disabled).toBe(true) // nothing stands that could be ended
    click(p, "Sign")
    expect(p.text()).not.toContain("passkey removed")
    click(p, "Save with passkey")
    click(p, "Sign")
    await vi.waitFor(() => { expect(p.acts).toEqual([{ act: "agents", home: "alpha", mandate: { home: "web", until: day, note: "release" } }]) })
    expect(loadMandate("hu-dion", "alpha")).toEqual({ coordinator: "web", until, note: "release", iat: at + 1 })
    expect(page(undefined, undefined, undefined, lost).text()).toContain("signed: ")
  })

  it("the next number is above the removed one's, also where this browser keeps no copy", async () => {
    const p = page({ mandate: { ...STANDING, until: day } }, undefined, undefined, lost)
    click(p, "Save with passkey")
    click(p, "Sign")
    await vi.waitFor(() => { expect(loadMandate("hu-dion", "alpha")?.iat).toBe(at + 1) })
  })

  it("a standing entry is \"not signed\" then, and its own fields sign it", () => {
    kept()
    const standing = { mandate: { ...STANDING, until: day } }
    expect(page(standing).text()).not.toContain("not signed")
    const p = page(standing, undefined, undefined, lost)
    expect(p.text()).toContain("not signed")
    expect(p.text()).not.toContain("passkey removed")
  })

  it("\"Sign\" stays off while the home may not be saved", () => {
    kept()
    const sign = all(page(undefined, undefined, true, lost).button("Sign"))[0]
    expect(sign?.props).toMatchObject({ "aria-label": SIGN, disabled: true, title: NO_RIGHT_TIP })
  })

  it("offers no new signature for one that the person ended here, and asks for no end of it any more", () => {
    kept()
    noteEnd("hu-dion", "alpha", at)
    expect(page().text()).toContain(MANDATE_END_PENDING) // while its passkey counts
    const p = page(undefined, undefined, undefined, lost)
    expect(p.text()).not.toContain("passkey removed")
    expect(p.text()).not.toContain(MANDATE_END_PENDING)
    expect(p.button("Save with passkey")?.props.disabled).toBe(true)
  })

  it.each([
    ["another passkey signed the newest one", new Map([["beta", at]])], ["the own records were not read", undefined],
  ])("goes on asking for the end where %s", (_why, which) => {
    kept()
    noteEnd("hu-dion", "alpha", at)
    const p = page(undefined, undefined, undefined, which)
    expect(p.text()).toContain(MANDATE_END_PENDING)
    expect(p.button("Save with passkey")?.props.disabled).toBe(false)
  })

  it("asks for the end of a mandate signed here after the removed one", () => {
    kept({ iat: at + 1 })
    noteEnd("hu-dion", "alpha", at + 1)
    expect(page(undefined, undefined, undefined, lost).text()).toContain(MANDATE_END_PENDING)
  })

  it.each([["an end", { coordinator: "", note: "" }], ["a copy of an older record", { iat: at - 1 }], ["one past its end date", { until: NOW - 1 }],
    ["one that ends later today", { until: NOW - NOW % 86400 + 86399 }]])("says nothing of %s", (_what, over) => {
    kept(over)
    const text = page(undefined, undefined, undefined, lost).text()
    expect(text).not.toContain("passkey removed")
    expect(text).not.toContain("signed: ")
  })
})
