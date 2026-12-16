import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { TrustRefused, type AgentCard, type Operator } from "../api/types"
import * as trust from "./Trust"
import { failureText, INIT_TEXT, trustHomeNames, trustHomes, TrustPanel, TrustSection, versionAtLeast, TRUST_FROM } from "./Trust"

const card = (home: string, version: string, owner = "ann") => ({ home, version, for: owner }) as AgentCard
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [], build: { version: null, commit: null } } as unknown as Operator

afterEach(() => { vi.unstubAllGlobals() })

describe("RT-6.52 the Manage page's trust actions", () => {
  it("offers them only for hosts of 0.120.0 or later", () => {
    expect(versionAtLeast("0.120.0")).toBe(true)
    expect(versionAtLeast("0.121.3")).toBe(true)
    expect(versionAtLeast("1.0.0")).toBe(true)
    expect(versionAtLeast("0.119.9")).toBe(false)
    expect(versionAtLeast("")).toBe(false)
    expect(versionAtLeast("0.120.0-rc1")).toBe(false)
  })

  it("counts only the person's own agents on a host that reads the carrier", () => {
    const cards = [card("a", "0.120.0"), card("b", "0.118.0"), card("c", "0.121.0", "bob")]
    expect(trustHomes(cards, ["a", "b", "c", "d"], "ann")).toEqual({ ready: ["a"], old: ["b", "c", "d"] })
    expect(trustHomes(undefined, ["a"], "ann")).toEqual({ ready: [], old: ["a"] })
  })

  it("says so for older hosts and shows the steps for newer ones, naming the anchor and the init it needs", () => {
    const old = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.118.0")]} homes={["a"]} />)
    expect(old).toContain(`${TRUST_FROM} or later`)
    expect(old).not.toContain("Your key at a host")
    const on = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.120.0")]} homes={["a", "b"]} />)
    for (const t of ["Your key at a host", "Add another key", "Remove a lost key", "Not offered for b", "choirbus-trust init"]) {
      expect(on).toContain(t)
    }
    // inviting other persons is gone (ADR-024's amendment of 2026-12-15): no step of it is left
    for (const t of ["invite a person", "Renew or take away", "Accept an invitation", "Withdraw from", "People your agents trust"]) {
      expect(on).not.toContain(t)
    }
    expect(INIT_TEXT).toContain("0.120.0")
    expect(on).toContain("Your anchor")
    expect(on).toContain("value=\"ann\"")
  })

  it("RT-6.55 shows \"Your keys\" in the place of the host steps only while an agent of the person's own runs 0.125.0", () => {
    const on = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.125.0")]} homes={["a"]} />)
    expect(on).toContain("Your keys")
    for (const t of ["Your key at a host", "Add another key", "Remove a lost key", "choirbus-trust init"]) expect(on).not.toContain(t)
    const other = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.125.0", "bob")]} homes={["a"]} />)
    expect(other).not.toContain("Your keys")
    expect(trust.KEYS_FROM).toBe("0.125.0")
  })

  it("RT-6.55 shows both parts for a home with 0.125.0 and one with 0.123.0: \"Your keys\" and the host steps of the older one", () => {
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("new", "0.125.0"), card("old", "0.123.0")]} homes={["new", "old"]} />)
    expect(html).toContain("Your keys")
    expect(html).toContain("Your key at a host")
    const steps = html.slice(html.indexOf("Your key at a host"))
    expect(steps).toContain(">old</option>")
    expect(steps).not.toContain(">new</option>")
  })

  it("shows the owner-key's anchor read-only, from the login", () => {
    const on = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.120.0")]} homes={["a"]} />)
    expect(on).toMatch(/<input[^>]*value="ann"[^>]*readonly=""|<input[^>]*readonly=""[^>]*value="ann"/)
  })

  it("lists a key added from this browser in the removal step, marks a sent one, and never lists the key that would sign", () => {
    const store = new Map<string, string>([
      ["cb.trust.key.ann", JSON.stringify({ cred: "b3duZXI", pub: "cHVi", alg: "ES256", label: "laptop" })],
      ["cb.trust.added.ann", JSON.stringify([
        { cred: "cGhvbmU", label: "old phone", home: "a", side: "owner" },
        { cred: "a2V5", label: "usb key", home: "a", side: "owner", sent: true },
        { cred: "b3duZXI", label: "laptop", home: "a", side: "owner" },
        { cred: "b3RoZXI", label: "other home", home: "b", side: "owner" }])],
    ])
    vi.stubGlobal("localStorage", { getItem: (k: string) => store.get(k) ?? null, setItem: () => undefined, removeItem: () => undefined })
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.120.0")]} homes={["a"]} />)
    const lost = html.slice(html.indexOf("Remove a lost key"))
    expect(lost).toContain(">old phone</option>")
    expect(lost).toContain(">usb key (removal sent)</option>")
    expect(lost).not.toContain(">laptop</option>")
    expect(lost).not.toContain("other home")
    expect(lost).toContain("Remove key")
    expect(lost).toContain("still waiting")
  })

  it("waits for the login's anchor and never falls back to the login name", () => {
    const noAnchor = { ...me, anchor: undefined, username: "ann-login" }
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={noAnchor} cards={[card("a", "0.120.0", "ann-login")]} homes={["a"]} />)
    expect(html).toContain("anchor is not known yet")
    expect(html).not.toContain("Your key at a host")
  })

  it("shows the section without a flag to everyone with a home, and to nobody without one", () => {
    const data = { owned: [{ name: "a" }], offered: [], names: {}, join: {} } as never
    const cards = [card("a", "0.120.0")]
    const show = (who: Operator, d: unknown = data) => renderToStaticMarkup(<TrustSection api={mockApi()} me={who} cards={cards} data={d as never} />)
    expect("trustOn" in trust).toBe(false) // `?trust=1` and localStorage["cb.trust"] are gone
    expect(show(me)).toContain("Your key at a host")
    expect(show(me, null)).toBe("")
    expect(show(me, { owned: [], offered: [], names: {}, join: {} })).toBe("")
    expect(show({ ...me, operator: false }, { owned: [], offered: [], names: {}, join: {} })).toBe("")
  })

  it("offers an operator a home they only belong to when an agent of theirs runs there", () => {
    const data = { owned: [{ name: "a" }], member: [{ name: "team" }, { name: "idle" }], offered: [], names: {}, join: {} } as never
    const html = renderToStaticMarkup(<TrustSection api={mockApi()} me={me} cards={[card("team", "0.123.0")]} data={data} />)
    expect(html).toMatch(/<option[^>]*>team<\/option>/)
    expect(html).toContain("Not offered for a, idle")
  })

  it("lets a person outside the operators group pin their own key: every home of theirs, and the bus decides", () => {
    // RT-6.52 step 10a: such a person sees no agent cards, so the page cannot tell where an agent of theirs
    // runs; the login service's send-only credential holds only the homes of their own agents
    const data = { owned: [], member: [{ name: "web" }], offered: [], names: {}, join: {} } as never
    const html = renderToStaticMarkup(<TrustSection api={mockApi()} me={{ ...me, operator: false }} cards={undefined} data={data} />)
    for (const t of ["Your key at a host", "Add another key", "Remove a lost key", "the bus refuses any other"]) expect(html).toContain(t)
    expect(html).toMatch(/<option[^>]*>web<\/option>/)
    expect(html).not.toContain("No agent of yours runs")
    expect(html).not.toContain("Accept an invitation")
  })

  it("asks for a fresh login when the window is over", () => {
    const stale = { ...me, loginFreshUntil: Date.now() - 1, freshLogin: "/login?fresh=1" }
    expect(renderToStaticMarkup(<TrustPanel api={mockApi()} me={stale} cards={[]} homes={[]} />)).toContain("/login?fresh=1")
  })

  it("words each refusal and never the server's guess", () => {
    expect(failureText(new TrustRefused("login_stale", 403))).toContain("older than 10 minutes")
    expect(failureText(new TrustRefused("refused", 403))).toContain("no right")
    expect(failureText(new TrustRefused("odd", 500))).toContain("odd")
  })
})

describe("RT-6.50 step 4 the key panes offer no retired home", () => {
  it("names the own and the member homes that are not retired, once each", () => {
    const data = {
      owned: [{ name: "a", owner: "u", public: false }, { name: "gone", owner: "u", public: false, retired: true }],
      member: [{ name: "b", owner: "v", state: "active" }, { name: "old", owner: "v", state: "retired" },
        { name: "a", owner: "v", state: "halted" }],
      offered: [], names: {}, join: {},
    } as unknown as Parameters<typeof trustHomeNames>[0]
    expect(trustHomeNames(data)).toEqual(["a", "b"])
    expect(trustHomeNames({ ...data, owned: [], member: undefined })).toEqual([])
  })
})
