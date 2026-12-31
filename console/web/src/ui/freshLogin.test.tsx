import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { listing } from "./hookTestHelper"
import type { ConsoleApi, HomesAnswer, Operator } from "../api/types"
import { loads, parse, unb64u } from "../trust/signedobj"

vi.mock("./ownRead", async (orig) => {
  const { NONE_FOUND } = await import("./standing")
  const read = { approvals: NONE_FOUND, requests: NONE_FOUND } // everything came, and nothing was ever signed
  return { ...(await orig<typeof import("./ownRead")>()), useOwnRead: () => ({ read, turn: 0, later: false, again: () => {} }) }
})
vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))
import { sign } from "../trust/passkey"
import { announceFreshLogin, CLOSED_POLL_MS, FRESH_MESSAGE, FRESH_NOTES, freshHref, freshLogin, openFreshLogin, otherPerson, thenFresh } from "./freshLogin"
import { HomeSign, useHomeSettings } from "./homeSettings"
import { SignedApprovals } from "./SignedApprovals"
import type { Approvals } from "./useApprovals"
import type { Foreign } from "./useForeign"
import type { SettingsSigning } from "./useSettingsSigning"

const ORIGIN = "https://console.example"
const NOW = Date.now()
const stale: Operator = { username: "ann", anchor: "ann", displayName: "Ann", groups: [], loginFreshUntil: NOW - 1, freshLogin: "/login?fresh=1" } as unknown as Operator
const fresh: Operator = { ...stale, loginFreshUntil: NOW + 600_000 }
const data = { owned: [{ name: "shop", public: false }], member: [], offered: [], names: {} } as unknown as HomesAnswer

/** A browser window that opens a stand-in pop-up (null: blocked) and hands out its message listeners. */
function browser(blocked = false) {
  const listeners: ((e: MessageEvent) => void)[] = []
  const pop = { closed: false, close: vi.fn(() => { pop.closed = true }) }
  const win = {
    open: vi.fn(() => (blocked ? null : pop)),
    addEventListener: vi.fn((_: string, l: (e: MessageEvent) => void) => { listeners.push(l) }),
    removeEventListener: vi.fn(),
    location: { origin: ORIGIN, hostname: "console.example" },
  }
  const kept = new Map<string, string>([["cb.trust.key.ann", JSON.stringify({ cred: "a2V5", pub: "cHVi", alg: "ES256", label: "phone" })]])
  vi.stubGlobal("window", win)
  vi.stubGlobal("location", win.location)
  vi.stubGlobal("localStorage", { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) } })
  const say = (e: Partial<MessageEvent>): void => { for (const l of [...listeners]) l(e as MessageEvent) }
  return { win, pop, back: () => { say({ origin: ORIGIN, source: pop as never, data: { type: FRESH_MESSAGE } }) }, say }
}
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })

const tick = () => new Promise((r) => { setTimeout(r, 0) })

