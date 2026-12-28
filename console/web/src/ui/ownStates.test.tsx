// The Manage page's two whole settings over what the console's server answers (RT-6.52 step 1f, #1595), end to end
// from the route's state: records really signed, judged and shown by the page's own code.
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))

import { mockApi } from "../api/mock"
import { mockOwn } from "../api/mockOwn"
import { httpApi } from "../api/http"
import type { ConsoleApi, HomesAnswer, KeysView, MyAgent, Operator, TrustOwn, TrustRetry } from "../api/types"
import { loadApprovals } from "../trust/approvalsStore"
import { chatApprovalsEnvelope, followEnvelope, foreignRequestsEnvelope } from "../trust/build"
import { loadFollows } from "../trust/followStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import * as own from "../trust/ownSettings"
import { b64u, loads, TERM_MAX, unb64u, type Bytes } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { UNSIGNED } from "../trust/unsigned"
import { ForeignCell, UNKNOWN_EARLIER } from "./ForeignRequests"
import { GestureDialog } from "./GestureDialog"
import { forget, pageGlobals, render } from "./hookTestHelper"
import { useHomeSettings } from "./homeSettings"
import { LATER_TEXT, readOwn } from "./ownRead"
import { SignedApprovals } from "./SignedApprovals"
import { ELSEWHERE_TEXT, NOT_SET, UNREAD_TEXT } from "./SettingState"
import { NONE_FOUND, READING, standingOf, UNREAD, type Facts } from "./standing"

const NOW = Math.floor(Date.now() / 1000), DAY = 86400, ORIGIN = "https://console.example"
const soft = softPasskey(ORIGIN)
const data = {
  owned: [{ name: "garden", public: false }, { name: "old", retired: { by: "s0", admin: false, at: 1 } }],
  member: [{ name: "recipes", owner: "s-erin", owner_anchor: "erin", state: "active" }], offered: [], names: {},
} as unknown as HomesAnswer
const me = { username: "ann", anchor: "ann" } as unknown as Operator
const APPROVALS = "Require Signed Approvals", FOREIGN = "Accept foreign requests from"

let keys: KeysView, cred: string
let answer: TrustOwn | null | Error
let mine: MyAgent[] | null
const trustSend = vi.fn(async (_: { home: string; envelope: string }) => {})
const retry = vi.fn(async (): Promise<TrustRetry> => "waiting")
const api: ConsoleApi = {
  ...mockApi(), trustSend, trustOwnRetry: retry, keysList: async () => keys,
  trustOwn: async () => { if (answer instanceof Error) throw answer; return answer },
}

beforeEach(async () => {
  forget()
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
  vi.stubGlobal("navigator", { credentials: soft.credentials })
  vi.stubGlobal("PublicKeyCredential", class {})
  const made = await soft.credentials.create({}) as { rawId: ArrayBuffer; response: { getPublicKey(): ArrayBuffer } }
  cred = b64u(new Uint8Array(made.rawId))
  keys = { rp_id: "console.example", origin: ORIGIN, removed: [], keys: [
    { credential_id: cred, alg: "ES256", public_key: b64u(new Uint8Array(made.response.getPublicKey())), label: "k", added: 1 }] }
  answer = { state: "complete", records: [] }
  mine = []
})
afterEach(() => { forget(); vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.clearAllMocks() })

const by = (iat: number) => ({ signer: "ann", signerKey: cred, rp: "console.example", now: iat })
const requests = (iat: number, over: Partial<Parameters<typeof foreignRequestsEnvelope>[0]> = {}) => foreignRequestsEnvelope({
  ...by(iat), default: "approved", homes: [{ home: "garden", level: "approved", people: ["erin", "carl"] }], until: iat + 30 * DAY, ...over })
const approvals = (iat: number, over: Partial<Parameters<typeof chatApprovalsEnvelope>[0]> = {}) =>
  chatApprovalsEnvelope({ ...by(iat), default: "most", homes: [], until: iat + 30 * DAY, ...over })
const came = (...rows: [string, Bytes][]): TrustOwn => ({ state: "complete", records: rows.map(([home, raw]) => ({ home, envelope: b64u(raw) })) })
const kept = (iat: number, over: Partial<SavedForeign> = {}): SavedForeign => ({
  default: "nobody", homes: [], own: [], iat, until: iat + 30 * DAY, envelope: "{}", exp: iat + 7 * DAY, took: ["garden"], old: {}, failed: [], ...over })
