import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { mockApi } from "../api/mock"
import { TrustRefused, type HomesAnswer, type KeysView, type Operator } from "../api/types"
import { loadFollows, saveFollow, type SavedFollow } from "../trust/followStore"
import { sign } from "../trust/passkey"
import { loads, unb64u } from "../trust/signedobj"
import { keyState } from "../trust/unsigned"
import { settingOfRecord } from "./foreignState"
import { forget, pageGlobals, render as renderHook } from "./hookTestHelper"
import { dueItems, useSignAll, type SignAllIn } from "./useSignAll"

const NOW = Math.floor(Date.now() / 1000)
const DAY = 86400
const NONE: KeysView = { rp_id: "console.example", origin: "https://console.example", keys: [], removed: [] }
const LISTED: KeysView = { ...NONE, keys: [{ credential_id: "b2xk", alg: "ES256", public_key: "cHVi", label: "laptop", added: 1 }] }
const member = (name: string, owner = "erin") => ({ name, owner: `s-${owner}`, owner_anchor: owner, state: "active" as const })
const data = {
  owned: [{ name: "garden", public: false }], member: [member("recipes"), member("docs", "carol")], offered: [],
  names: { s1: "Bob Smith" }, member_anchors: { s1: "bob.smith" },
} as unknown as HomesAnswer
const follow = (patch: Partial<SavedFollow> = {}): SavedFollow => ({
  on: true, whose: "owner", sandboxed: true, repo: "github.com/acme/*", hosts: "", until: NOW + 80 * DAY, owner: "erin", unsigned: true, ...patch,
})
const record = {
  default: "approved", homes: [{ home: "garden", level: "approved", people: ["bob.smith"] }, { home: "recipes", level: "nobody", people: [] }],
  own: ["recipes"], until: NOW + 30 * DAY, iat: NOW, envelope: "{}", exp: NOW + 7 * DAY, took: ["garden"], old: {}, failed: [], unsigned: true,
} as const

const signLast = vi.fn()
const foreign = (saved: object | null = record) =>
  ({ saved, base: settingOfRecord(saved as never), now: NOW, signLast }) as unknown as SignAllIn["foreign"]
const trustSend = vi.fn(async (_: { home: string; envelope: string }) => {})
const me = { username: "ann", anchor: "ann", freshLogin: "/login?fresh=1", loginFreshUntil: Date.now() + 600_000 } as unknown as Operator

function input(patch: Partial<SignAllIn> = {}): SignAllIn {
  const view = patch.view === undefined ? LISTED : patch.view
  return { api: { ...mockApi(), trustSend }, me, data, view, keys: keyState(view, null), follows: loadFollows("ann"), foreign: foreign(), ...patch }
}
const render = (patch: Partial<SignAllIn> = {}) => renderHook(() => useSignAll(input(patch)))

beforeEach(() => {
  forget()
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
  saveFollow("ann", "recipes", follow())
  saveFollow("ann", "docs", follow({ owner: "carol" }))
  signLast.mockResolvedValue({ saved: { took: ["garden"], until: NOW + 31 * DAY }, problem: null, login: null })
})
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks() })

describe("RT-6.64 step 8: which settings wait for a signature", () => {
  it("one row per record: each follow, then the foreign requests with every home", () => {
    expect(dueItems(input(), NOW).map((i) => [i.id, i.on, i.lines])).toEqual([
      ["follow recipes", false, [{ home: "recipes", text: "Coordinator" }]],
      ["follow docs", false, [{ home: "docs", text: "Coordinator" }]],
      ["foreign", true, [{ home: "garden", text: "People I approve: Bob Smith" }, { home: "recipes", text: "Nobody" }, { home: "docs", text: "People I approve" }]],
    ])
  })

  it("none without a passkey to sign with, whatever the reason", () => {
    for (const view of [NONE, null, { ...NONE, removed: [{ credential_id: "x", at: 1 }] }]) expect(dueItems(input({ view }), NOW)).toEqual([])
  })

  it.each<[string, Partial<SavedFollow>]>([
    ["a signed one", { unsigned: undefined }], ["the end of a follow", { on: false }], ["one that ran out", { until: NOW }],
    ["one for an owner before this one", { owner: "zoe" }],
  ])("not %s", (_why, patch) => {
    expect(dueItems(input({ follows: { recipes: follow(patch) }, foreign: foreign(null) }), NOW)).toEqual([])
  })

  it("not foreign requests that are signed, ran out, or that this browser does not know", () => {
    for (const saved of [{ ...record, unsigned: undefined }, { ...record, until: NOW }, null]) {
      expect(dueItems(input({ follows: {}, foreign: foreign(saved) }), NOW)).toEqual([])
    }
  })
})

