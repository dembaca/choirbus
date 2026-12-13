import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import { TrustRefused, type AgentCard, type Operator } from "../api/types"
import { failureText, trustHomes, TrustPanel, versionAtLeast, TRUST_FROM } from "./Trust"

const card = (home: string, version: string) => ({ home, version }) as AgentCard
const me = { username: "ann", displayName: "Ann", groups: [], build: { version: null, commit: null } } as unknown as Operator

describe("RT-6.52 the Manage page's trust actions", () => {
  it("offers them only for hosts of 0.120.0 or later", () => {
    expect(versionAtLeast("0.120.0")).toBe(true)
    expect(versionAtLeast("0.121.3")).toBe(true)
    expect(versionAtLeast("1.0.0")).toBe(true)
    expect(versionAtLeast("0.119.9")).toBe(false)
    expect(versionAtLeast("")).toBe(false)
    expect(versionAtLeast("0.120.0-rc1")).toBe(false)
    expect(trustHomes([card("a", "0.120.0"), card("b", "0.118.0")], ["a", "b", "c"])).toEqual({ ready: ["a"], old: ["b", "c"] })
    expect(trustHomes(undefined, ["a"])).toEqual({ ready: [], old: ["a"] })
  })

  it("says so for older hosts and shows the two steps for newer ones", () => {
    const old = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.118.0")]} homes={["a"]} />)
    expect(old).toContain(`${TRUST_FROM} or later`)
    expect(old).not.toContain("Your key at a host")
    const on = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.120.0")]} homes={["a", "b"]} />)
    expect(on).toContain("Your key at a host")
    expect(on).toContain("Invite a person")
    expect(on).toContain("Not offered for b")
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