const agent = (iat: number): MyAgent => ({ name: "a", home: "garden", last_login: 0, approvals: { level: "host", iat }, foreign_requests: { iat } })

const page = () => render(() => useHomeSettings({ api, me, data, mine, open: null }))
const html = () => { const p = page(); return renderToStaticMarkup(<SignedApprovals a={p.approvals} f={p.foreign} s={p.settings} api={api} me={me} data={data} />) }
/** One setting's row, from its label to the next. */
const row = (label: string): string => {
  const all = html(), from = all.indexOf(`aria-label="${label}"`)
  return all.slice(from, all.indexOf('<div class="approvals-body">', from) > 0 ? all.indexOf('<div class="approvals-body">', from) : undefined).split("Your Passkeys")[0] ?? ""
}
const pressed = (label: string): string[] => [...row(label).matchAll(/aria-pressed="true"[^>]*>([^<]*)</g)].map((m) => m[1] ?? "")
const shut = (label: string): boolean => /^aria-label="[^"]*" disabled=""/.test(row(label))
/** The page once its first reading is there. */
const settled = async (): Promise<void> => {
  page()
  await vi.waitFor(() => { expect(page().foreign.own.turn).toBeGreaterThan(0) })
}

describe("RT-6.52 step 1f what a setting's row says", () => {
  it("1. in force: the level read back is pressed and may be changed", async () => {
    answer = came(["garden", await approvals(NOW - 9)], ["garden", await requests(NOW - 9)])
    await settled()
    expect([pressed(APPROVALS), pressed(FOREIGN)]).toEqual([["All but routine"], ["People I approve"]])
    expect([shut(APPROVALS), shut(FOREIGN)]).toEqual([false, false])
    expect(html()).toContain("until ")
    expect(html()).toContain('aria-label="Renew"')
    expect(renderToStaticMarkup(<ForeignCell f={page().foreign} home="garden" />)).toContain(">People I approve<")
  })

  it("2. never set: People I approve outlined, not pressed, with \"not set\"; All holds for the approvals", async () => {
    await settled()
    expect([pressed(APPROVALS), pressed(FOREIGN)]).toEqual([["All"], []])
    expect(row(FOREIGN)).toMatch(/approvals-level--unset">People I approve</)
    expect(row(FOREIGN)).toContain(NOT_SET)
    expect(shut(FOREIGN)).toBe(false)
    page().foreign.pick("approved")
    expect(pressed(FOREIGN)).toEqual(["People I approve"])
    expect(row(FOREIGN)).not.toContain(NOT_SET)
    const p = page(), flow = { steps: ["foreign" as const], at: 0, wanted: "picked" as const, seen: 0 }
    const dialog = renderToStaticMarkup(<GestureDialog a={p.approvals} f={p.foreign} s={{ ...p.settings, flow }} data={data} />)
    expect(dialog).not.toContain(UNKNOWN_EARLIER)
  })

  it("3. changed elsewhere: an agent states a higher number than what was found, or one where nothing was", async () => {
    for (const records of [came(), came(["garden", await approvals(NOW - 9)], ["garden", await requests(NOW - 9)])]) {
      forget()
      answer = records
      mine = [agent(NOW - 5)]
      await settled()
      for (const label of [APPROVALS, FOREIGN]) {
        expect([pressed(label), shut(label)]).toEqual([[], true])
        expect(row(label)).toContain(ELSEWHERE_TEXT)
        expect(row(label)).toContain(`aria-label="Start over: ${label}"`)
        expect(row(label)).not.toContain("Try again")
      }
      page().foreign.startOver()
      page().approvals.startOver()
      expect([shut(APPROVALS), shut(FOREIGN)]).toEqual([false, false])
    }
  })

  it("3. changed elsewhere: two records of one second, and a subject so full that one may be gone", async () => {
    const two = came(["garden", await requests(NOW - 9)], ["recipes", await requests(NOW - 9, { default: "nobody" })])
    const bare = await requests(NOW - 9, { signer: "someone" })
    const full = came(...Array.from({ length: own.SUBJECT_KEEPS }, (): [string, Bytes] => ["garden", bare]))
    for (const records of [two, full]) {
      forget()
      answer = records
      await settled()
      expect(row(FOREIGN)).toContain(ELSEWHERE_TEXT)
      expect(shut(FOREIGN)).toBe(true)
    }
    // of one second with the copy kept here: that one is in doubt too
    forget()
    saveForeign("ann", kept(NOW - 9))
    answer = two
    await settled()
    expect(row(FOREIGN)).toContain(ELSEWHERE_TEXT)
  })

  it("4. ended: no level, the date in amber, and Renew takes the old setting with its persons", async () => {
    answer = came(["garden", await approvals(NOW - 40 * DAY)], ["garden", await requests(NOW - 40 * DAY)])
    await settled()
    for (const label of [APPROVALS, FOREIGN]) {
      expect([pressed(label), shut(label)]).toEqual([[], false])
      expect(row(label)).toMatch(/class="term-soon">.*ended \d/)
    }
    page().approvals.setView(keys)
    page().settings.renew()
    const dialog = () => { const p = page(); return renderToStaticMarkup(<GestureDialog a={p.approvals} f={p.foreign} s={p.settings} data={data} />) }
    expect(dialog()).toContain("All → All but routine")
    page().settings.gesture()
    await vi.waitFor(() => { expect(page().settings.flow?.at).toBe(1) })
    expect(dialog()).toContain("<span>erin</span><span>, carl</span>")
    page().settings.gesture()
    await vi.waitFor(() => { expect(page().settings.flow).toBeNull() })
    expect(loadForeign("ann")?.homes).toEqual([{ home: "garden", level: "approved", people: ["erin", "carl"] }])
    expect(loadApprovals("ann")?.default).toBe("most")
    expect([pressed(APPROVALS), pressed(FOREIGN)]).toEqual([["All but routine"], ["People I approve"]]) // at once
  })

  it("4. an ended Off asks its question before Renew turns signing off again", async () => {
    answer = came(["garden", await approvals(NOW - 40 * DAY, { default: "none" })])
    await settled()
    page().settings.renew()
    expect(page().settings).toMatchObject({ asksOff: true, flow: null })
    page().settings.confirmOff()
    expect(page().settings).toMatchObject({ asksOff: false, flow: { steps: ["approvals"], wanted: "renew" } })
  })

  it("4. an ended Nobody still counts at the hosts and stays pressed", async () => {
    answer = came(["garden", await requests(NOW - 40 * DAY, { default: "nobody", homes: [] })])
    await settled()
    expect(pressed(FOREIGN)).toEqual(["Nobody"])
    expect(row(FOREIGN)).not.toContain("ended ")
  })

  it("5a. being read: locked, only the dots", async () => {
    answer = { state: "reading", records: [] }
    await settled()
    for (const label of [APPROVALS, FOREIGN]) {
      expect([pressed(label), shut(label)]).toEqual([[], true])
      expect(row(label)).toContain(`role="status" aria-label="${label}: reading">…<`)
      expect(row(label)).not.toMatch(/Try again|Start over|not set/)
    }
    expect(renderToStaticMarkup(<ForeignCell f={page().foreign} home="garden" />)).toContain(">…<")
  })

  it.each<[string, () => void]>([
    ["an older login service, whose silence the console calls unreadable", () => { answer = { state: "unreadable", records: [] } }],
    ["an older console without the route", () => { answer = null }],
    ["no answer", () => { answer = new Error("down") }],
    ["a record nobody can judge", () => {
      answer = { state: "complete", records: [{ home: "garden", envelope: "AA" }] }
      vi.spyOn(own, "ownSettings").mockRejectedValue(new TypeError("no such curve here"))
    }],
    ["a body that is no envelope at all", () => { answer = { state: "complete", records: [{ home: "garden", envelope: "%" }] } }],
  ])("5b. could not be read, never \"not set\": %s", async (_why, set) => {
    set()
    await settled()
    for (const label of [APPROVALS, FOREIGN]) {
      expect([pressed(label), shut(label)]).toEqual([[], true])
      expect(row(label)).toContain(UNREAD_TEXT)
      expect(row(label)).toMatch(/Try again: .*Start over: /) // in this order
      expect(row(label)).not.toContain(NOT_SET)
    }
    // with a copy of its own the page works as before
    forget()
    saveForeign("ann", kept(NOW - 9))
    await settled()
    expect([pressed(FOREIGN), shut(FOREIGN)]).toEqual([["Nobody"], false])
  })

  it("5b. Start over after it says that approvals of another browser are not kept", async () => {
    answer = { state: "unreadable", records: [] }
    await settled()
    page().foreign.startOver()
    page().foreign.pick("approved")
    page().settings.sign()
    const p = page()
    expect(renderToStaticMarkup(<GestureDialog a={p.approvals} f={p.foreign} s={p.settings} data={data} />)).toContain(UNKNOWN_EARLIER)
  })

  it("Try again asks the server once at a time, reads anew, and says when it may not", async () => {
    answer = { state: "unreadable", records: [] }
    await settled()
    page().foreign.own.again()
    page().foreign.own.again()
    expect(retry).toHaveBeenCalledTimes(1)
    expect(row(FOREIGN)).toContain("…")
    answer = came(["garden", await requests(NOW - 9)])
    await vi.waitFor(() => { expect(pressed(FOREIGN)).toEqual(["People I approve"]) })
    forget()
    answer = { state: "unreadable", records: [] }
    vi.stubGlobal("localStorage", pageGlobals().localStorage)
    await settled()
    retry.mockResolvedValueOnce("later")
    page().foreign.own.again()
    await vi.waitFor(() => { expect(row(FOREIGN)).toContain(LATER_TEXT) })
  })
})

describe("RT-6.52 step 1f the record read back and this browser's copy", () => {
  it("a second browser changes one level and loses nobody approved in the first", async () => {
    const first = await requests(NOW - 9)
    answer = came(["garden", first], ["recipes", first])
    await settled()
    page().approvals.setView(keys)
    page().foreign.pickHome("recipes", "nobody")
    page().settings.sign()
    const p = page()
    const dialog = renderToStaticMarkup(<GestureDialog a={p.approvals} f={p.foreign} s={p.settings} data={data} />)
    expect(dialog).toContain("<span>erin</span><span>, carl</span>")
    expect(dialog).toContain("Default (People I approve) → Nobody")
    p.settings.gesture()
    await vi.waitFor(() => { expect(trustSend).toHaveBeenCalled() })
    const env = loads(new TextEncoder().encode(trustSend.mock.calls[0][0].envelope)) as { object: string }
    const signed = loads(unb64u(env.object)) as { iat: number; homes: { home: string }[] }
    expect([...signed.homes].sort((a, b) => a.home.localeCompare(b.home))).toEqual([{ home: "garden", level: "approved", people: ["erin", "carl"] }, { home: "recipes", level: "nobody", people: [] }])
    expect(signed.iat).toBeGreaterThan(NOW - 9)
  })

  it("the higher number wins, and an older record held back or played again takes nothing from the copy", async () => {
    const older = await requests(NOW - 100, { default: "members" }), newer = await requests(NOW - 9)
    saveForeign("ann", kept(NOW - 50))
    answer = came(["garden", older])
    await settled()
    expect([loadForeign("ann")?.iat, pressed(FOREIGN)]).toEqual([NOW - 50, ["Nobody"]])
    forget()
    answer = came(["garden", older], ["garden", newer], ["recipes", newer])
    await settled()
    expect(loadForeign("ann")).toMatchObject({ iat: NOW - 9, took: ["garden", "recipes"], old: {}, own: [] })
    expect(pressed(FOREIGN)).toEqual(["People I approve"])
    forget()
    answer = came(["garden", older])
    await settled()
    expect(loadForeign("ann")?.iat).toBe(NOW - 9)
  })

  it("keeps apart the homes that still run the copy's record and those that took the one read back", async () => {
    saveForeign("ann", kept(NOW - 50, { took: ["garden", "recipes"] }))
    answer = came(["garden", await requests(NOW - 9)])
    await settled()
    expect(loadForeign("ann")).toMatchObject({ took: ["garden"], old: { recipes: NOW - 50 + 30 * DAY } })
  })

  it("goes above every known number, also of two records in doubt", async () => {
    answer = came(["garden", await requests(NOW + 40)], ["recipes", await requests(NOW + 40, { default: "nobody" })])
    await settled()
    page().approvals.setView(keys)
    page().foreign.startOver()
    page().foreign.pick("nobody")
    expect(await page().foreign.sign("picked")).toBe(true)
    expect(loadForeign("ann")?.iat).toBeGreaterThan(NOW + 40)
    expect(pressed(FOREIGN)).toEqual(["Nobody"]) // shown before it came back
  })

  it("shows a setting without a signature never as one, nor as \"not set\" while it holds", async () => {
    keys = { rp_id: "", origin: "", keys: [], removed: [] }
    answer = came(["garden", await requests(NOW - 9, { signerKey: UNSIGNED })])
    await settled()
    expect(loadForeign("ann")).toBeNull()
    expect(row(FOREIGN)).toContain(ELSEWHERE_TEXT)
  })

  it("keeps a follow per home, the end of one too, and none this page could not have made", async () => {
    const follow = (home: string, iat: number, over = {}) => followEnvelope({
      ...by(iat), home, persons: ["erin"], anyOwner: false, sandboxed: true, repo: "", hosts: ["one", "two"], until: iat + TERM_MAX, ...over })
    answer = came(["recipes", await follow("recipes", NOW - 9)], ["garden", await follow("garden", NOW - 9, { until: NOW + DAY })])
    expect((await readOwn(api, "ann")).approvals).toEqual(NONE_FOUND)
    expect(loadFollows("ann")).toEqual({ recipes: {
      on: true, whose: "owner", sandboxed: true, repo: "", hosts: "one, two", until: NOW - 9 + TERM_MAX, owner: "erin" } })
    answer = came(["recipes", await follow("recipes", NOW - 5, { persons: [], sandboxed: false, hosts: [] })])
    await readOwn(api, "ann")
    expect(loadFollows("ann").recipes.on).toBe(false)
  })

  it("does not keep a level this release does not know: changed elsewhere", async () => {
    answer = came(["garden", await requests(NOW - 9, { default: "friends" })])
    await settled()
    expect(loadForeign("ann")).toBeNull()
    expect(row(FOREIGN)).toContain(ELSEWHERE_TEXT)
  })

  it("offers nothing for a retired home and takes a record it holds all the same", async () => {
    answer = came(["old", await requests(NOW - 9)])
    await settled()
    expect(html()).not.toContain("old")
    expect(pressed(FOREIGN)).toEqual(["People I approve"])
  })
})

describe("RT-6.52 step 1f the standing of a setting", () => {
  const at = (f: Partial<Facts>) => standingOf({ saved: null, stated: 0, mine: [], side: NONE_FOUND, over: null, ...f })
  it("waits for the agents' list before it says \"not set\", and never says it unread", () => {
    expect([at({}), at({ mine: undefined }), at({ mine: null }), at({ side: UNREAD }), at({ side: READING })])
      .toEqual(["unset", "reading", "unset", "unread", "reading"])
    expect(at({ side: UNREAD, stated: 5 })).toBe("unread")
    expect(at({ side: UNREAD, stated: 5, saved: { iat: 4 } })).toBe("elsewhere")
    expect(at({ side: { ...NONE_FOUND, full: true }, saved: { iat: 4 } })).toBe("known")
  })
  it("starts over from a number, and a newer one locks it again", () => {
    expect([at({ stated: 5, over: 5 }), at({ stated: 6, over: 5 }), at({ side: UNREAD, over: 0 })]).toEqual(["started", "elsewhere", "started"])
    expect(at({ stated: 5, over: 5, saved: { iat: 6 } })).toBe("known")
  })
})

describe("the route in the browser", () => {
  it("answers null without the route, throws otherwise, and says what Try again did", async () => {
    const fetching = vi.fn()
    vi.stubGlobal("fetch", fetching)
    fetching.mockResolvedValueOnce(new Response("{}", { status: 404 }))
    expect(await httpApi("/").trustOwn()).toBeNull()
    fetching.mockResolvedValueOnce(new Response("{}", { status: 503 }))
    await expect(httpApi("/").trustOwn()).rejects.toThrow()
    fetching.mockResolvedValueOnce(new Response('{"did":"later"}'))
    expect(await httpApi("/").trustOwnRetry()).toBe("later")
    expect(fetching.mock.lastCall?.slice(0, 2)).toEqual(["/v1/trust/own/retry", expect.objectContaining({ method: "POST" })])
  })

  it("the mock's records pass the page's own checks", async () => {
    const mock = mockOwn("set", { anchor: "ann", home: "garden", person: "erin" })
    const read = await readOwn({ ...api, trustOwn: mock.own, keysList: async () => await mock.keys() as KeysView }, "ann")
    expect([read.approvals.state, loadApprovals("ann")?.default, loadForeign("ann")?.homes[0]?.people]).toEqual(["read", "most", ["erin"]])
  })
})
