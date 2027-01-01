import { beforeEach, afterEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { mockApi } from "../api/mock"
import { TrustRefused, type HomesAnswer, type KeysView, type Operator } from "../api/types"
import { loadFollows, saveFollow, type SavedFollow } from "../trust/followStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { NO_ANSWER_TEXT, NoAnswer } from "../trust/limit"
import { sign } from "../trust/passkey"
import { loads, unb64u } from "../trust/signedobj"
import { keyState } from "../trust/unsigned"
import { settingOfRecord } from "./foreignState"
import { CLOSED_POLL_MS, FRESH_NOTES } from "./freshLogin"
import { forget, pageGlobals, render as renderHook, listing } from "./hookTestHelper"
import { popUpWindow } from "./popUpTestHelper"
import { RATE_WAIT_MS } from "./rateWait"
import { footOf } from "./signRun"
import { dueItems, type SignAllIn } from "./signAllRows"
import { useForeign } from "./useForeign"
import { ownFound, ownOf } from "./ownInTest"
import { NONE_FOUND } from "./standing"
import { useSignAll } from "./useSignAll"

const NOW = Math.floor(Date.now() / 1000)
const DAY = 86400
const NONE: KeysView = { rp_id: "console.example", origin: "https://console.example", keys: [], removed: [] }
const LISTED: KeysView = { ...NONE, keys: [{ credential_id: "b2xk", alg: "ES256", public_key: "cHVi", label: "laptop", added: 1 }] }
const member = (name: string, owner = "erin") => ({ name, owner: `s-${owner}`, owner_anchor: owner, state: "active" as const })
const data = {
  owned: [{ name: "garden", public: false }], member: [member("recipes"), member("docs", "carol")], offered: [],
  names: { s1: "Bob Smith", "s-erin": "Erin Miller" }, member_anchors: { s1: "bob.smith" },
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
  ({ saved, base: settingOfRecord(saved as never), now: NOW, signLast, kept: () => saved }) as unknown as SignAllIn["foreign"]
const trustSend = vi.fn(async (_: { home: string; envelope: string }) => {})
const me = { username: "ann", anchor: "ann", freshLogin: "/login?fresh=1", loginFreshUntil: Date.now() + 600_000 } as unknown as Operator

function input(patch: Partial<SignAllIn> = {}): SignAllIn {
  const view = patch.view === undefined ? LISTED : patch.view
  return { api: { ...mockApi(), ...listing("b2xk", "bmV3"), trustSend }, me, data, view, keys: keyState(view, null), follows: loadFollows("ann"), foreign: foreign(), onMe: undefined, ...patch }
}
const render = (patch: Partial<SignAllIn> = {}) => renderHook(() => useSignAll(input(patch)))

/** Storage without a follow. */
const noFollows = (): void => { vi.stubGlobal("localStorage", pageGlobals().localStorage) }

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
      ["follow recipes", false, [{ home: "recipes", text: "Coordinator: Erin Miller (the owner now)", more: ["Sandboxed only: yes", "Repo: github.com/acme/*"] }]],
      ["follow docs", false, [{ home: "docs", text: "Coordinator: carol (the owner now)", more: ["Sandboxed only: yes", "Repo: github.com/acme/*"] }]],
      ["foreign", true, [{ home: "garden", text: "People I approve: Bob Smith" }, { home: "recipes", text: "Nobody" }, { home: "docs", text: "People I approve" }]],
    ])
  })

  it.each<[string, Partial<SavedFollow>, string[]]>([
    ["the default conditions", {}, ["Coordinator: Erin Miller (the owner now)", "Sandboxed only: yes"]],
    ["the home's owner, whoever it is", { whose: "any" }, ["Coordinator: Home owner (whoever it is)", "Sandboxed only: yes"]],
    ["not sandboxed", { sandboxed: false }, ["Coordinator: Erin Miller (the owner now)", "Sandboxed only: no"]],
    ["repo and hosts as they go into the record", { repo: " GitHub.com/Acme/* ", hosts: "Mac1,  build-2 mac1" },
      ["Coordinator: Erin Miller (the owner now)", "Sandboxed only: yes", "Repo: github.com/acme/*", "Hosts: mac1, build-2"]],
  ])("a follow's row names all the record says: %s", (_what, patch, says) => {
    const [item] = dueItems(input({ follows: { recipes: follow({ repo: "", ...patch }) }, foreign: foreign(null) }), NOW)
    expect(item.lines.map((l) => [l.home, l.text, ...(l.more ?? [])])).toEqual([["recipes", ...says]])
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
    noFollows()
    const quiet = { foreign: foreign(null) }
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
    noFollows()
    render().open()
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

const old = { ...me, loginFreshUntil: Date.now() - 1 } as Operator
const bob = { ...me, username: "bob", anchor: "bob" } as Operator

/** The Manage page around the hook, with its own foreign requests (`real`) or the stand-in: `/v1/me` as the pop-up left it reaches the page's `me`, as in App.tsx. */
function open(who: Operator, { blocked = false, after = me, real = false }: { blocked?: boolean; after?: Operator; real?: boolean } = {}) {
  const browser = popUpWindow(blocked)
  vi.stubGlobal("window", browser.window)
  const at: { patch: Partial<SignAllIn>; own: typeof ownFound } = { patch: { me: who }, own: ownFound }
  const api = { ...mockApi(), ...listing("b2xk", "bmV3"), trustSend, me: vi.fn(async () => after) }
  const follows = loadFollows("ann") // the page's own state: it does not hear of another tab
  const now = () => renderHook(() => {
    const i = input({ api, follows, onMe: (read) => { at.patch = { ...at.patch, me: read } }, ...at.patch })
    const own = useForeign({ ...i, mine: null, own: at.own })
    return useSignAll(real ? { ...i, foreign: own } : i)
  })
  now().open()
  return { ...browser, now, api, set: (patch: Partial<SignAllIn>) => { at.patch = { ...at.patch, ...patch } },
    /** A record of this number was read back that the page cannot show. */
    cameBack: (iat: number) => { at.own = ownOf({ ...NONE_FOUND, above: iat }) } }
}
type Page = ReturnType<typeof open>
const idle = (p: Page) => vi.waitFor(() => { expect(p.now().busy).toBe(false) })
const states = (p: Page) => p.now().run?.rows.map((r) => r.state)
const sentTo = () => trustSend.mock.calls.map(([body]) => body.home)
/** The page's login runs out once the first row is sent. */
const runsOut = () => { trustSend.mockImplementationOnce(async () => { vi.setSystemTime(Date.now() + 700_000) }) }
/** The person closes the pop-up. */
const close = async (p: Page) => { p.pop.closed = true; await vi.advanceTimersByTimeAsync(CLOSED_POLL_MS) }
const fakeTimes = (): void => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] }) })
  afterEach(() => { vi.useRealTimers() })
}