describe("RT-6.64 step 8: the dialog", () => {
  it("opens right after the first passkey was added", () => {
    render({ view: null })
    render({ view: NONE })
    expect(render({ view: NONE }).run).toBeNull()
    render()
    expect(render().run?.rows).toHaveLength(3)
  })

  it("after Later, and on a later visit, only the box's Sign opens it", () => {
    render({ view: NONE })
    render()
    render().act.later()
    expect([render().run, render().due]).toEqual([null, 3])
    forget() // the page opened anew
    render({ view: null })
    render()
    expect([render().run, render().due]).toEqual([null, 3])
    render().open()
    expect(render().run?.rows).toHaveLength(3)
  })

  it("does not open where nothing is unsigned", () => {
    const quiet = { follows: {}, foreign: foreign(null) }
    render({ view: NONE, ...quiet })
    render(quiet)
    expect(render(quiet).run).toBeNull()
  })

  it("signs each follow as it was set, for the full term of a signed one, and the foreign requests whole", async () => {
    render().open()
    render().act.sign()
    await vi.waitFor(() => { expect(render().busy).toBe(false) })
    expect(render().run?.rows.map((r) => r.state)).toEqual(["ok", "ok", "ok"])
    expect(sign).toHaveBeenCalledTimes(2)
    expect(signLast).toHaveBeenCalledTimes(1)
    const env = loads(new TextEncoder().encode(trustSend.mock.calls[0][0].envelope)) as { object: string; proofs: object }
    const obj = loads(unb64u(env.object)) as Record<string, unknown>
    expect(Object.keys(env.proofs)).toEqual(["assertion"])
    expect(obj).toMatchObject({ kind: "follow", signer_key: "b2xk", home: "recipes", persons: ["erin"], repo: "github.com/acme/*" })
    expect(Number(obj.until) - Number(obj.iat)).toBe(90 * DAY)
    expect(loadFollows("ann").recipes.unsigned).toBeUndefined()
    expect(dueItems(input({ foreign: foreign(null) }), NOW)).toEqual([])
  })

  it("asks for Log in again before a gesture once the login is too old", async () => {
    const old = { ...me, loginFreshUntil: Date.now() - 1 }
    render({ me: old }).open()
    render({ me: old }).act.sign()
    await vi.waitFor(() => { expect(render().busy).toBe(false) })
    expect(render().run).toMatchObject({ login: "/login?fresh=1" })
    expect(sign).not.toHaveBeenCalled()
  })

  it("a refused send leaves the follow unsigned and is said on its row", async () => {
    trustSend.mockRejectedValueOnce(new TrustRefused("refused", 403))
    render().open()
    render().act.sign()
    await vi.waitFor(() => { expect(render().busy).toBe(false) })
    expect(render().run?.rows.map((r) => r.state)).toEqual(["refused", "ok", "ok"])
    expect([loadFollows("ann").recipes.unsigned, loadFollows("ann").docs.unsigned]).toEqual([true, undefined])
  })

  it.each([
    ["no home took it", { saved: { took: [], until: 1 }, problem: "The bus refused it", login: null }, "refused", null],
    ["it was not signed", { saved: null, problem: "A newer setting is known here.", login: null }, "refused", null],
    ["the login ran out", { saved: { took: [], until: 1 }, problem: "old", login: "/login?fresh=1" }, "open", "/login?fresh=1"],
  ])("the foreign requests' row where %s", async (_why, got, state, login) => {
    signLast.mockResolvedValue(got)
    render({ follows: {} }).open()
    render().act.sign()
    await vi.waitFor(() => { expect(render().busy).toBe(false) })
    expect(render().run?.rows[0].state).toBe(state)
    expect(render().run?.login).toBe(login)
  })

  it("after Later a gesture that still ends shows nothing and starts no other", async () => {
    render().open()
    render().act.sign()
    render().act.later()
    await vi.waitFor(() => { expect(render().busy).toBe(false) })
    expect(render().run).toBeNull()
    expect(sign).toHaveBeenCalledTimes(1)
  })
})