describe("RT-6.52 step 1b a login older than 10 minutes gets a fresh one in a pop-up (#1594)", () => {
  it("opens the console's fresh login, returning to a page that tells this one", () => {
    expect(freshHref(stale)).toBe("/login?fresh=1&back=%2F%3Ffresh-login%3D1")
    expect(freshHref({})).toBe("/login?fresh=1&back=%2F%3Ffresh-login%3D1")
  })

  it("settles done on the pop-up's message only, and closes it", async () => {
    const b = browser()
    let end: string | null = null
    void openFreshLogin("/login?fresh=1", b.win as never).then((e) => { end = e })
    b.say({ origin: "https://evil.example", source: b.pop as never, data: { type: FRESH_MESSAGE } })
    b.say({ origin: ORIGIN, source: {} as never, data: { type: FRESH_MESSAGE } })
    b.say({ origin: ORIGIN, source: b.pop as never, data: { type: "other" } })
    await tick()
    expect(end).toBeNull()
    b.back()
    await tick()
    expect(end).toBe("done")
    expect(b.pop.close).toHaveBeenCalled()
  })

  it("says blocked where the browser opens no pop-up, closed where the person closed it", async () => {
    expect(await openFreshLogin("/x", browser(true).win as never)).toBe("blocked")
    vi.useFakeTimers()
    const b = browser()
    const end = openFreshLogin("/x", b.win as never)
    b.pop.closed = true
    await vi.advanceTimersByTimeAsync(CLOSED_POLL_MS)
    expect(await end).toBe("closed")
  })

  it("leaves a fresh login alone and reads /v1/me again after the pop-up", async () => {
    const api = { me: vi.fn(async () => fresh) }
    browser()
    expect(await freshLogin(api, fresh)).toBe(fresh)
    expect(window.open).not.toHaveBeenCalled()
    const b = browser()
    const onMe = vi.fn()
    const got = freshLogin(api, stale, onMe)
    b.back()
    expect(await got).toEqual(fresh)
    expect(onMe).toHaveBeenCalledWith(fresh)
  })

  it("goes on after a pop-up closed by hand once /v1/me says the login is fresh, else says closed", async () => {
    vi.useFakeTimers()
    let b = browser()
    const api = { me: vi.fn(async () => fresh) }
    let got = freshLogin(api, stale)
    b.pop.closed = true
    await vi.advanceTimersByTimeAsync(CLOSED_POLL_MS)
    expect(await got).toEqual(fresh)
    b = browser()
    api.me.mockResolvedValueOnce(stale)
    got = freshLogin(api, stale)
    b.pop.closed = true
    await vi.advanceTimersByTimeAsync(CLOSED_POLL_MS)
    expect(await got).toEqual({ text: FRESH_NOTES.closed, login: null })
    // the page held the login fresh but the server refused it: /v1/me cannot tell, so closed stays closed
    b = browser()
    got = freshLogin(api, fresh, undefined, { force: true })
    b.pop.closed = true
    await vi.advanceTimersByTimeAsync(CLOSED_POLL_MS)
    expect(await got).toEqual({ text: FRESH_NOTES.closed, login: null })
  })

  it("a blocked pop-up offers the plain fresh login beside its note", async () => {
    browser(true)
    expect(await freshLogin({ me: vi.fn() }, stale)).toEqual({ text: FRESH_NOTES.blocked, login: "/login?fresh=1" })
    const row = renderToStaticMarkup(<HomeSign pair={null} notes={[{ text: FRESH_NOTES.blocked, login: "/login?fresh=1" }]} />)
    expect(row).toContain('<a href="/login?fresh=1">Sign in again</a>')
  })

  it("goes on with nothing where another person signed in in the pop-up, and says so", async () => {
    const bob = { ...fresh, username: "bob", anchor: "bob" }
    expect(otherPerson(stale, bob)).toBe(true)
    expect(otherPerson(stale, { ...fresh, anchor: "ann2" })).toBe(true)
    expect(otherPerson({ ...stale, anchor: undefined }, fresh)).toBe(false)
    expect(otherPerson(stale, { ...fresh, anchor: undefined })).toBe(false)
    const b = browser()
    const onMe = vi.fn()
    const setNote = vi.fn()
    const again = vi.fn(async () => true)
    const done = thenFresh({ api: { me: vi.fn(async () => bob) }, me: stale, onMe }, { setBusy: () => {}, setNote }, again)
    b.back()
    expect(await done).toBe(false)
    expect(again).not.toHaveBeenCalled()
    expect(onMe).toHaveBeenCalledWith(bob)
    expect(setNote).toHaveBeenLastCalledWith({ text: FRESH_NOTES.other, login: null })
  })

  it("the pop-up's page tells its opener and does not start; without an opener the app starts", () => {
    const post = vi.fn()
    const replace = vi.fn()
    const page = (opener: unknown) => ({
      location: { search: "?fresh-login=1&view=homes", pathname: "/", origin: ORIGIN },
      history: { state: null, replaceState: replace }, opener, close: vi.fn(),
    }) as unknown as Window
    vi.useFakeTimers()
    expect(announceFreshLogin(page({ location: { origin: ORIGIN }, postMessage: post }))).toBe(true)
    expect(post).toHaveBeenCalledWith({ type: FRESH_MESSAGE }, ORIGIN)
    expect(replace).toHaveBeenCalledWith(null, "", "/?view=homes")
    expect(announceFreshLogin(page(null))).toBe(false)
    expect(announceFreshLogin({ ...page(null), location: { search: "?view=homes" } } as unknown as Window)).toBe(false)
  })
})

/** The Manage page's signed settings with `pick` applied once, as a click would have; `seen` gets them. */
let picked = false
function Page({ me, api, pick, seen, open = "shop" }: {
  me: Operator; api: ConsoleApi; pick: (a: Approvals, f: Foreign) => void
  seen: (h: ReturnType<typeof useHomeSettings>) => void; open?: string | null
}) {
  const h = useHomeSettings({ api, me, data, mine: { agents: null }, open, onMe: () => {} })
  if (!picked) { picked = true; pick(h.approvals, h.foreign) }
  seen(h)
  return <>{h.selects("shop", false)}{h.pair("shop")}
    <SignedApprovals a={h.approvals} f={h.foreign} s={h.settings} api={api} me={me} data={data} inRow={h.inRow} notesInRow={h.notesInRow} /></>
}
function render(me: Operator, pick: (a: Approvals, f: Foreign) => void, api: ConsoleApi = mockApi()) {
  picked = false
  let h: ReturnType<typeof useHomeSettings> | undefined
  const html = renderToStaticMarkup(<Page me={me} api={api} pick={pick} seen={(x) => { h = x }} />)
  return { html, h: h as ReturnType<typeof useHomeSettings> }
}