describe("RT-6.64 step 8: a login that is too old gets a fresh one in a pop-up (RT-6.52 step 1b)", () => {
  fakeTimes()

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

describe("RT-6.64 step 8: a row signs what it shows, as storage holds it at that moment", () => {
  fakeTimes()
  const stored: SavedForeign = { ...record, homes: record.homes.map((h) => ({ ...h, people: [...h.people] })), own: [...record.own], took: [...record.took], failed: [] }
  beforeEach(() => { saveForeign("ann", stored) })
  afterEach(() => { trustSend.mockReset(); vi.mocked(sign).mockReset().mockImplementation(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" }) as never) })

  /** What went out: "follow recipes", "foreign-requests nobody". */
  const sent = () => [...new Set(trustSend.mock.calls.map(([body]) => {
    const obj = loads(unb64u((loads(new TextEncoder().encode(body.envelope)) as { object: string }).object)) as Record<string, unknown>
    return `${String(obj.kind)} ${String(obj.home ?? obj.default)}`
  }))]
  const later = { until: follow().until + 5 }
  const docs = (patch: Partial<SavedFollow>) => { saveFollow("ann", "docs", follow({ owner: "carol", ...later, ...patch })) }
  const requests = (patch: Partial<SavedForeign>) => { saveForeign("ann", { ...stored, iat: NOW + 5, ...patch }) }
  const withDocs = (patch: object): Partial<SignAllIn> => ({ data: { ...data, member: data.member?.map((h) => h.name === "docs" ? { ...h, ...patch } : h) } as HomesAnswer })
  const follows = ["follow recipes", "follow docs"], rest = ["follow recipes", "foreign-requests approved"]

  const GONE: [string, (p: Page) => void, string[]][] = [
    ["a follow stopped in a second tab", () => { docs({ on: false, unsigned: undefined }) }, rest],
    ["a follow signed in a second tab", () => { docs({ unsigned: undefined }) }, rest],
    ["a follow whose home got another owner", (p) => { p.set(withDocs({ owner_anchor: "zoe" })); p.now() }, rest],
    ["foreign requests signed in a second tab", () => { requests({ unsigned: undefined }) }, follows],
  ]
  /** Opens the dialog and lets `act` happen while the pop-up is open, or between the first row and the second. */
  async function during(way: string, act: (p: Page) => void): Promise<Page> {
    const p = open(way === "the pop-up is open" ? old : me, { real: true })
    if (p.now().run === null) throw new Error("not open")
    if (way === "the pop-up is open") { p.now().act.sign(); act(p); p.back() }
    else { trustSend.mockImplementationOnce(async () => { act(p) }); p.now().act.sign() }
    await idle(p)
    return p
  }

  describe.each(["the pop-up is open", "another row is signed"])("while %s", (way) => {
    it.each(GONE)("%s leaves the list, unsigned and unsent; the others are signed", async (_what, act, out) => {
      const p = await during(way, act)
      const { run } = p.now()
      expect([states(p), footOf(run!)]).toEqual([["ok", "ok"], { kind: "done" }])
      expect(sent()).toEqual(out)
      expect(vi.mocked(sign)).toHaveBeenCalledTimes(2)
    })

    it("foreign requests changed in a second tab show their new content and need a click of their own", async () => {
      const p = await during(way, () => { requests({ default: "nobody", homes: [], own: [] }) })
      const row = p.now().run?.rows[2]
      expect([states(p), row?.changed, row?.item.lines[0]]).toEqual([["ok", "ok", "open"], true, { home: "garden", text: "Nobody" }])
      expect(sent()).toEqual(follows)
      p.now().act.sign()
      await idle(p)
      expect(states(p)).toEqual(["ok", "ok", "ok"])
      expect(sent()).toEqual([...follows, "foreign-requests nobody"])
    })

    it("a follow whose home was retired leaves the list; the foreign requests, now without that home, need their own click", async () => {
      const p = await during(way, (page) => { page.set(withDocs({ state: "retired" })); page.now() })
      const last = p.now().run?.rows[1]
      expect([states(p), last?.changed, last?.item.lines.map((l) => l.home)]).toEqual([["ok", "open"], true, ["garden", "recipes"]])
      expect(sent()).toEqual(["follow recipes"])
      p.now().act.sign()
      await idle(p)
      expect([states(p), sent()]).toEqual([["ok", "ok"], rest])
    })

    it("a follow with other conditions waits for its own click, and the rest after it", async () => {
      const p = await during(way, () => { docs({ repo: "github.com/acme/app" }) })
      expect([states(p), p.now().run?.rows[1].changed, sent()]).toEqual([["ok", "open", "open"], true, ["follow recipes"]])
      expect(p.now().run?.rows[1].item.lines[0].more).toContain("Repo: github.com/acme/app")
      p.now().act.sign()
      await idle(p)
      expect([states(p), loadFollows("ann").docs.repo]).toEqual([["ok", "ok", "ok"], "github.com/acme/app"])
    })
  })

  it("closes where every row left the list and none was signed", async () => {
    const p = await during("the pop-up is open", () => {
      docs({ on: false })
      saveFollow("ann", "recipes", follow({ ...later, on: false }))
      requests({ unsigned: undefined })
    })
    expect([p.now().run, trustSend.mock.calls.length, vi.mocked(sign).mock.calls.length]).toEqual([null, 0, 0])
  })

  it("a 429 ends the run at its row, and Continue asks that row first (#1910)", async () => {
    trustSend.mockResolvedValueOnce().mockRejectedValueOnce(new TrustRefused("rate", 429))
    const p = open(me, { real: true })
    p.now().act.sign()
    await idle(p)
    // nothing is asked after it, and the row keeps its text instead of going on
    expect([states(p), footOf(p.now().run!), Boolean(p.now().run!.rows[1].why)])
      .toEqual([["ok", "open", "open"], { kind: "paused", count: "2 of 3" }, true])
    docs({ on: false, unsigned: undefined })
    p.now().act.sign()
    await idle(p)
    expect(footOf(p.now().run!)).toEqual({ kind: "done" })
    expect(vi.mocked(sign)).toHaveBeenCalledTimes(3)
  })

  it("no answer in time ends the run too, and the record that some home took stays signed (#1910)", async () => {
    // the two follows go; the foreign requests' record reaches its first home and its second never answers
    let calls = 0
    trustSend.mockImplementation(async () => { calls += 1; if (calls >= 4) throw new NoAnswer(NO_ANSWER_TEXT) })
    const p = open(me, { real: true })
    p.now().act.sign()
    await idle(p)
    const run = p.now().run!
    const row = run.rows.find((r) => r.item.id === "foreign")!
    // signed, because a home took it; the text says what is open about it, and no row after it was asked
    expect([row.state, row.why]).toEqual(["ok", NO_ANSWER_TEXT])
    // it is the last row, so the dialog is done: what the doubt is stands on the row itself, the missing homes in the box
    expect(footOf(run).kind).toBe("done")
  })

  it("the foreign requests no home took stay open with their text where the send got no answer (#1910)", async () => {
    // the two follows go; the foreign requests' record's very first home gets no answer
    let calls = 0
    trustSend.mockImplementation(async () => { calls += 1; if (calls >= 3) throw new NoAnswer(NO_ANSWER_TEXT) })
    const p = open(me, { real: true })
    p.now().act.sign()
    await idle(p)
    const run = p.now().run!
    const row = run.rows.find((r) => r.item.id === "foreign")!
    expect([row.state, row.why, footOf(run)]).toEqual(["open", NO_ANSWER_TEXT, { kind: "paused", count: "3 of 3" }])
  })

  it("the foreign requests no home took are repeated at one click: the dialog's own record is no change", async () => {
    const p = open(me, { real: true })
    trustSend.mockImplementation(async ({ home }) => { if (home === "garden" || trustSend.mock.calls.length > 2) throw new TrustRefused("denied", 403) })
    p.now().act.sign()
    await idle(p)
    expect([states(p), loadForeign("ann")?.unsigned]).toEqual([["ok", "ok", "refused"], undefined])
    trustSend.mockReset()
    p.now().act.sign()
    await idle(p)
    expect([states(p), sent()]).toEqual([["ok", "ok", "ok"], ["foreign-requests approved"]])
  })

  it("foreign requests of a newer number wait for a click of their own, also where they read the same", async () => {
    const p = await during("another row is signed", () => { requests({}) })
    expect([states(p), p.now().run?.rows[2].changed, sent()]).toEqual([["ok", "ok", "open"], true, follows])
  })

  it("a change while the passkey is asked for: nothing of that row is sent, what the other tab kept stays", async () => {
    const given = { authenticator_data: "AA", client_data_json: "AA", signature: "AA" } as never
    vi.mocked(sign).mockResolvedValueOnce(given)
      .mockImplementationOnce(async () => { docs({ on: false, unsigned: undefined }); return given })
      .mockImplementationOnce(async () => { requests({ default: "nobody", homes: [], own: [] }); return given })
    const p = open(me, { real: true })
    p.now().act.sign()
    await idle(p)
    expect([states(p), p.now().run?.rows[1].changed, sent()]).toEqual([["ok", "open"], true, ["follow recipes"]])
    expect([loadFollows("ann").docs.on, loadForeign("ann")?.default]).toEqual([false, "nobody"])
  })

  it.each([["between two rows", 2, 2], ["while the passkey is asked for them", 3, 3]])("a newer record read back %s: the foreign requests leave the list unsent, the follows are signed", async (_when, nth, gestures) => {
    const p = open(me, { real: true })
    vi.mocked(sign).mockImplementation(async () => {
      if (vi.mocked(sign).mock.calls.length === nth) { p.cameBack(NOW + 50); p.now() }
      return { authenticator_data: "AA", client_data_json: "AA", signature: "AA" } as never
    })
    p.now().act.sign()
    await idle(p)
    expect([states(p), sent(), vi.mocked(sign).mock.calls.length]).toEqual([["ok", "ok"], follows, gestures])
    expect(loadForeign("ann")).toEqual(stored)
  })

  it.each<[string, number, string[], string[]]>([
    ["a follow", 1, ["refused", "refused", "refused"], []],
    ["the foreign requests", 3, ["ok", "ok", "refused"], follows],
  ])("another person on the page while the passkey is asked for %s: the signature is not sent, no row goes on", async (_what, nth, rows, out) => {
    const p = open(me, { real: true })
    vi.mocked(sign).mockImplementation(async () => {
      if (vi.mocked(sign).mock.calls.length === nth) { p.set({ me: bob }); p.now() }
      return { authenticator_data: "AA", client_data_json: "AA", signature: "AA" } as never
    })
    p.now().act.sign()
    await idle(p)
    expect([states(p), p.now().run?.rows[2].why, sent()]).toEqual([rows, FRESH_NOTES.other, out])
    expect(vi.mocked(sign)).toHaveBeenCalledTimes(nth)
  })

  it.each<[string, () => Operator, string[], number]>([
    ["the same person", () => me, ["ok", "ok", "ok"], 6],
    ["another person", () => bob, ["ok", "ok", "refused"], 4],
  ])("after a wait at the console's limit the foreign requests go on only for the same person: %s", async (_what, who, rows, sends) => {
    vi.useFakeTimers()
    try {
      const p = open(me, { real: true })
      // two follows, the first home, the limit at the second, then the wait
      const limit = async (): Promise<void> => { if (trustSend.mock.calls.length === 4) throw new TrustRefused("rate", 429, null) }
      trustSend.mockImplementation(limit)
      p.now().act.sign()
      await vi.advanceTimersByTimeAsync(RATE_WAIT_MS / 2)
      expect(trustSend).toHaveBeenCalledTimes(4)
      p.set({ me: who() })
      p.now()
      await vi.advanceTimersByTimeAsync(2 * RATE_WAIT_MS)
      expect([states(p), p.now().busy, trustSend.mock.calls.length]).toEqual([rows, false, sends])
    } finally {
      trustSend.mockReset()
      vi.useRealTimers()
    }
  })

  it("a stop kept while the follow is being sent is not overwritten", async () => {
    const p = open(me, { real: true })
    trustSend.mockResolvedValueOnce().mockImplementationOnce(async () => { docs({ on: false, unsigned: undefined, until: NOW + 91 * DAY }) })
    p.now().act.sign()
    await idle(p)
    expect(loadFollows("ann").docs).toMatchObject({ on: false, until: NOW + 91 * DAY })
  })
})
