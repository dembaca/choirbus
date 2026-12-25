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
import { CLOSED_POLL_MS, FRESH_NOTES } from "./freshLogin"
import { forget, pageGlobals, render as renderHook } from "./hookTestHelper"
import { popUpWindow } from "./popUpTestHelper"
import { footOf } from "./signRun"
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
  return { api: { ...mockApi(), trustSend }, me, data, view, keys: keyState(view, null), follows: loadFollows("ann"), foreign: foreign(), onMe: undefined, ...patch }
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

  it("a refused send leaves the follow unsigned and is said on its row", async () => {
    trustSend.mockRejectedValueOnce(new TrustRefused("refused", 403))
    render().open()
    render().act.sign()
    await vi.waitFor(() => { expect(render().busy).toBe(false) })
    expect(render().run?.rows.map((r) => r.state)).toEqual(["refused", "ok", "ok"])
    expect([loadFollows("ann").recipes.unsigned, loadFollows("ann").docs.unsigned]).toEqual([true, undefined])
  })

  it.each([
    ["no home took it", { saved: { took: [], until: 1 }, problem: "The bus refused it", login: null }, "refused", false],
    ["it was not signed", { saved: null, problem: "A newer setting is known here.", login: null }, "refused", false],
    ["the login ran out", { saved: { took: [], until: 1 }, problem: "old", login: "/login?fresh=1" }, "open", true],
  ])("the foreign requests' row where %s", async (_why, got, state, stale) => {
    signLast.mockResolvedValue(got)
    render({ follows: {} }).open()
    render().act.sign()
    await vi.waitFor(() => { expect(render().busy).toBe(false) })
    expect(render().run?.rows[0].state).toBe(state)
    expect(render().run?.stale).toBe(stale)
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

describe("RT-6.64 step 8: a login that is too old gets a fresh one in a pop-up (RT-6.52 step 1b)", () => {
  const old = { ...me, loginFreshUntil: Date.now() - 1 } as Operator
  const bob = { ...me, username: "bob", anchor: "bob" } as Operator

  /** The Manage page around the hook: `/v1/me` as the pop-up left it reaches the page's `me`, as in App.tsx. */
  function open(who: Operator, { blocked = false, after = me }: { blocked?: boolean; after?: Operator } = {}) {
    const browser = popUpWindow(blocked)
    vi.stubGlobal("window", browser.window)
    const at: { patch: Partial<SignAllIn> } = { patch: { me: who } }
    const api = { ...mockApi(), trustSend, me: vi.fn(async () => after) }
    const now = () => render({ api, onMe: (read) => { at.patch = { ...at.patch, me: read } }, ...at.patch })
    now().open()
    return { ...browser, now, api, set: (patch: Partial<SignAllIn>) => { at.patch = { ...at.patch, ...patch } } }
  }
  type Page = ReturnType<typeof open>
  const idle = (p: Page) => vi.waitFor(() => { expect(p.now().busy).toBe(false) })
  const states = (p: Page) => p.now().run?.rows.map((r) => r.state)
  const sentTo = () => trustSend.mock.calls.map(([body]) => body.home)
  /** The page's login runs out once the first row is sent. */
  const runsOut = () => { trustSend.mockImplementationOnce(async () => { vi.setSystemTime(Date.now() + 700_000) }) }
  /** The person closes the pop-up. */
  const close = async (p: Page) => { p.pop.closed = true; await vi.advanceTimersByTimeAsync(CLOSED_POLL_MS) }

  beforeEach(() => { vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] }) })
  afterEach(() => { vi.useRealTimers() })

  it("at the first click: the pop-up opens within it, and after it all rows are signed", async () => {
    const p = open(old)
    p.now().act.sign()
    expect([p.opened(), p.now().busy]).toEqual([1, true])
    expect(sign).not.toHaveBeenCalled()
    p.back()
    await idle(p)
    expect(states(p)).toEqual(["ok", "ok", "ok"])
    expect([p.opened(), sentTo(), signLast.mock.calls.length]).toEqual([1, ["recipes", "docs"], 1])
  })

  it("in the middle of the rows: it stops there, and after the pop-up goes on at the open row alone", async () => {
    const p = open(me, { after: { ...me, loginFreshUntil: Date.now() + 1_400_000 } as Operator })
    runsOut()
    p.now().act.sign()
    await idle(p)
    expect([states(p), p.opened()]).toEqual([["ok", "open", "open"], 0])
    expect(footOf(p.now().run!)).toEqual({ kind: "login", count: "2 of 3" })
    p.now().act.sign()
    expect(p.opened()).toBe(1)
    p.back()
    await idle(p)
    expect(states(p)).toEqual(["ok", "ok", "ok"])
    expect([sentTo(), vi.mocked(sign).mock.calls.length, signLast.mock.calls.length]).toEqual([["recipes", "docs"], 2, 1])
  })

  it("where the server refused a login the page held fresh: the click opens the pop-up all the same", async () => {
    const p = open(me)
    trustSend.mockResolvedValueOnce().mockRejectedValueOnce(new TrustRefused("login_stale", 403, "/login?fresh=1"))
    p.now().act.sign()
    await idle(p)
    expect([states(p), p.now().run?.stale]).toEqual([["ok", "open", "open"], true])
    // closed by hand: /v1/me cannot tell a new login from the refused one
    p.now().act.sign()
    await close(p)
    await idle(p)
    expect([p.opened(), p.now().note, p.api.me.mock.calls.length]).toEqual([1, { text: FRESH_NOTES.closed, login: null }, 0])
    p.pop.closed = false
    p.now().act.sign()
    p.back()
    await idle(p)
    expect([p.opened(), states(p), p.now().note]).toEqual([2, ["ok", "ok", "ok"], null])
    expect(sentTo()).toEqual(["recipes", "docs", "docs"])
  })

  it("blocked: nothing is signed, and the note offers the plain fresh login", async () => {
    const p = open(old, { blocked: true })
    p.now().act.sign()
    await idle(p)
    expect(p.now().note).toEqual({ text: FRESH_NOTES.blocked, login: "/login?fresh=1" })
    expect([states(p), vi.mocked(sign).mock.calls.length]).toEqual([["open", "open", "open"], 0])
    p.now().act.later()
    p.now().open()
    expect(p.now().note).toBeNull()
    p.now().act.sign()
    await idle(p)
    p.set({ me }) // a fresh login came another way: the old note goes with the click
    p.now().act.sign()
    await idle(p)
    expect([p.now().note, states(p)]).toEqual([null, ["ok", "ok", "ok"]])
  })

  it("closed: the dialog stays with its open rows and can be tried again", async () => {
    const p = open(old, { after: old })
    p.now().act.sign()
    await close(p)
    await idle(p)
    expect([p.now().note, states(p)]).toEqual([{ text: FRESH_NOTES.closed, login: null }, ["open", "open", "open"]])
    expect(sign).not.toHaveBeenCalled()
    p.api.me.mockResolvedValue(me)
    p.pop.closed = false
    p.now().act.sign()
    p.back()
    await idle(p)
    expect([p.opened(), states(p), p.now().note]).toEqual([2, ["ok", "ok", "ok"], null])
  })

  it("another person in the pop-up: nothing is signed or sent, at a later click neither", async () => {
    const p = open(old, { after: bob })
    p.now().act.sign()
    p.back()
    await idle(p)
    const other = { text: FRESH_NOTES.other, login: null }
    expect(p.now().note).toEqual(other)
    p.now().act.sign() // the page is the other person's now, the rows are not
    await idle(p)
    expect([p.now().note, p.opened()]).toEqual([other, 1])
    expect([vi.mocked(sign).mock.calls.length, trustSend.mock.calls.length, signLast.mock.calls.length]).toEqual([0, 0, 0])
  })

  it("another person on the page while the rows are signed: no row goes on", async () => {
    const p = open(me)
    trustSend.mockImplementationOnce(async () => { p.set({ me: bob }); p.now() })
    p.now().act.sign()
    await idle(p)
    expect(states(p)).toEqual(["ok", "refused", "refused"])
    expect([sentTo(), signLast.mock.calls.length]).toEqual([["recipes"], 0])
  })

  it("Later while the pop-up is open: its return shows nothing and signs nothing, also in a dialog opened anew", async () => {
    for (const anew of [false, true]) {
      const p = open(old)
      p.now().act.sign()
      p.now().act.later()
      if (anew) p.now().open()
      p.back()
      await idle(p)
      expect(states(p)).toEqual(anew ? ["open", "open", "open"] : undefined)
      expect([p.now().note, vi.mocked(sign).mock.calls.length, signLast.mock.calls.length]).toEqual([null, 0, 0])
    }
  })

  it("Later while the pop-up is open, then closed: no note in a dialog opened anew", async () => {
    const p = open(old, { after: old })
    p.now().act.sign()
    p.now().act.later()
    p.now().open()
    await close(p)
    await idle(p)
    expect(p.now().note).toBeNull()
  })

  it("the key list changed meanwhile: the rows go by the list as it is now", async () => {
    const p = open(old)
    p.now().act.sign()
    p.set({ view: { ...LISTED, keys: [{ ...LISTED.keys[0], credential_id: "bmV3" }] } })
    p.now()
    p.back()
    await idle(p)
    const env = loads(new TextEncoder().encode(trustSend.mock.calls[0][0].envelope)) as { object: string }
    expect(loads(unb64u(env.object))).toMatchObject({ signer_key: "bmV3" })
  })

  it("two clicks open one pop-up and sign each row once", async () => {
    const p = open(old)
    const { act } = p.now()
    act.sign()
    act.sign()
    p.now().act.sign()
    p.back()
    await idle(p)
    expect([p.opened(), sentTo(), signLast.mock.calls.length]).toEqual([1, ["recipes", "docs"], 1])
  })

  it("where the browser wants a click after the pop-up the row stays open, and the next click signs without another", async () => {
    const p = open(me, { after: { ...me, loginFreshUntil: Date.now() + 1_400_000 } as Operator })
    runsOut()
    p.now().act.sign()
    await idle(p)
    vi.mocked(sign).mockRejectedValueOnce(new DOMException("no", "NotAllowedError"))
    p.now().act.sign()
    p.back()
    await idle(p)
    expect(footOf(p.now().run!)).toEqual({ kind: "paused", count: "2 of 3" })
    p.now().act.sign()
    await idle(p)
    expect([states(p), p.opened()]).toEqual([["ok", "ok", "ok"], 1])
  })
})