describe("RT-6.52 step 1b Sign after a fresh login, with the picks kept (#1594)", () => {
  it("a stale login at Sign opens the pop-up and signs the same pick after it", async () => {
    const b = browser()
    vi.mocked(sign).mockClear()
    const api = { ...mockApi(), ...listing("a2V5"), me: vi.fn(async () => fresh), trustSend: vi.fn(async (_: { home: string; envelope: string }) => {}) }
    const { h } = render(stale, (a) => { a.pickHome("shop", "host") }, api)
    expect(h.approvals.pending).toBe(true)
    const pairSign = h.settings.sign
    pairSign()
    expect(b.win.open).toHaveBeenCalledWith("/login?fresh=1&back=%2F%3Ffresh-login%3D1", "cb-fresh-login", expect.any(String))
    expect(sign).not.toHaveBeenCalled() // nothing is signed with the old login
    b.back()
    await vi.waitFor(() => { expect(api.trustSend).toHaveBeenCalled() })
    expect(api.me).toHaveBeenCalledTimes(1)
    expect(sign).toHaveBeenCalledTimes(1)
    const env = loads(new TextEncoder().encode(api.trustSend.mock.calls[0][0].envelope)) as { object: string }
    const obj = parse(unb64u(env.object))[1] as unknown as { homes: { home: string; level: string }[] }
    expect(obj.homes).toEqual([{ home: "shop", level: "host" }])
  })

  it("a stale login at foreign requests' Sign does the same", async () => {
    const b = browser()
    vi.mocked(sign).mockClear()
    const api = { ...mockApi(), ...listing("a2V5"), me: vi.fn(async () => fresh), trustSend: vi.fn(async () => {}) }
    const { h } = render(stale, (_, f) => { f.pickHome("shop", "approved") }, api)
    void h.foreign.sign("picked")
    expect(b.win.open).toHaveBeenCalledTimes(1)
    b.back()
    await vi.waitFor(() => { expect(api.trustSend).toHaveBeenCalled() })
    expect(sign).toHaveBeenCalledTimes(1)
  })

  it("a stale Sign whose pop-up returns another person signs nothing", async () => {
    const b = browser()
    vi.mocked(sign).mockClear()
    const api = { ...mockApi(), ...listing("a2V5"), me: vi.fn(async () => ({ ...fresh, username: "bob", anchor: "bob" })), trustSend: vi.fn(async () => {}) }
    const { h } = render(stale, (a) => { a.pickHome("shop", "host") }, api)
    const signed = h.approvals.go("picked")
    b.back()
    expect(await signed).toBe(false)
    expect(api.me).toHaveBeenCalledTimes(1)
    expect(sign).not.toHaveBeenCalled()
    expect(api.trustSend).not.toHaveBeenCalled()
  })

  it("a blocked or closed pop-up signs nothing and says so; the pick stays", async () => {
    browser(true)
    vi.mocked(sign).mockClear()
    const { h } = render(stale, (a) => { a.pickHome("shop", "host") })
    expect(await h.approvals.go("picked")).toBe(false)
    expect(sign).not.toHaveBeenCalled()
    expect(h.approvals.draft.homes).toEqual({ shop: "host" })
  })
})

describe("one Sign and Discard per home, below its settings, with its note beside it (#1594)", () => {
  const count = (html: string, s: string) => html.split(s).length - 1

  it("stands once below the home's settings with one change and with two", () => {
    browser()
    for (const pick of [
      (a: Approvals) => { a.pickHome("shop", "host") },
      (a: Approvals, f: Foreign) => { a.pickHome("shop", "host"); f.pickHome("shop", "approved") },
      (_: Approvals, f: Foreign) => { f.pickHome("shop", "approved") },
    ]) {
      const { html, h } = render(fresh, pick)
      expect(count(html, ">Sign<")).toBe(1)
      expect(count(html, ">Discard<")).toBe(1)
      // after both selectors, never beside one
      expect(html.indexOf(">Sign<")).toBeGreaterThan(html.lastIndexOf("</select>"))
      expect(renderToStaticMarkup(<>{h.selects("shop", false)}</>)).not.toContain(">Sign<")
      expect(h.inRow).toBe(true)
    }
  })

  it("shows no stale-login notice, in the box or at Your Passkeys", () => {
    browser()
    const { html } = render(stale, (a) => { a.pickHome("shop", "host") })
    expect(html).not.toContain("10 minutes")
    expect(html).not.toContain("Sign in again")
    expect(html).toContain("Add passkey")
  })

  it("puts a blocked or closed pop-up's note beside the home's Sign, not in the box", () => {
    browser()
    const { h } = render(stale, (a) => { a.pickHome("shop", "host") })
    for (const text of [FRESH_NOTES.blocked, FRESH_NOTES.closed]) {
      const note = { text, login: null }
      const row = renderToStaticMarkup(<HomeSign pair={{ busy: false, sign: () => {}, discard: () => {} }} notes={[note, null]} />)
      expect(row.indexOf(text)).toBeGreaterThan(row.indexOf(">Sign<"))
      const a = { ...h.approvals, note }
      const box = (notesInRow: boolean) => renderToStaticMarkup(
        <SignedApprovals a={a} f={h.foreign} s={h.settings} api={mockApi()} me={stale} data={data} inRow notesInRow={notesInRow} />)
      expect(box(true)).not.toContain(text)
      expect(box(false)).toContain(text) // a "Sign" of the box's own: there
    }
  })
})
