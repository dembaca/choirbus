import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import { TrustRefused, type AgentCard, type Operator } from "../api/types"
import * as trust from "./Trust"
import { useApprovals } from "./useApprovals"
import { useForeign } from "./useForeign"
import { useSettingsSigning } from "./useSettingsSigning"
import { ownFound } from "./ownInTest"
import { failureText, keysHomes, trustHomeNames, TrustPanel, TrustSection, versionAtLeast } from "./Trust"

const card = (home: string, version: string, owner = "ann") => ({ home, version, for: owner }) as AgentCard
function Section(props: Omit<Parameters<typeof TrustSection>[0], "a" | "f" | "s">) {
  const a = useApprovals({ own: ownFound, api: props.api, me: props.me, data: props.data })
  const f = useForeign({ own: ownFound, api: props.api, me: props.me, data: props.data, view: a.view })
  return <TrustSection a={a} f={f} s={useSettingsSigning(a, f)} {...props} />
}
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [], build: { version: null, commit: null } } as unknown as Operator

describe("RT-6.55 the Manage page's keys: the key list only (ADR-038)", () => {
  it("counts a host from 0.125.0 on, as x.y.z only", () => {
    expect(versionAtLeast("0.125.0")).toBe(true)
    expect(versionAtLeast("1.0.0")).toBe(true)
    expect(versionAtLeast("0.124.9")).toBe(false)
    expect(versionAtLeast("")).toBe(false)
    expect(versionAtLeast("0.125.0-rc1")).toBe(false)
    expect(trust.KEYS_FROM).toBe("0.125.0")
  })

  it("counts only the person's own agents on a host that reads the key list", () => {
    const cards = [card("a", "0.125.0"), card("b", "0.123.0"), card("c", "0.130.0", "bob")]
    expect(keysHomes(cards, ["a", "b", "c", "d"], "ann")).toEqual(["a"])
    expect(keysHomes(undefined, ["a"], "ann")).toEqual([])
  })

  it("shows \"Your Passkeys\" and none of the host steps: no key at a host, no other key, no lost key, no host command", () => {
    for (const v of ["0.125.0", "0.123.0"]) {
      const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", v)]} homes={["a"]} />)
      expect(html).toContain("Your Passkeys")
      for (const t of ["Your key at a host", "Add another key", "Remove a lost key", "choirbus-trust", "Code from the host",
        "invite a person", "Accept an invitation", "People your agents trust"]) expect(html).not.toContain(t)
    }
  })

  it("tells an operator when no agent of theirs runs a host that reads the list yet", () => {
    const old = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.123.0"), card("b", "0.130.0", "bob")]} homes={["a", "b"]} />)
    expect(old).toContain("No agent of yours runs 0.125.0 or later yet")
    const on = renderToStaticMarkup(<TrustPanel api={mockApi()} me={me} cards={[card("a", "0.130.0")]} homes={["a"]} />)
    expect(on).not.toContain("No agent of yours runs")
  })

  it("waits for the login's anchor and never falls back to the login name", () => {
    const noAnchor = { ...me, anchor: undefined, username: "ann-login" }
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={noAnchor} cards={[card("a", "0.130.0", "ann-login")]} homes={["a"]} />)
    expect(html).toContain("anchor is not known yet")
    expect(html).not.toContain("Your Passkeys")
  })

  it("shows the section without a flag to everyone with a home, also outside the operators group, and to nobody without one", () => {
    const data = { owned: [{ name: "a" }], offered: [], names: {}, join: {} } as never
    const show = (who: Operator, d: unknown = data) => renderToStaticMarkup(<Section api={mockApi()} me={who} cards={[card("a", "0.130.0")]} data={d as never} />)
    expect("trustOn" in trust).toBe(false) // `?trust=1` and localStorage["cb.trust"] are gone
    expect(show(me)).toContain("Your Passkeys")
    const outside = renderToStaticMarkup(<Section api={mockApi()} me={{ ...me, operator: false }} cards={undefined}
      data={{ owned: [], member: [{ name: "web" }], offered: [], names: {}, join: {} } as never} />)
    expect(outside).toContain("Your Passkeys")
    expect(outside).not.toContain("No agent of yours runs") // such a person sees no agent cards
    expect(show(me, null)).toBe("")
    expect(show(me, { owned: [], offered: [], names: {}, join: {} })).toBe("")
  })

  it("keeps Add passkey when the window is over, without a notice: the click opens the fresh login (#1594)", () => {
    const stale = { ...me, loginFreshUntil: Date.now() - 1, freshLogin: "/login?fresh=1" }
    const html = renderToStaticMarkup(<TrustPanel api={mockApi()} me={stale} cards={[]} homes={[]} />)
    expect(html).toContain("Add passkey")
    expect(html).not.toContain("/login?fresh=1")
    expect(html).not.toContain("10 minutes")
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
