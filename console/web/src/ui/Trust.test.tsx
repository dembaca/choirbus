import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { TrustRefused, type AgentCard, type Operator } from "../api/types"
import { forgetAdded, loadAdded, recordAdded } from "./TrustParts"
import { failureText, INIT_TEXT, trustHomes, trustOn, TrustPanel, TrustSection, versionAtLeast, TRUST_FROM } from "./Trust"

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
    for (const t of ["Your key at a host", "invite a person", "Renew or take away", "Add another key", "Remove a lost key", "Accept an invitation", "Not offered for b", "choirbus-trust init"]) {
      expect(on).toContain(t)
    }
    expect(INIT_TEXT).toContain("0.120.0")
    expect(on).toContain("Your anchor")
    expect(on).toContain("value=\"ann\"")
  })

  it("offers acceptance and leaving to a member who owns no home and has no agent on a new host", () => {
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[]} homes={[]} member={["web"]} />)
    expect(html).toContain("Accept an invitation")
    expect(html).not.toContain("Your key at a host")
  })

  it("shows the owner-key's anchor read-only, from the login", () => {
    const on = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.120.0")]} homes={["a"]} />)
    expect(on).toMatch(/<input[^>]*value="ann"[^>]*readonly=""|<input[^>]*readonly=""[^>]*value="ann"/)
  })

  it("offers a home the person owns on the owner side only, not again as a member home", () => {
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.120.0")]} homes={["a"]} member={["a", "m"]} />)
    const keys = html.slice(html.indexOf("Add another key"), html.indexOf("Remove a lost key"))
    expect(keys.match(/<option[^>]*>a<\/option>/g)).toHaveLength(1)
    expect(keys).toContain(">m</option>")
  })

  it("offers another key to a member too, for their own home", () => {
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[]} homes={[]} member={["web"]} />)
    expect(html).toContain("Add another key")
    expect(html).toMatch(/<option value="0"[^>]*>web<\/option>/)
    expect(html).toContain("Remove a lost key")
  })

  it("keeps the keys this browser signed in, to offer them for removal, and forgets one once its removal is sent", () => {
    const store = new Map<string, string>()
    vi.stubGlobal("localStorage", { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v) }, removeItem: (k: string) => { store.delete(k) } })
    expect(loadAdded("ann")).toEqual([])
    recordAdded("ann", { cred: "cGhvbmU", label: "phone" })
    recordAdded("ann", { cred: "a2V5", label: "key" })
    recordAdded("ann", { cred: "cGhvbmU", label: "phone 2" }) // the same id again replaces
    expect(loadAdded("ann")).toEqual([{ cred: "a2V5", label: "key" }, { cred: "cGhvbmU", label: "phone 2" }])
    expect(loadAdded("bob")).toEqual([])
    forgetAdded("ann", "a2V5")
    expect(loadAdded("ann")).toEqual([{ cred: "cGhvbmU", label: "phone 2" }])
    store.set("cb.trust.added.ann", "not json")
    expect(loadAdded("ann")).toEqual([])
  })

  it("lists a key added from this browser in the removal step, and never the key that would sign", () => {
    const store = new Map<string, string>([
      ["cb.trust.key.ann", JSON.stringify({ cred: "b3duZXI", pub: "cHVi", alg: "ES256", label: "laptop" })],
      ["cb.trust.added.ann", JSON.stringify([{ cred: "cGhvbmU", label: "old phone" }, { cred: "b3duZXI", label: "laptop" }])],
    ])
    vi.stubGlobal("localStorage", { getItem: (k: string) => store.get(k) ?? null, setItem: () => undefined, removeItem: () => undefined })
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.120.0")]} homes={["a"]} />)
    const lost = html.slice(html.indexOf("Remove a lost key"), html.indexOf("Accept an invitation"))
    expect(lost).toContain(">old phone</option>")
    expect(lost).not.toContain(">laptop</option>")
    expect(lost).toContain("Remove key")
  })

  it("waits for the login's anchor and never falls back to the login name", () => {
    const noAnchor = { ...me, anchor: undefined, username: "ann-login" }
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={noAnchor} cards={[card("a", "0.120.0", "ann-login")]} homes={["a"]} />)
    expect(html).toContain("anchor is not known yet")
    expect(html).not.toContain("Your key at a host")
  })

  it("shows the section to an operator with homes behind the flag, and to nobody else", () => {
    const data = { owned: [{ name: "a" }], offered: [], names: {}, join: {} } as never
    const cards = [card("a", "0.120.0")]
    const show = (who: Operator, d: unknown = data) => renderToStaticMarkup(<TrustSection api={mockApi()} me={who} cards={cards} data={d as never} />)
    expect(show(me)).toBe("") // no flag
    vi.stubGlobal("location", { search: "?trust=1", hostname: "console.example", origin: "https://console.example" })
    expect(trustOn()).toBe(true)
    expect(show(me)).toContain("People your agents trust")
    expect(show({ ...me, operator: false })).toBe("") // a person outside the operators group, no home they belong to
    expect(show(me, null)).toBe("")
    // ... with a home they are a member of: the member's side only, no owner step and no talk of agents
    const outsider = show({ ...me, operator: false }, { ...(data as object), member: [{ name: "web" }] })
    expect(outsider).toContain("Accept an invitation")
    expect(outsider).toContain("Add another key")
    expect(outsider).not.toContain("Your key at a host")
    expect(outsider).not.toContain("invite a person")
    expect(outsider).not.toContain("No agent of yours runs")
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
