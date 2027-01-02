// The Manage page's two whole settings over what the console's server answers (RT-6.52 step 1f, #1595), end to end
// from the route's state: records really signed, judged and shown by the page's own code.
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))

import { mockApi } from "../api/mock"
import { mockOwn } from "../api/mockOwn"
import { httpApi } from "../api/http"
import type { Ask, ConsoleApi, ForeignInfo, HomesAnswer, HomeRecord, KeysView, MyAgent, Operator, TrustOwn, TrustRetry } from "../api/types"
import { TrustRefused } from "../api/types"
import { CLICK_AGAIN } from "./signRun"
import { loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { chatApprovalsEnvelope, followEnvelope, mandateEnvelope, patternEnvelope, foreignRequestsEnvelope } from "../trust/build"
import { loadFollows, saveFollow } from "../trust/followStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import * as own from "../trust/ownSettings"
import { b64u, loads, parse, TERM_MAX, unb64u, type Bytes } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { KEYS_UNREAD, UNSIGNED } from "../trust/unsigned"
import { ForeignCell, UNKNOWN_EARLIER } from "./ForeignRequests"
import { GestureDialog } from "./GestureDialog"
import { useForeignAnswer, useForeignData, prepare, signRecord, WHY, type Plan } from "./ForeignAsk"
import { forget, leave, pageGlobals, render, scoped } from "./hookTestHelper"
import { isValidElement, type ReactElement, type ReactNode } from "react"
import { NO_RIGHT_TIP } from "./useMyAgents"
import { HomeRow, Homes, Inbox } from "./Homes"
import { PatternSwitch, signPattern, type PatternBy } from "./PatternSwitch"
import { useHomeSettings } from "./homeSettings"
import { LATER_TEXT, readOwn } from "./ownRead"
import { seenAny } from "./ownInTest"
import { SignedApprovals } from "./SignedApprovals"
import { ELSEWHERE_TEXT, NOT_SET, REMOVED_TEXT, UNREAD_TEXT } from "./SettingState"
import { CHANGED_TEXT, NONE_FOUND, READING, sideAfter, standingOf, UNREAD, type Facts, type Side } from "./standing"
import { FOLLOW_DEFAULT, OtherHomes, useFollowSave } from "./TrustFollow"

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
/** The trust state `/v1/my-agents` says beside the agents (#1812); undefined: a server that says none. */
let trust: { left: number; covered: string[]; waits?: string[]; waits_known?: false } | undefined
/** The own home whose row is open. */
let opened: string | null
const trustSend = vi.fn(async (_: { home: string; envelope: string }) => {})
const retry = vi.fn(async (): Promise<TrustRetry> => "waiting")
let who: Operator
let api: ConsoleApi
/** The page opened anew: what its readings gave lives as long as its `api`. */
const reopen = (): void => {
  forget()
  who = me
  api = {
    ...mockApi(), trustSend, trustOwnRetry: retry, keysList: async () => keys,
    trustOwn: async () => { if (answer instanceof Error) throw answer; return answer },
    me: async () => who,
  }
}

// how many of the browser's signature calls run: everything else a reading waits for is over within one turn of the loop
let busy = 0
for (const name of ["digest", "importKey", "verify"] as const) {
  const real = crypto.subtle[name].bind(crypto.subtle) as (...a: unknown[]) => Promise<unknown>
  Object.defineProperty(crypto.subtle, name, { value: async (...a: unknown[]) => { busy++; try { return await real(...a) } finally { busy-- } } })
}
const turn = setTimeout // the real one, also under fake timers
/** Every reading that began has ended, so none keeps anything in the storage of what comes next. */
const idle = async (): Promise<void> => { do await new Promise((go) => { turn(go, 0) }); while (busy > 0) }

/** A passkey of the person's, as the key list names it. */
async function newKey() {
  const made = await soft.credentials.create({}) as { rawId: ArrayBuffer; response: { getPublicKey(): ArrayBuffer } }
  return { credential_id: b64u(new Uint8Array(made.rawId)), alg: "ES256" as const, public_key: b64u(new Uint8Array(made.response.getPublicKey())), label: "k", added: 1 }
}

beforeEach(async () => {
  reopen()
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
  vi.stubGlobal("navigator", { credentials: soft.credentials })
  vi.stubGlobal("PublicKeyCredential", class {})
  const key = await newKey()
  cred = key.credential_id
  keys = { rp_id: "console.example", origin: ORIGIN, removed: [], keys: [key] }
  answer = { state: "complete", records: [] }
  mine = []
  trust = undefined
  opened = null
})
afterEach(async () => {
  leave()
  await idle()
  forget()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

const by = (iat: number) => ({ signer: "ann", signerKey: cred, rp: "console.example", now: iat })
const requests = (iat: number, over: Partial<Parameters<typeof foreignRequestsEnvelope>[0]> = {}) => foreignRequestsEnvelope({
  ...by(iat), default: "approved", homes: [{ home: "garden", level: "approved", people: ["erin", "carl"] }], until: iat + 30 * DAY, ...over })
const approvals = (iat: number, over: Partial<Parameters<typeof chatApprovalsEnvelope>[0]> = {}) =>
  chatApprovalsEnvelope({ ...by(iat), default: "most", homes: [], until: iat + 30 * DAY, ...over })
const came = (...rows: [string, Bytes][]): TrustOwn => ({ state: "complete", records: rows.map(([home, raw]) => ({ home, envelope: b64u(raw) })) })
const text = (raw: Bytes): string => new TextDecoder().decode(raw)
/** A copy as this browser keeps one, really signed. */
const kept = async (iat: number, over: Partial<SavedForeign> = {}): Promise<SavedForeign> => ({
  default: "nobody", homes: [], own: [], iat, until: iat + 30 * DAY, envelope: text(await requests(iat, { default: "nobody", homes: [] })), exp: iat + 7 * DAY, took: ["garden"], old: {}, failed: [], ...over })
const agent = (iat: number): MyAgent => ({ name: "a", home: "garden", last_login: 0, approvals: { level: "host", iat }, foreign_requests: { iat } })

const page = () => render(() => useHomeSettings({ api, me: who, data, mine: { agents: mine, ...(trust ? { trust, at: Date.now() } : {}) }, open: opened }))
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
    const p = page(), flow = { steps: ["foreign" as const], at: 0, wanted: "picked" as const, seen: seenAny }
    const dialog = renderToStaticMarkup(<GestureDialog a={p.approvals} f={p.foreign} s={{ ...p.settings, flow }} data={data} />)
    expect(dialog).not.toContain(UNKNOWN_EARLIER)
  })

  it("3. changed elsewhere: an agent states a higher number than what was found, or one where nothing was", async () => {
    for (const records of [came(), came(["garden", await approvals(NOW - 9)], ["garden", await requests(NOW - 9)])]) {
      reopen()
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
      // what holds is still not shown: no level is pressed and the page says why, until one is picked
      for (const label of [APPROVALS, FOREIGN]) {
        expect(pressed(label)).toEqual([])
        expect(row(label)).toContain(ELSEWHERE_TEXT)
        expect(row(label)).not.toContain("Start over")
      }
      expect(html()).not.toContain("Approval classes")
      expect(page().settings.pending).toBe(false)
      page().foreign.pick("nobody")
      page().approvals.pick("none")
      expect([pressed(APPROVALS), pressed(FOREIGN)]).toEqual([["Off"], ["Nobody"]])
      expect(row(APPROVALS)).toContain("— → Off")
      expect(row(APPROVALS)).toContain("Approval classes")
      expect(html()).not.toContain(ELSEWHERE_TEXT)
    }
  })

  it("3. changed elsewhere: two records of one second, and a subject so full that one may be gone", async () => {
    const two = came(["garden", await requests(NOW - 9)], ["recipes", await requests(NOW - 9, { default: "nobody" })])
    const bare = await requests(NOW - 9, { signer: "someone" })
    const full = came(...Array.from({ length: own.SUBJECT_KEEPS }, (): [string, Bytes] => ["garden", bare]))
    for (const records of [two, full]) {
      reopen()
      answer = records
      await settled()
      expect(row(FOREIGN)).toContain(ELSEWHERE_TEXT)
      expect(shut(FOREIGN)).toBe(true)
    }
    // of one second with the copy kept here: that one is in doubt too
    reopen()
    saveForeign("ann", await kept(NOW - 9))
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
      expect(row(label)).not.toContain(NOT_SET)
    }
    expect(html()).toMatch(/Could not be read.*Try again: Default Settings.*Start over: Default Settings/) // in this order
    expect([UNREAD_TEXT, ">Try again<", ">Start over<"].map((t) => html().split(t).length - 1)).toEqual([1, 1, 1])
    // with a copy of its own the page works as before
    reopen()
    saveForeign("ann", await kept(NOW - 9))
    await settled()
    expect([pressed(FOREIGN), shut(FOREIGN)]).toEqual([["Nobody"], false])
    // and says all the same that it could not be read; "Start over" is for the setting without a copy alone
    expect(html()).toContain("Try again: Default Settings")
    page().approvals.startOver()
    expect(row(FOREIGN)).toContain(UNREAD_TEXT)
    expect(row(FOREIGN)).toContain(`Try again: ${FOREIGN}`)
    expect(html()).not.toContain("Start over")
  })

  it("5b. after Start over nothing is pressed, until a reading says that nothing was ever set", async () => {
    answer = { state: "unreadable", records: [] }
    await settled()
    page().approvals.startOver()
    page().foreign.startOver()
    for (const label of [APPROVALS, FOREIGN]) {
      expect([pressed(label), shut(label)]).toEqual([[], false])
      expect(row(label)).toContain(UNREAD_TEXT)
    }
    answer = came()
    page().foreign.own.again()
    await vi.waitFor(() => { expect(row(FOREIGN)).toContain(NOT_SET) })
    expect([pressed(APPROVALS), pressed(FOREIGN)]).toEqual([["All"], []])
    expect(html()).not.toMatch(/Changed elsewhere|Could not be read/)
  })

  it("5b. after Start over a pick says what it sets, also where that is the level the page starts from", async () => {
    answer = { state: "unreadable", records: [] }
    await settled()
    page().approvals.startOver()
    page().foreign.startOver()
    page().approvals.pick(page().approvals.base.def)
    page().foreign.pick(page().foreign.base.def)
    expect(row(APPROVALS)).toContain("— → All")
    expect(row(FOREIGN)).toMatch(/approvals-moves">— → /)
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
    reopen()
    answer = { state: "unreadable", records: [] }
    vi.stubGlobal("localStorage", pageGlobals().localStorage)
    await settled()
    retry.mockResolvedValueOnce("later")
    page().foreign.own.again()
    await vi.waitFor(() => { expect(html()).toContain(LATER_TEXT) })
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
    saveForeign("ann", await kept(NOW - 50))
    answer = came(["garden", older])
    await settled()
    expect([loadForeign("ann")?.iat, pressed(FOREIGN)]).toEqual([NOW - 50, ["Nobody"]])
    reopen()
    answer = came(["garden", older], ["garden", newer], ["recipes", newer])
    await settled()
    expect(loadForeign("ann")).toMatchObject({ iat: NOW - 9, took: ["garden", "recipes"], old: {}, own: [] })
    expect(pressed(FOREIGN)).toEqual(["People I approve"])
    reopen()
    answer = came(["garden", older])
    await settled()
    expect(loadForeign("ann")?.iat).toBe(NOW - 9)
  })

  it("keeps apart the homes that still run the copy's record and those that took the one read back", async () => {
    saveForeign("ann", await kept(NOW - 50, { took: ["garden", "recipes"] }))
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
    answer = came(["recipes", await follow("recipes", NOW - 9)], ["garden", await follow("garden", NOW - 9, { persons: ["erin", "carl"] })])
    expect((await readOwn(api, "ann")).approvals).toMatchObject(NONE_FOUND)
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

// ---- What a click signs, and what is known over several readings.

let polls = 0
/** One more reading of the open page: a change of the key list asks for one at once. */
const poll = async (): Promise<void> => {
  const turn = page().foreign.own.turn
  polls += 1
  page().approvals.setView({ ...keys, removed: [...keys.removed, { credential_id: `gone-${polls}`, at: 1 }] })
  page()
  page()
  await vi.waitFor(() => { expect(page().foreign.own.turn).toBeGreaterThan(turn) })
}
const signs = () => vi.spyOn(soft.credentials, "get")
const keptApprovals = async (iat: number, over: Partial<SavedApprovals> = {}): Promise<SavedApprovals> => ({
  default: "host", homes: [], iat, until: iat + 30 * DAY, envelope: text(await approvals(iat, { default: "host" })), exp: iat + 7 * DAY, took: ["garden"], old: {}, failed: [], ...over })
const FAILED = new Error("down")
/** The record with a signature that does not verify. */
const forged = (raw: Bytes): Bytes => {
  const env = loads(raw) as { proofs: { assertion: { signature: string } } }, sig = env.proofs.assertion.signature
  return new TextEncoder().encode(text(raw).replace(sig, b64u(unb64u(sig).map((x, i, all) => i === all.length - 1 ? x ^ 1 : x) as Bytes)))
}
const drawn = (): string => { const p = page(); return renderToStaticMarkup(<GestureDialog a={p.approvals} f={p.foreign} s={p.settings} data={data} />) }

describe("RT-6.52 step 1b a gesture signs what the page showed at the click, or nothing", () => {
  /** Picks for both settings and opens the first question. */
  const pickBoth = async (): Promise<void> => {
    await poll()
    page().approvals.pick("host")
    page().foreign.pick("nobody")
    page().settings.sign()
    expect(page().settings.flow?.steps).toEqual(["approvals", "foreign"])
  }

  it("a setting that locks closes the open question, and an old click signs nothing", async () => {
    await settled()
    await pickBoth()
    const old = page(), get = signs()
    expect(drawn()).toContain("Host only")
    answer = FAILED
    await poll()
    expect(page().settings.flow).toBeNull()
    expect(drawn()).toBe("")
    old.settings.gesture()
    for (const go of [old.approvals.go("picked"), old.approvals.go("off"), old.approvals.go("renew"), old.approvals.go("again"),
      old.foreign.sign("picked"), old.foreign.sign("renew")]) expect(await go).toBe(false)
    expect((await old.foreign.signLast()).saved).toBeNull()
    old.foreign.again()
    expect([get, trustSend].map((f) => f.mock.calls.length)).toEqual([0, 0])
    for (const which of ["approvals", "foreign"] as const) expect(page()[which].againNote?.text).toBe(CHANGED_TEXT)
  })

  it("the second question closes too where foreign requests lock before it is answered", async () => {
    await settled()
    await pickBoth()
    page().settings.gesture()
    await vi.waitFor(() => { expect(page().settings.flow?.at).toBe(1) })
    const old = page()
    mine = [agent(NOW + 200)]
    expect(page().settings.flow).toBeNull()
    const sent = trustSend.mock.calls.length
    expect(await old.foreign.sign("picked")).toBe(false)
    expect(trustSend).toHaveBeenCalledTimes(sent)
  })

  it("\"Turn signing off?\" closes, alone and before foreign requests", async () => {
    for (const both of [false, true]) {
      reopen()
      answer = came()
      await settled()
      await poll()
      page().approvals.pick("none")
      if (both) page().foreign.pick("nobody")
      page().settings.sign()
      const asks = () => { const p = page(); return both ? p.settings.asksOff : p.approvals.asking }
      expect(asks()).toBe(true)
      answer = FAILED
      await poll()
      expect(asks()).toBe(false)
    }
  })

  /** What may change while the pop-up of the fresh login is open. */
  const CHANGES: [string, () => Promise<void>][] = [
    ["another tab signed", async () => { saveApprovals("ann", await keptApprovals(NOW - 5)); saveForeign("ann", await kept(NOW - 5)) }],
    ["an agent states a newer number", async () => { mine = [agent(NOW - 5)]; page() }],
    ["a newer record was read back", async () => {
      answer = came(["garden", await approvals(NOW - 5)], ["garden", await requests(NOW - 5)])
      await poll()
    }],
    ["the copy went", async () => { vi.stubGlobal("localStorage", pageGlobals().localStorage) }],
  ]
  it.each(CHANGES)("signs nothing after the pop-up where meanwhile %s", async (_what, change) => {
    for (const go of [
      () => page().approvals.go("picked"), () => page().foreign.sign("picked"),
      () => page().approvals.go("renew"), () => page().foreign.sign("renew"),
    ]) {
      reopen()
      vi.stubGlobal("localStorage", pageGlobals().localStorage)
      answer = came(["garden", await approvals(NOW - 9)], ["garden", await requests(NOW - 9)])
      mine = []
      const pop = { closed: false, close: () => {} }
      vi.stubGlobal("window", { ...window, open: () => pop })
      await settled()
      await poll()
      page().approvals.pick("host")
      page().foreign.pick("nobody")
      const get = signs()
      who = { ...me, loginFreshUntil: Date.now() - 1 } as Operator
      const done = go()
      await change()
      get.mockClear()
      who = me
      pop.closed = true
      expect(await done).toBe(false)
      expect([get, trustSend].map((f) => f.mock.calls.length)).toEqual([0, 0])
      const p = page()
      expect([p.approvals.note?.text, p.foreign.note?.text]).toContain(CHANGED_TEXT)
    }
  })

  it("goes on after the pop-up where nothing changed", async () => {
    const pop = { closed: false, close: () => {} }
    vi.stubGlobal("window", { ...window, open: () => pop })
    await settled()
    await poll()
    page().foreign.pick("nobody")
    who = { ...me, loginFreshUntil: Date.now() - 1 } as Operator
    const done = page().foreign.sign("picked")
    who = me
    pop.closed = true
    expect(await done).toBe(true)
    expect(loadForeign("ann")?.default).toBe("nobody")
  })

  it("the question over approvals closes where another tab signed them meanwhile", async () => {
    await settled()
    await pickBoth()
    saveApprovals("ann", await keptApprovals(NOW - 5))
    const get = signs()
    page().settings.gesture()
    await vi.waitFor(() => { expect(page().settings.flow).toBeNull() })
    expect(get).not.toHaveBeenCalled()
    expect(page().approvals.base.def).toBe("host")
  })

  /** What may change while the passkey prompt is open; each says whether the page is still there to say so. */
  const DURING: [string, () => Promise<void> | void, boolean][] = [
    ...CHANGES.map(([what, change]): [string, () => Promise<void>, boolean] => [what, change, true]),
    ["the reading failed and there is no copy", async () => { vi.stubGlobal("localStorage", pageGlobals().localStorage); answer = FAILED; await poll() }, true],
    ["another person signed in", () => { who = { username: "bob", anchor: "bob" } as unknown as Operator; page() }, true],
    ["the page was left", leave, false],
  ]
  it.each(DURING)("sends and keeps nothing after the gesture where meanwhile %s", async (_what, change, there) => {
    for (const [pick, go] of [
      ["host", () => page().approvals.go("picked")], ["none", () => page().approvals.go("off")], [null, () => page().approvals.go("renew")],
      ["nobody", () => page().foreign.sign("picked")], [null, () => page().foreign.sign("renew")],
    ] as [string | null, () => Promise<boolean>][]) {
      leave()
      await idle()
      reopen()
      vi.restoreAllMocks()
      trustSend.mockClear()
      vi.stubGlobal("localStorage", pageGlobals().localStorage)
      answer = came(["garden", await approvals(NOW - 9)], ["garden", await requests(NOW - 9)])
      mine = []
      await settled()
      await poll()
      if (pick === "nobody") page().foreign.pick(pick)
      else if (pick !== null) page().approvals.pick(pick as "host")
      const real = soft.credentials.get
      let after: unknown[] = []
      signs().mockImplementationOnce(async (o) => {
        const signed = await real(o)
        await change()
        after = [loadApprovals("ann"), loadForeign("ann")]
        return signed
      })
      expect(await go()).toBe(false)
      expect([after.length, trustSend.mock.calls.length]).toEqual([2, 0]) // the gesture was made
      expect([loadApprovals("ann"), loadForeign("ann"), loadApprovals("bob"), loadForeign("bob")]).toEqual([...after, null, null])
      const p = page()
      if (there) expect([p.approvals.note?.text, p.foreign.note?.text]).toContain(CHANGED_TEXT)
    }
  })

  it("a setting without a signature goes nowhere where another person came while the key list was asked", async () => {
    keys = { rp_id: "", origin: "", keys: [], removed: [] }
    await settled()
    page().approvals.setView(keys)
    page().foreign.pick("nobody")
    page()
    api.keysList = async () => { who = { username: "bob", anchor: "bob" } as unknown as Operator; page(); return keys }
    expect(await page().foreign.sign("picked")).toBe(false)
    expect([trustSend.mock.calls.length, loadForeign("ann"), loadForeign("bob")]).toEqual([0, null, null])
  })

  it("Yes, and here sends and keeps nothing after the gesture where meanwhile something changed", async () => {
    const record = await requests(NOW - 9)
    const foreign: ForeignInfo = { from: "person", who: "erin", home: "recipes", post: "p", iat: NOW - 9, known: NOW - 9, record: b64u(record) }
    const homes = { ...data, names: { "s-erin": "erin" } } as HomesAnswer
    const plan = await prepare(foreign, me, { homes, keys, own: NONE_FOUND }, NOW) as Plan
    const start = { api, me, data: { homes, keys, own: NONE_FOUND }, ask: { id: "a", home: "recipes", foreign } as unknown as Ask & { foreign: ForeignInfo } }
    let props = { ...start, answer: vi.fn() as never, onAnswered: () => {} }
    const box = () => render(() => useForeignAnswer(props))
    for (const [change, there, sends] of [
      [() => {}, true, 2],
      [async () => { saveForeign("ann", await kept(NOW - 5)) }, true, 0],
      [() => { props = { ...props, data: { ...start.data, own: { ...NONE_FOUND, above: NOW - 5 } } }; box() }, true, 0],
      [() => { props = { ...props, ask: { ...start.ask, foreign: { ...foreign, known: NOW - 5 } } }; box() }, true, 0],
      [() => { props = { ...props, me: { username: "bob", anchor: "bob" } as unknown as Operator }; box() }, true, 0],
      [leave, false, 0],
    ] as [() => unknown, boolean, number][]) {
      leave()
      await idle()
      reopen()
      vi.restoreAllMocks()
      trustSend.mockClear()
      vi.stubGlobal("localStorage", pageGlobals().localStorage)
      const answered = vi.fn(async () => ({ kind: "confirmed" as const }))
      props = { ...start, api, answer: answered as never, onAnswered: () => {} }
      const real = soft.credentials.get
      let after: SavedForeign | null = null
      signs().mockImplementationOnce(async (o) => { const signed = await real(o); await change(); after = loadForeign("ann"); return signed })
      box().sign(plan)
      await vi.waitFor(() => { expect([box().busy, box().note === null && there]).toEqual([false, false]) })
      expect([trustSend.mock.calls.length, answered.mock.calls.length]).toEqual([sends, sends > 0 ? 1 : 0])
      if (sends > 0) continue
      expect([loadForeign("ann"), loadForeign("bob")]).toEqual([after, null])
      if (there) expect(box().note?.text).toBe(CHANGED_TEXT)
    }
  })

  it("a follow form sends and keeps nothing after the gesture where meanwhile something changed", async () => {
    const home = data.member?.[0]
    if (home === undefined) throw new Error("no member home")
    const on = { ...FOLLOW_DEFAULT, on: true }
    const second = { ...on, until: NOW + DAY, owner: "erin" }
    let to: Parameters<typeof useFollowSave>[0]
    const form = () => render(() => useFollowSave(to))
    for (const change of [
      () => { saveFollow("ann", "recipes", second) },
      () => { to = { ...to, home: { ...home, owner_anchor: "zoe" } }; form() },
      () => { to = { ...to, anchor: "bob" }; form() },
      leave,
    ]) {
      leave()
      await idle()
      reopen()
      vi.restoreAllMocks()
      vi.stubGlobal("localStorage", pageGlobals().localStorage)
      to = { api, anchor: "ann", home, keys: "key", onSaved: () => {} }
      await vi.waitFor(() => { expect(form().ready).toBe(true) })
      const real = soft.credentials.get
      let after = {}
      signs().mockImplementationOnce(async (o) => { const signed = await real(o); change(); after = loadFollows("ann"); return signed })
      expect(await form().save(on)).toBe(false)
      expect(trustSend).not.toHaveBeenCalled()
      expect([loadFollows("ann"), loadFollows("bob")]).toEqual([after, {}])
    }
  })

  it("an ended follow's notice: Accept opens that home's form, Leave puts the notice away", () => {
    const home = data.member?.[0]
    if (home === undefined) throw new Error("no member home")
    saveFollow("ann", "recipes", { ...FOLLOW_DEFAULT, on: true, until: NOW + DAY, owner: "bob" }) // followed bob; the home moved to erin
    const inner = () => render(() => {
      const shell = OtherHomes({ api, me, names: data.names, member: data.member ?? [] }) as unknown as El & { type: (p: unknown) => unknown }
      return elementsDeep(shell.type(shell.props))
    })
    const button = (label: string) => inner().find((e) => e.type === "button" && e.props["aria-label"] === label)
    const open = () => inner().some((e) => e.type === "li" && String(e.props.className ?? "").includes("home-row--open"))
    expect(button("Accept from the new owner in recipes")).toBeDefined() // names {} shows "the new owner"
    expect(open()).toBe(false)
    ;(button("Accept from the new owner in recipes")?.props as { onClick: () => void }).onClick()
    expect(open()).toBe(true) // that home's form opens
    ;(button("Leave recipes as it is")?.props as { onClick: () => void }).onClick()
    expect(button("Accept from the new owner in recipes")).toBeUndefined() // the notice is put away
    expect(loadFollows("ann").recipes?.left).toBe("erin")
  })

  it("draws the notice for an error text and none for an empty one (#1892)", async () => {
    vi.stubGlobal("document", { addEventListener: () => {}, removeEventListener: () => {} })
    const inner = () => render(() => {
      const shell = Homes({ api, me }) as unknown as El & { type: (p: unknown) => unknown }
      return elementsNamed(shell.type(shell.props), ["ErrorNote"])
    })
    const notice = () => inner().find((e) => e.props.className === "notice")
    api = { ...api, homes: vi.fn(async () => { throw new Error("boom") }) }
    await vi.waitFor(() => { expect(notice()).toBeDefined() })
    expect(inner().some((e) => e.props.children === "boom")).toBe(true)
    forget() // a thrown Error with no message lands as "" — no notice may stand, not an empty box
    const empty = vi.fn(async () => { throw new Error("") })
    api = { ...api, homes: empty }
    inner() // mounts anew: the load runs and its catch sets the empty error
    await vi.waitFor(() => { expect(empty).toHaveBeenCalled() })
    await new Promise((ok) => setTimeout(ok, 0)) // the rejection's catch has run
    await new Promise((ok) => setTimeout(ok, 0))
    expect(notice()).toBeUndefined()
  })

  it("draws the inbox only where the answer offers something (#1892)", async () => {
    vi.stubGlobal("document", { addEventListener: () => {}, removeEventListener: () => {} })
    const inner = () => render(() => {
      const shell = Homes({ api, me }) as unknown as El & { type: (p: unknown) => unknown }
      return elementsNamed(shell.type(shell.props), ["OfferedInbox"])
    })
    const inbox = () => inner().find((e) => e.type === Inbox)
    const offered = vi.fn(async () => ({ ...data, offered: [{ name: "projekt-x", owner: "sub-alice", public: true } as HomeRecord] }))
    api = { ...api, homes: offered }
    await vi.waitFor(() => { expect(inbox()).toBeDefined() })
    forget()
    const none = vi.fn(async () => ({ ...data, offered: [] }))
    api = { ...api, homes: none }
    inner() // mounts anew: the load runs with the empty offered list
    await vi.waitFor(() => { expect(none).toHaveBeenCalled() })
    await new Promise((ok) => setTimeout(ok, 0))
    await new Promise((ok) => setTimeout(ok, 0))
    expect(inbox()).toBeUndefined() // offered: [] draws no inbox node
  })

  describe("a passkey removed while a form stands open, another one is left (#1768)", () => {
    const home = data.member?.[0] as NonNullable<HomesAnswer["member"]>[number]
    const on = { ...FOLLOW_DEFAULT, on: true }
    let second: Awaited<ReturnType<typeof newKey>>, both: KeysView, left: KeysView
    beforeEach(async () => {
      second = await newKey()
      both = { ...keys, keys: [keys.keys[0], second] }
      left = { ...keys, keys: [second], removed: [{ credential_id: cred, at: NOW }] }
      keys = both
    })
    /** The passkeys the browser was asked for, one a gesture; `during` runs within each. */
    const asked = (during = (): void => {}): string[] => {
      const real = soft.credentials.get, ids: string[] = []
      signs().mockImplementation(async (o) => {
        ids.push(...(o.publicKey?.allowCredentials ?? []).map((c) => b64u(new Uint8Array(c.id as ArrayBuffer))))
        const signed = await real(o)
        during()
        return signed
      })
      return ids
    }
    const signerOf = (n: number): unknown => parse(unb64u((loads(new TextEncoder().encode(trustSend.mock.calls[n][0].envelope)) as { object: string }).object))[1].signer_key

    it.each([["the page's list", () => both], ["one it read itself", () => null]] as [string, () => KeysView | null][])("in this tab: the follow form never asks for it, opened with %s", async (_what, first) => {
      const ids = asked(), list = vi.spyOn(api, "keysList")
      const form = (view: KeysView | null) => render(() => useFollowSave({ api, anchor: "ann", home, keys: "key", view, onSaved: () => {} }))
      await vi.waitFor(() => { expect(form(first()).ready).toBe(true) })
      expect(list).toHaveBeenCalledTimes(first() === null ? 1 : 0)
      keys = left
      await form(left).save(on)
      expect(ids).toEqual([second.credential_id])
      expect(signerOf(0)).toBe(second.credential_id)
    })

    it("in this tab while the fresh login's pop-up is open: no passkey is asked for", async () => {
      const ids = asked()
      vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
      const stale = { ...me, loginFreshUntil: Date.now() - 1, freshLogin: "/login?fresh=1" } as Operator
      const form = (view: KeysView) => render(() => useFollowSave({ api, anchor: "ann", home, keys: "key", view, onSaved: () => {}, fresh: { me: stale, onMe: () => {} } }))
      vi.spyOn(api, "me").mockImplementation(async () => { form(left); return { ...stale, loginFreshUntil: Date.now() + 600_000 } })
      expect(await form(both).save(on)).toBe(false)
      expect(form(left).state).toBe(CHANGED_TEXT)
      expect([ids, trustSend.mock.calls.length]).toEqual([[], 0])
    })

    it("in another tab: the follow form sends and keeps nothing after the gesture, then signs with the one that is left", async () => {
      const ids = asked(() => { keys = left })
      let view = both
      const form = () => render(() => useFollowSave({ api, anchor: "ann", home, keys: "key", view, onSaved: () => {}, onKeys: (v) => { view = v } }))
      expect(await form().save(on)).toBe(true) // what is picked stays
      expect(form().state).toBe(CHANGED_TEXT)
      expect([trustSend.mock.calls.length, loadFollows("ann"), view]).toEqual([0, {}, left])
      await form().save(on)
      expect(ids).toEqual([cred, second.credential_id])
      expect(signerOf(0)).toBe(second.credential_id)
    })

    it.each([["the page's list", () => both], ["one it read itself", () => null]] as [string, () => KeysView | null][])("the list cannot be read after the gesture: the follow form keeps its passkey, by %s, and the next click signs with it", async (_what, view) => {
      // the passkey this browser made is not on the list any more, the other one is
      localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: "b2xk", pub: "x", alg: "ES256", label: "k" }))
      const read = async () => both, list = vi.spyOn(api, "keysList").mockImplementation(read)
      let down = true
      const ids = asked(() => { if (down) list.mockRejectedValueOnce(new Error("down")) })
      const form = () => render(() => useFollowSave({ api, anchor: "ann", home, keys: "key", view: view(), onSaved: () => {} }))
      await vi.waitFor(() => { expect(form().ready).toBe(true) })
      expect(await form().save(on)).toBe(true) // what is picked stays
      expect([form().state, form().ready, trustSend.mock.calls.length, loadFollows("ann")]).toEqual([KEYS_UNREAD, true, 0, {}])
      down = false
      expect(await form().save(on)).toBe(true)
      expect([ids, signerOf(0)]).toEqual([[cred, cred], cred])
    })

    it.each(["approvals", "foreign"] as const)("the list cannot be read after the gesture: %s keeps what is picked and the page its list, and the next click sends", async (which) => {
      await settled()
      page().approvals.setView(both)
      if (which === "approvals") page().approvals.pick("host"); else page().foreign.pick("nobody")
      const sign = (): Promise<boolean> => which === "approvals" ? page().approvals.go("picked") : page().foreign.sign("picked")
      const list = vi.spyOn(api, "keysList")
      let down = true
      asked(() => { if (down) list.mockRejectedValueOnce(new Error("down")) })
      expect(await sign()).toBe(false)
      expect([page()[which].note?.text, trustSend.mock.calls.length, loadApprovals("ann"), loadForeign("ann"), page().approvals.view]).toEqual([KEYS_UNREAD, 0, null, null, both])
      down = false
      expect(await sign()).toBe(true) // nothing is picked anew
      expect(trustSend).toHaveBeenCalled()
    })

    it.each(["approvals", "foreign"] as const)("in another tab: %s sends nothing after the gesture, then signs with the one that is left", async (which) => {
      // no `key-added` here: with none that counts for approvals any listed key signs
      const ids = asked(() => { keys = left })
      await settled()
      page().approvals.setView(both)
      const pick = (): Promise<boolean> => {
        if (which === "approvals") { page().approvals.pick("host"); return page().approvals.go("picked") }
        page().foreign.pick("nobody")
        return page().foreign.sign("picked")
      }
      expect(await pick()).toBe(false)
      expect(page()[which].note?.text).toBe(CHANGED_TEXT)
      expect([trustSend.mock.calls.length, loadApprovals("ann"), loadForeign("ann"), page().approvals.view]).toEqual([0, null, null, left])
      expect(await pick()).toBe(true)
      expect(ids).toEqual([cred, second.credential_id])
    })
  })

  it("a follow is saved only once the reading ended, complete or not", async () => {
    const home = data.member?.[0]
    if (home === undefined) throw new Error("no member home")
    const form = () => { const { reads } = page(); return { reads, home } }
    for (const [ends, now] of [[came(), false], [{ state: "unreadable", records: [] } as TrustOwn, false], [{ state: "reading", records: [] } as TrustOwn, true]] as const) {
      reopen()
      answer = ends
      expect(form().reads).toBe(true)
      await settled()
      expect(form().reads).toBe(now)
    }
    reopen()
    const save = (reads: boolean) => render(() => useFollowSave({ api, anchor: "ann", home, keys: "key", reads, onSaved: () => {} }))
    await vi.waitFor(() => { expect(save(false).ready).toBe(true) })
    expect(save(true).ready).toBe(false)
    await save(true).save({ ...FOLLOW_DEFAULT, on: true })
    expect(trustSend).not.toHaveBeenCalled()
    await save(false).save({ ...FOLLOW_DEFAULT, on: true })
    expect(trustSend).toHaveBeenCalledTimes(1)
  })

  describe("a follow form and a login older than 10 minutes (#1812)", () => {
    const stale = { ...me, loginFreshUntil: Date.now() - 1, freshLogin: "/login?fresh=1" } as Operator
    const blocked = (): void => { vi.stubGlobal("window", { open: () => null, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } }) }
    const closed = (): void => { vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } }) }
    const on = { ...FOLLOW_DEFAULT, on: true }
    let login: Operator
    const onMe = vi.fn()
    const ready = async () => {
      const home = data.member?.[0]
      if (home === undefined) throw new Error("no member home")
      login = stale
      onMe.mockClear()
      const form = () => render(() => useFollowSave({ api, anchor: "ann", home, keys: "key", onSaved: () => {}, fresh: { me: login, onMe } }))
      await vi.waitFor(() => { expect(form().ready).toBe(true) })
      return form
    }

    it("gets its fresh login before the passkey is asked for", async () => {
      const form = await ready()
      const get = signs()
      blocked()
      expect(await form().save(on)).toBe(true) // nothing to draw anew
      expect(form().note).toEqual({ text: "Sign-in pop-up blocked.", login: "/login?fresh=1" })
      expect([get, trustSend].map((f) => f.mock.calls.length)).toEqual([0, 0]) // no gesture, nothing sent
      closed()
      vi.spyOn(api, "me").mockResolvedValue({ ...stale, loginFreshUntil: Date.now() + 600_000 })
      await form().save(on)
      expect(form().note).toBeNull()
      expect(onMe).toHaveBeenCalled()
      expect(trustSend).toHaveBeenCalledTimes(1)
    })

    it("opens the window inside the click, then checks the form, then asks the passkey, then sends (#1812)", async () => {
      const form = await ready()
      const events: string[] = []
      const pop = { closed: false }
      vi.stubGlobal("window", { open: () => { events.push("window"); return pop }, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
      api = { ...api, me: async () => { events.push("me"); return { ...stale, loginFreshUntil: Date.now() + 600_000 } } }
      const real = soft.credentials.get
      const get = signs()
      get.mockImplementation(async (o) => { events.push("passkey"); return real(o) })
      trustSend.mockImplementation(async () => { events.push("send") })
      const pending = form().save(on)
      expect(events).toEqual(["window"]) // the pop-up opens inside the click: nothing is awaited before it
      expect(get).not.toHaveBeenCalled()
      pop.closed = true // the pop-up closes; /v1/me says the login is fresh now
      await pending
      expect(events).toEqual(["window", "me", "passkey", "send"])
      // the page left while the window stood open: the check after the window stops the save before the passkey
      events.length = 0
      get.mockClear()
      trustSend.mockClear()
      pop.closed = false
      login = stale // old again: the window comes first
      const pending2 = form().save(on)
      expect(events).toEqual(["window"])
      leave() // the page goes while the pop-up stands open
      pop.closed = true
      expect(await pending2).toBe(false)
      expect(events).toEqual(["window", "me"])
      expect(get).not.toHaveBeenCalled()
      expect(trustSend).not.toHaveBeenCalled()
      expect(form().state).toBe(CHANGED_TEXT)
    })

    it("sends nothing, and asks for no passkey, where the follow changed while the pop-up was open", async () => {
      const form = await ready()
      const get = signs()
      closed()
      vi.spyOn(api, "me").mockImplementation(async () => {
        saveFollow("ann", "recipes", { ...on, until: NOW + DAY, owner: "erin" }) // another tab saved a newer one
        return { ...stale, loginFreshUntil: Date.now() + 600_000 }
      })
      expect(await form().save(on)).toBe(false)
      expect(form().state).toBe(CHANGED_TEXT)
      expect([get, trustSend].map((f) => f.mock.calls.length)).toEqual([0, 0])
    })

    it("a next save takes the note of the pop-up away", async () => {
      const form = await ready()
      blocked()
      await form().save(on)
      expect(form().note).not.toBeNull()
      login = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator // signed in elsewhere since: no pop-up
      form()
      await form().save(on)
      expect(form().state).toContain("Sent.")
      expect(form().note).toBeNull() // not "Sign-in pop-up blocked." beside "Sent."
    })

    it("a login that runs out during the gesture gets the link of a fresh one", async () => {
      const form = await ready()
      login = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator
      form()
      trustSend.mockRejectedValueOnce(new TrustRefused("login_stale", 403, "/login?fresh=1"))
      await form().save(on)
      expect(form().note).toEqual({ text: "Your login is older than 10 minutes: sign in again, then send.", login: "/login?fresh=1" })
      expect(form().state).toBeNull()
      trustSend.mockRejectedValueOnce(new TrustRefused("refused", 403)) // no link: a plain line
      await form().save(on)
      expect(form().state).toContain("no agent of yours runs there, or the right is not there yet")
      expect(form().note).toBeNull()
    })

    it("tells a browser that wants a new click after the pop-up from a cancelled gesture", async () => {
      const form = await ready()
      const refuse = (): void => { signs().mockRejectedValueOnce(new DOMException("needs a click", "NotAllowedError")) }
      closed()
      vi.spyOn(api, "me").mockResolvedValue({ ...stale, loginFreshUntil: Date.now() + 600_000 })
      refuse()
      await form().save(on)
      expect(form().state).toBe(CLICK_AGAIN)
      expect(trustSend).not.toHaveBeenCalled()
      login = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator // within a click: the person cancelled
      form()
      refuse()
      await form().save(on)
      expect(form().state).toBe("The gesture was cancelled.")
    })

    it("a second click while a save runs starts no second passkey request", async () => {
      const form = await ready()
      login = { ...stale, loginFreshUntil: Date.now() + 600_000 } as Operator // fresh: no pop-up, straight to the passkey
      form()
      const get = signs()
      const real = soft.credentials.get
      let release: () => void = () => {}
      get.mockImplementationOnce(async (o) => { await new Promise<void>((ok) => { release = ok }); return real(o) })
      const first = form().save(on)
      await vi.waitFor(() => { expect(form().busy).toBe(true) })
      await vi.waitFor(() => { expect(get.mock.calls.length).toBe(1) }) // the gesture is asked for
      expect(await form().save(on)).toBe(true) // the second click: one save runs, it starts nothing anew
      expect(get.mock.calls.length).toBe(1) // no second passkey request
      release()
      await first
      expect(trustSend).toHaveBeenCalledTimes(1) // one send, from the first click
    })
  })

  it("a follow form saves nothing over a newer follow than it was drawn from", async () => {
    const home = data.member?.[0]
    if (home === undefined) throw new Error("no member home")
    const form = () => render(() => useFollowSave({ api, anchor: "ann", home, keys: "key", onSaved: () => {} }))
    await vi.waitFor(() => { expect(form().ready).toBe(true) })
    const get = signs()
    saveFollow("ann", "recipes", { ...FOLLOW_DEFAULT, on: true, until: NOW + DAY, owner: "erin" })
    expect(await form().save({ ...FOLLOW_DEFAULT, on: true })).toBe(false)
    expect(form().state).toBe(CHANGED_TEXT)
    expect([get, trustSend].map((f) => f.mock.calls.length)).toEqual([0, 0])
    await form().save({ ...FOLLOW_DEFAULT, on: true }) // the form shows the newer one now
    expect(trustSend).toHaveBeenCalledTimes(1)
  })

  it("another person who signs in gets a page of their own; a late anchor is the same person", () => {
    const at = (m: Partial<Operator>) => (render(() => Homes({ api, me: m as Operator })) as { key: string | null; props: { other: boolean } })
    const first = at({ username: "ann" }).key
    expect(at({ username: "ann", anchor: "ann" }).key).toBe(first)
    const bob = at({ username: "bob", anchor: "bob" })
    expect([bob.key === first, bob.props.other]).toEqual([false, true])
    expect(at({ username: "bob", anchor: "bob" }).key).toBe(bob.key)
    expect(at({ username: "bob", anchor: "bob-2" }).key).not.toBe(bob.key)
  })

  it("a reading that began for the former person is not shown, and says nothing of the next one", async () => {
    answer = came(["garden", await requests(NOW - 9, { default: "friends" })])
    await settled()
    expect(row(FOREIGN)).toContain(ELSEWHERE_TEXT)
    forget() // the page of the next person, in the same tab
    who = { username: "bob", anchor: "bob" } as unknown as Operator
    answer = came()
    await settled()
    expect(row(FOREIGN)).toContain(NOT_SET)
  })
})

describe("RT-6.52 step 1f what was known stays known", () => {
  it("a failed reading takes no newer number back, a complete one without the record neither", async () => {
    saveForeign("ann", await kept(NOW - 50))
    const strange = await requests(NOW - 9, { default: "friends" })
    answer = came(["garden", strange])
    await settled()
    expect(row(FOREIGN)).toContain(ELSEWHERE_TEXT)
    for (const next of [FAILED, came(), FAILED]) {
      answer = next
      await poll()
      expect([row(FOREIGN).includes(ELSEWHERE_TEXT), shut(FOREIGN)]).toEqual([true, true])
    }
    forget() // the Manage page left and opened again, in the same tab
    await settled()
    expect(shut(FOREIGN)).toBe(true)
  })

  it("lowers the number only where every record it stood on came again and was judged anew", () => {
    const was: Side = { state: "read", above: 10, full: false, from: ["a", "b"] }
    const got: Side = { state: "read", above: 4, full: false, from: ["c"] }
    expect(sideAfter(was, got, new Set(["a", "b", "c"]))).toEqual(got)
    expect(sideAfter(was, got, new Set(["a", "c"]))).toMatchObject({ above: 10, from: ["a", "b"] })
    expect(sideAfter(was, { ...got, above: 12 }, new Set(["c"])).above).toBe(12)
    expect([sideAfter(was, UNREAD, new Set()), sideAfter(was, READING, new Set())]).toEqual([{ ...was, state: "unread" }, was])
    const full: Side = { ...NONE_FOUND, full: true }
    expect([sideAfter(full, UNREAD, new Set()).full, sideAfter(full, NONE_FOUND, new Set()).full, sideAfter(full, got, new Set()).full]).toEqual([true, true, false])
  })

  it("a copy whose key was removed does not count, and is neither deleted nor dropped unsaid", async () => {
    const copy = await kept(NOW - 9, { default: "approved", homes: [{ home: "garden", level: "approved", people: ["erin"] }] })
    const own2 = await newKey(), first = keys.keys[0]
    saveForeign("ann", copy)
    saveApprovals("ann", await keptApprovals(NOW - 9))
    keys = { ...keys, keys: [first, own2] }
    await settled()
    expect([shut(APPROVALS), shut(FOREIGN)]).toEqual([false, false])
    keys = { ...keys, keys: [own2], removed: [{ credential_id: first.credential_id, at: NOW }] }
    await poll()
    for (const label of [APPROVALS, FOREIGN]) {
      expect([row(label).includes(REMOVED_TEXT), shut(label)]).toEqual([true, true])
    }
    expect(loadForeign("ann")).toEqual(copy)
    page().foreign.startOver()
    page().foreign.pick("approved")
    page().settings.sign()
    expect(drawn()).toContain(UNKNOWN_EARLIER)
    page().settings.gesture()
    await vi.waitFor(() => { expect(loadForeign("ann")?.iat).toBeGreaterThan(NOW - 9) })
    await poll()
    expect([pressed(FOREIGN), shut(FOREIGN)]).toEqual([["People I approve"], false])
  })

  it("an approvals setting is signed by a key that counts for approvals, not by this browser's own (#1768)", async () => {
    const own2 = await newKey()
    keys = { ...keys, keys: [keys.keys[0], own2] }
    localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: own2.credential_id, pub: own2.public_key, alg: "ES256", label: "k" }))
    await settled()
    page().approvals.setView(keys)
    page().approvals.pick("host")
    page().foreign.pick("nobody")
    expect([await page().approvals.go("picked"), await page().foreign.sign("picked")]).toEqual([true, true])
    for (const s of [loadApprovals("ann"), loadForeign("ann")]) {
      const env = loads(new TextEncoder().encode(s?.envelope)) as { object: string }
      expect(loads(unb64u(env.object))).toMatchObject({ signer_key: cred })
    }
  })

  /** The first key was removed, and the older records are by a second one that still stands. */
  const older = async (): Promise<[string, Bytes][]> => {
    const second = await newKey(), by2 = { signerKey: second.credential_id }
    const rows: [string, Bytes][] = [["garden", await approvals(NOW - 100, { ...by2, default: "none" })], ["garden", await requests(NOW - 100, by2)]]
    keys = { ...keys, keys: [second], removed: [{ credential_id: cred, at: NOW }] }
    return rows
  }
  const elsewhere = (): void => {
    for (const label of [APPROVALS, FOREIGN]) {
      expect([row(label).includes(ELSEWHERE_TEXT), pressed(label), shut(label)]).toEqual([true, [], true])
    }
  }
  /** What the hosts do instead is shown, and nothing may be picked before "Sign" or "Start over" (#1768). */
  const removed = (): void => {
    expect([pressed(APPROVALS), pressed(FOREIGN), row(FOREIGN).includes("Anyone, without asking you")]).toEqual([["All"], [], true])
    for (const label of [APPROVALS, FOREIGN]) {
      expect([row(label).includes(REMOVED_TEXT), row(label).includes(ELSEWHERE_TEXT), shut(label)]).toEqual([true, false, true])
    }
  }
  /** "Start over" and one signature for each setting. */
  const signAnew = async (): Promise<void> => {
    await poll()
    page().approvals.startOver()
    page().foreign.startOver()
    page().approvals.pick("host")
    page().foreign.pick("nobody")
    expect([page().approvals.draft, page().foreign.draft.people]).toEqual([{ def: "host", homes: {} }, {}])
    expect([await page().approvals.go("picked"), await page().foreign.sign("picked")]).toEqual([true, true])
  }
  const settledAgain = async (rows: [string, Bytes][]): Promise<void> => {
    const back = [loadApprovals("ann")?.envelope, loadForeign("ann")?.envelope].map((e): [string, Bytes] => ["garden", new TextEncoder().encode(e)])
    for (const next of [came(...rows), came(...rows, ...back)]) {
      answer = next
      await poll()
      expect([pressed(APPROVALS), pressed(FOREIGN), shut(APPROVALS), shut(FOREIGN)]).toEqual([["Host only"], ["Nobody"], false, false])
    }
  }

  it("no older record comes back for a copy whose key was removed, after a reload neither, until one is signed anew", async () => {
    saveApprovals("ann", await keptApprovals(NOW - 9))
    saveForeign("ann", await kept(NOW - 9))
    const rows = await older()
    answer = came(...rows)
    for (const open of [() => {}, reopen]) {
      open()
      await settled()
      removed()
      expect([loadApprovals("ann")?.iat, loadForeign("ann")?.iat]).toEqual([NOW - 9, NOW - 9])
    }
    await signAnew()
    await settledAgain(rows)
  })

  it("\"Sign\" beside a setting whose passkey was removed signs again what it said, the approved people too (#1768)", async () => {
    saveApprovals("ann", await keptApprovals(NOW - 9, { homes: [{ home: "garden", level: "most" }] }))
    saveForeign("ann", await kept(NOW - 9, { default: "approved", homes: [{ home: "garden", level: "approved", people: ["erin"] }] }))
    await older()
    await settled()
    await poll()
    for (const label of [APPROVALS, FOREIGN]) {
      expect([row(label).includes(`aria-label="Sign: ${label}"`), row(label).includes("Start over")]).toEqual([true, false])
    }
    page().approvals.signRemoved()
    page().foreign.signRemoved()
    expect([page().approvals.draft, page().foreign.draft.people]).toEqual([{ def: "host", homes: { garden: "most" } }, { garden: ["erin"] }])
    expect(renderToStaticMarkup(<ForeignCell f={page().foreign} home="garden" />)).toMatch(/→<\/span>People I approve</)
    page().settings.sign()
    expect(drawn()).not.toContain(UNKNOWN_EARLIER)
    page().settings.gesture()
    await vi.waitFor(() => { expect(loadApprovals("ann")?.iat).toBeGreaterThan(NOW - 9) })
    await vi.waitFor(() => { expect(page().settings.flow?.at).toBe(1) })
    page().settings.gesture()
    await vi.waitFor(() => { expect(loadForeign("ann")?.iat).toBeGreaterThan(NOW - 9) })
    expect(loadForeign("ann")).toMatchObject({ default: "approved", homes: [{ home: "garden", level: "approved", people: ["erin"] }] })
    await poll()
    expect([pressed(APPROVALS), pressed(FOREIGN)]).toEqual([["Host only"], ["People I approve"]])
  })

  it("claims no level while an older \"Nobody\" by another key still holds, and offers no \"Sign\" for a copy that is not the newest (#1768)", async () => {
    saveApprovals("ann", await keptApprovals(NOW - 20))
    const rows = await older(), by2 = { signerKey: keys.keys[0].credential_id }
    answer = came(...rows, ["garden", await requests(NOW - 90, { ...by2, default: "nobody", homes: [] })], ["garden", await requests(NOW - 9)], ["garden", await approvals(NOW - 9)])
    await settled()
    expect([row(FOREIGN).includes(ELSEWHERE_TEXT), row(FOREIGN).includes("Anyone, without asking you")]).toEqual([true, false])
    expect([row(APPROVALS).includes(REMOVED_TEXT), row(APPROVALS).includes("Start over"), row(APPROVALS).includes('"Sign: ')]).toEqual([true, true, false])
  })

  it("a follow and a pattern by a removed key are reported with their homes, until a newer one counts (#1768)", async () => {
    const follow = (iat: number, signerKey = cred) => followEnvelope({
      ...by(iat), signerKey, home: "recipes", persons: ["erin"], anyOwner: false, sandboxed: true, repo: "", hosts: [], until: iat + TERM_MAX })
    const none = await patternEnvelope({ ...by(NOW - 8), home: "garden", pattern: "ad-hoc", until: NOW + DAY })
    const gone = await follow(NOW - 9)
    await older()
    answer = came(["recipes", gone], ["garden", none])
    const { lost } = await readOwn(api, "ann")
    expect([[...lost?.follow ?? []], [...lost?.pattern ?? []]]).toEqual([[["recipes", NOW - 9]], [["garden", NOW - 8]]])
    answer = came(["recipes", gone], ["recipes", await follow(NOW - 5, keys.keys[0].credential_id)])
    expect((await readOwn(api, "ann")).lost?.follow.size).toBe(0)
  })

  it("a mandate by a removed key is reported with its home, until a newer one counts (#1768, #1383)", async () => {
    const mandate = (iat: number, signerKey = cred) => mandateEnvelope({ ...by(iat), signerKey, home: "garden", coordinator: "web", note: "", until: NOW + DAY })
    const gone = await mandate(NOW - 9)
    await older()
    answer = came(["garden", gone])
    expect([...(await readOwn(api, "ann")).lost?.mandate ?? []]).toEqual([["garden", NOW - 9]])
    answer = came(["garden", gone], ["garden", await mandate(NOW - 5, keys.keys[0].credential_id)])
    expect((await readOwn(api, "ann")).lost?.mandate.size).toBe(0)
  })

  describe("the last passkey was removed (#1768)", () => {
    const rows = async (): Promise<[string, Bytes][]> => [
      ["garden", await approvals(NOW - 9)], ["garden", await requests(NOW - 9)],
      ["recipes", await followEnvelope({ ...by(NOW - 9), home: "recipes", persons: ["erin"], anyOwner: false, sandboxed: true, repo: "", hosts: [], until: NOW + DAY })],
      ["garden", await patternEnvelope({ ...by(NOW - 8), home: "garden", pattern: "ad-hoc", until: NOW + DAY })],
      ["garden", await mandateEnvelope({ ...by(NOW - 7), home: "garden", coordinator: "web", note: "", until: NOW + DAY })],
    ]
    const lostNow = async () => {
      const { lost } = await readOwn(api, "ann")
      return [lost?.follow, lost?.pattern, lost?.mandate].map((m) => [...m ?? []])
    }

    it.each([["with", true], ["without", false]])("every setting it signed is known as ended, %s a copy here", async (_how, copy) => {
      if (copy) { saveApprovals("ann", await keptApprovals(NOW - 9)); saveForeign("ann", await kept(NOW - 9)) }
      answer = came(...await rows())
      keys = { ...keys, keys: [], removed: [{ credential_id: cred, at: NOW }] }
      expect(await lostNow()).toEqual([[["recipes", NOW - 9]], [["garden", NOW - 8]], [["garden", NOW - 7]]])
      await settled()
      removed()
      expect(page().lost?.pattern.get("garden")).toBe(NOW - 8)
    })

    it("a record of a key never listed, or of another person, ends nothing", async () => {
      const bare = await rows()
      answer = came(...bare)
      keys = { ...keys, keys: [], removed: [{ credential_id: "AA", at: NOW }] }
      expect(await lostNow()).toEqual([[], [], []])
      keys = { ...keys, removed: [{ credential_id: cred, at: NOW }] }
      expect([...(await readOwn(api, "bob")).lost?.pattern ?? []]).toEqual([])
    })

    it.each([["rp_id", true], ["rp_id", false], ["origin", true], ["origin", false]])(
      "a key list without its %s is one that was not read: nothing is said to be removed", async (field, listed) => {
        saveApprovals("ann", await keptApprovals(NOW - 9))
        answer = came(...await rows())
        keys = { ...keys, [field]: "", ...(listed ? {} : { keys: [], removed: [{ credential_id: cred, at: NOW }] }) }
        const got = await readOwn(api, "ann")
        expect([got.approvals.state, got.approvals.lost, got.lost]).toEqual(["unread", undefined, undefined])
        await settled()
        for (const label of [APPROVALS, FOREIGN]) expect(row(label)).not.toContain(REMOVED_TEXT)
      })

    it("a list of a person who never had a key is read without them", async () => {
      keys = { rp_id: "", origin: "", keys: [], removed: [] }
      expect((await readOwn(api, "ann")).approvals.state).toBe("read")
    })
  })

  it("in a browser without the copy the newer record by a removed key says so", async () => {
    const newer: [string, Bytes][] = [["garden", await approvals(NOW - 9)], ["garden", await requests(NOW - 9)]]
    const rows = [...await older(), ...newer]
    answer = came(...rows)
    await settled()
    removed()
    expect([loadApprovals("ann"), loadForeign("ann")]).toEqual([null, null])
    await signAnew()
    await settledAgain(rows)
  })

  it("a valid record above the one by a removed key counts as usual", async () => {
    saveForeign("ann", await kept(NOW - 200))
    const gone = await requests(NOW - 150)
    answer = came(...await older(), ["garden", gone])
    await settled()
    expect([pressed(APPROVALS), pressed(FOREIGN), loadForeign("ann")?.iat]).toEqual([["Off"], ["People I approve"], NOW - 100])
  })

  it("a refused record beside a valid one locks nothing where it cannot be the person's own", async () => {
    const strangers = await newKey() // never on the list
    const rows: [string, Bytes][] = [
      ["garden", await requests(2 ** 40)], ["garden", await requests(NOW + 301)], // numbered after the removal of their key
      ["garden", await requests(NOW - 9, { signerKey: strangers.credential_id })],
    ]
    answer = came(...await older(), ...rows)
    await settled()
    expect([pressed(FOREIGN), shut(FOREIGN)]).toEqual([["People I approve"], false])
  })

  /** What may become of the records while the key list can be read. */
  const UNREADABLE: [string, () => void][] = [
    ["the server says unreadable, as over an older login service", () => { answer = { state: "unreadable", records: [] } }],
    ["the console has no such route", () => { answer = null }],
    ["the call failed", () => { answer = FAILED }],
    ["a record cannot be judged", () => { answer = { state: "complete", records: [{ home: "garden", envelope: "%" }] } }],
  ]
  it.each(UNREADABLE)("a copy whose key was removed does not count after a reload either where %s", async (_what, fails) => {
    saveApprovals("ann", await keptApprovals(NOW - 9, { default: "none", envelope: text(await approvals(NOW - 9, { default: "none" })) }))
    saveForeign("ann", await kept(NOW - 9, { default: "members", envelope: text(await requests(NOW - 9, { default: "members", homes: [] })) }))
    const rows = await older()
    for (const open of [() => {}, reopen]) {
      open()
      fails()
      await settled()
      elsewhere()
      for (const label of [APPROVALS, FOREIGN]) {
        for (const said of [UNREAD_TEXT, `Try again: ${label}`, `Start over: ${label}`]) expect(row(label)).toContain(said)
      }
    }
    // one home changed: nothing of the lost copy goes along
    await poll()
    page().approvals.pickHome("garden", "host")
    page().foreign.pickHome("garden", "nobody")
    expect([await page().approvals.go("picked"), await page().foreign.sign("picked"), trustSend.mock.calls.length]).toEqual([false, false, 0])
    page().approvals.startOver()
    page().foreign.startOver()
    page().approvals.pickHome("garden", "host")
    page().foreign.pickHome("garden", "nobody")
    expect([page().approvals.draft.def, page().foreign.draft.def]).toEqual(["all", "approved"])
    expect([await page().approvals.go("picked"), await page().foreign.sign("picked")]).toEqual([true, true])
    expect([loadApprovals("ann")?.default, loadForeign("ann")?.default]).toEqual(["all", "approved"])
    await poll()
    expect([shut(APPROVALS), shut(FOREIGN)]).toEqual([false, false])
    answer = came(...rows)
    await poll()
    expect([pressed(APPROVALS), pressed(FOREIGN)]).toEqual([["All"], ["People I approve"]])
  })

  it("a lost copy stays lost over a later poll that reads neither records nor key list, and while the server reads anew", async () => {
    saveForeign("ann", await kept(NOW - 9))
    await older()
    await settled()
    expect(shut(FOREIGN)).toBe(true)
    answer = FAILED
    const list = api.keysList
    api.keysList = async () => { throw FAILED }
    await poll()
    expect([row(FOREIGN).includes(ELSEWHERE_TEXT), shut(FOREIGN)]).toEqual([true, true])
    answer = { state: "reading", records: [] }
    await poll()
    expect([pressed(FOREIGN), shut(FOREIGN)]).toEqual([[], true])
    api.keysList = list
    answer = FAILED
    saveForeign("ann", await kept(NOW - 5, { envelope: text(await requests(NOW - 5, { default: "nobody", homes: [], signerKey: keys.keys[0].credential_id })) }))
    await poll()
    expect([pressed(FOREIGN), shut(FOREIGN)]).toEqual([["Nobody"], false])
  })

  it("a key removed while the server still reads ends the copy that was shown", async () => {
    saveForeign("ann", await kept(NOW - 9))
    await settled()
    expect(shut(FOREIGN)).toBe(false)
    await older()
    answer = { state: "reading", records: [] }
    await poll()
    expect([row(FOREIGN).includes(REMOVED_TEXT), shut(FOREIGN)]).toEqual([true, true])
  })

  it("a copy signed by a new key while the key list was asked is not judged by that list", async () => {
    const [second, first] = [await newKey(), keys]
    saveForeign("ann", await kept(NOW - 9))
    answer = FAILED
    api.keysList = async () => {
      saveForeign("ann", await kept(NOW - 5, { envelope: text(await requests(NOW - 5, { default: "nobody", homes: [], signerKey: second.credential_id })) }))
      return first
    }
    await settled()
    expect([loadForeign("ann")?.iat, pressed(FOREIGN), shut(FOREIGN)]).toEqual([NOW - 5, ["Nobody"], false])
  })

  it("with this browser's clock slow, a record by a removed key locks as well, and one signature leads out for good", async () => {
    const ahead = NOW + 2_000 // the login service's time at the removal
    const newer: [string, Bytes][] = [["garden", await approvals(ahead - 9)], ["garden", await requests(ahead - 9)]]
    const rows = [...await older(), ...newer]
    keys = { ...keys, removed: keys.removed.map((r) => ({ ...r, at: ahead })) }
    answer = came(...rows)
    await settled()
    removed()
    await signAnew()
    expect([loadApprovals("ann")?.iat, loadForeign("ann")?.iat]).toEqual([ahead - 8, ahead - 8])
    await settledAgain(rows)
  })

  it.each([[300, true], [301, false]])("a record by a removed key numbered %i s after the removal locks: %s", async (after, locks) => {
    const rows = await older(), at = NOW - 50 // the removal
    keys = { ...keys, removed: keys.removed.map((r) => ({ ...r, at })) }
    answer = came(...rows, ["garden", await approvals(at + after)], ["garden", await requests(at + after)])
    await settled()
    if (locks) removed()
    else expect([pressed(APPROVALS), pressed(FOREIGN), shut(APPROVALS), shut(FOREIGN)]).toEqual([["Off"], ["People I approve"], false, false])
  })

  it.each([[-60, true], [60, false]])("a removal's time a day and %i s ahead of this browser's clock is read: %s", async (more, reads) => {
    const rows = await older(), at = NOW + DAY + more
    keys = { ...keys, removed: keys.removed.map((r) => ({ ...r, at })) }
    answer = came(...rows, ["garden", await approvals(at)], ["garden", await requests(at)])
    await settled()
    if (reads) { removed(); return }
    for (const label of [APPROVALS, FOREIGN]) expect([pressed(label), shut(label)]).toEqual([[], true])
    expect(html()).toContain(UNREAD_TEXT)
    expect([loadApprovals("ann"), loadForeign("ann")]).toEqual([null, null])
    // nor does it give a number: what is signed after "Start over" is numbered by this browser's clock
    await signAnew()
    for (const iat of [loadApprovals("ann")?.iat, loadForeign("ann")?.iat]) expect(Math.abs((iat ?? 0) - NOW)).toBeLessThan(60)
    await poll()
    expect([pressed(APPROVALS), pressed(FOREIGN)]).toEqual([["Host only"], ["Nobody"]])
  })

  it.each([["another copy", true], ["no copy", false]])("a second browser with a slow clock and %s says \"Changed elsewhere\" of the new record until its clock is there, then takes it", async (_what, copy) => {
    vi.useFakeTimers({ toFake: ["Date"], now: NOW * 1000 })
    try {
      const at = NOW + 1_000
      if (copy) {
        saveApprovals("ann", await keptApprovals(NOW - 9))
        saveForeign("ann", await kept(NOW - 9))
      }
      const before = [loadApprovals("ann"), loadForeign("ann")]
      answer = came(["garden", await approvals(at)], ["garden", await requests(at)])
      await settled()
      for (const clock of [NOW, at - 61]) {
        vi.setSystemTime(clock * 1000)
        await poll()
        elsewhere()
        expect([loadApprovals("ann"), loadForeign("ann")]).toEqual(before)
      }
      vi.setSystemTime((at - 60) * 1000)
      await poll()
      expect([pressed(APPROVALS), pressed(FOREIGN), shut(APPROVALS), shut(FOREIGN)]).toEqual([["All but routine"], ["People I approve"], false, false])
      expect([loadApprovals("ann")?.iat, loadForeign("ann")?.iat]).toEqual([at, at])
    } finally { vi.useRealTimers() }
  })

  it("a number beyond the removal's bound drives no number", async () => {
    const ahead = NOW + 2_000
    const rows = [...await older(), ["garden", await requests(ahead + 301)], ["garden", await requests(2 ** 40)]] as [string, Bytes][]
    keys = { ...keys, removed: keys.removed.map((r) => ({ ...r, at: ahead })) }
    answer = came(...rows)
    await settled()
    expect([pressed(FOREIGN), shut(FOREIGN)]).toEqual([["People I approve"], false])
    await poll()
    page().foreign.pick("nobody")
    expect(await page().foreign.sign("picked")).toBe(true)
    expect(loadForeign("ann")?.iat).toBeLessThan(NOW + 300)
  })

  it("a key list that cannot be read takes no copy away", async () => {
    saveForeign("ann", await kept(NOW - 9))
    api.keysList = async () => { throw FAILED }
    await settled()
    expect([pressed(FOREIGN), shut(FOREIGN)]).toEqual([["Nobody"], false])
    expect(html()).toContain(UNREAD_TEXT)
  })

  it("keeps a record just signed where the browser stores nothing", async () => {
    vi.stubGlobal("localStorage", { getItem: () => null, setItem: () => { throw new Error("private mode") } })
    who = { username: "zoe", anchor: "zoe" } as unknown as Operator
    await settled()
    await poll()
    page().foreign.pick("nobody")
    expect(await page().foreign.sign("picked")).toBe(true)
    await poll()
    expect(pressed(FOREIGN)).toEqual(["Nobody"])
  })
})

describe("RT-6.52 step 1f records that the hosts refuse", () => {
  it("a wrong signature shows \"Changed elsewhere\" with Start over, never \"not set\"", async () => {
    answer = came(["garden", forged(await requests(NOW - 9))], ["garden", forged(await approvals(NOW - 9))])
    await settled()
    for (const label of [APPROVALS, FOREIGN]) {
      expect(row(label)).toContain(ELSEWHERE_TEXT)
      expect(row(label)).toContain(`Start over: ${label}`)
      expect([row(label).includes(NOT_SET), shut(label)]).toEqual([false, true])
    }
    expect([loadApprovals("ann"), loadForeign("ann")]).toEqual([null, null])
  })

  it("Start over leads out of it for good, however high its number", async () => {
    const bad: [string, Bytes] = ["garden", forged(await requests(2 ** 40))]
    answer = came(bad)
    await settled()
    await poll()
    expect(row(FOREIGN)).toContain(ELSEWHERE_TEXT)
    page().foreign.startOver()
    page().foreign.pick("approved")
    page().settings.sign()
    expect(drawn()).toContain(UNKNOWN_EARLIER)
    page().settings.gesture()
    await vi.waitFor(() => { expect(loadForeign("ann")).not.toBeNull() })
    const signed = loadForeign("ann") as SavedForeign
    expect(signed.iat).toBeLessThan(NOW + 100)
    const back: [string, Bytes] = ["garden", new TextEncoder().encode(signed.envelope)]
    for (const next of [came(bad), came(bad, back)]) {
      answer = next
      await poll()
      expect([page().foreign.standing, pressed(FOREIGN), shut(FOREIGN)]).toEqual(["known", ["People I approve"], false])
    }
  })

  it("changes nothing beside a valid one, and is a floor for the next number within 300 s only", async () => {
    answer = came(["garden", await requests(NOW - 9)], ["garden", forged(await requests(NOW + 200))])
    await settled()
    expect([page().foreign.standing, pressed(FOREIGN)]).toEqual(["known", ["People I approve"]])
    reopen()
    vi.stubGlobal("localStorage", pageGlobals().localStorage)
    answer = came(["garden", forged(await requests(NOW + 200))])
    await settled()
    await poll()
    page().foreign.startOver()
    page().foreign.pick("nobody")
    expect(await page().foreign.sign("picked")).toBe(true)
    expect(loadForeign("ann")?.iat).toBe(NOW + 201)
  })
})

describe("RT-6.52 step 1f a number an agent states", () => {
  const FAR = 2 ** 40
  it("of the far future locks nothing once everything was read, and does while it was not", async () => {
    saveForeign("ann", await kept(NOW - 9))
    saveApprovals("ann", await keptApprovals(NOW - 9))
    mine = [agent(FAR)]
    await settled()
    expect([shut(APPROVALS), shut(FOREIGN)]).toEqual([false, false])
    await poll()
    page().foreign.pick("members")
    expect(await page().foreign.sign("picked")).toBe(true)
    await poll()
    expect(shut(FOREIGN)).toBe(false)
    reopen()
    answer = FAILED
    await settled()
    expect([shut(APPROVALS), shut(FOREIGN)]).toEqual([true, true])
  })

  it("above the newest record read back and not of the future locks the setting", async () => {
    answer = came(["garden", await approvals(NOW - 9)], ["garden", await requests(NOW - 9)])
    mine = [agent(NOW + 200)]
    await settled()
    for (const label of [APPROVALS, FOREIGN]) expect([row(label).includes(ELSEWHERE_TEXT), shut(label)]).toEqual([true, true])
  })
})

describe("RT-6.63 step 7 the Asks page reads the person's record first", () => {
  it("offers Yes, and here only once the reading ended, and never over a newer record", async () => {
    const record = await requests(NOW - 9)
    const foreign = { from: "person", who: "erin", home: "recipes", post: "p", iat: NOW - 9, known: NOW - 9, record: b64u(record) } as const
    const asks = [{ id: "a", foreign } as unknown as Ask]
    const homes = { ...data, names: { "s-erin": "erin" } } as HomesAnswer
    const offer = async () => {
      const read = render(() => useForeignData(api, asks, me))
      return read === null ? null : prepare(foreign, me, read, NOW)
    }
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      for (const [ends, want] of [
        [came(["garden", record]), "a plan"], [came(["garden", await requests(NOW - 5)]), WHY.newer],
        [came(["garden", await requests(NOW - 5, { default: "friends" })]), WHY.newer], [FAILED, "a plan"],
      ] as const) {
        reopen()
        vi.stubGlobal("localStorage", pageGlobals().localStorage)
        api.homes = async () => homes
        answer = { state: "reading", records: [] }
        await vi.waitFor(async () => { expect(await offer()).toBe(WHY.reading) }, { interval: 5 })
        answer = ends
        await vi.advanceTimersByTimeAsync(2_000)
        const got = await vi.waitFor(async () => {
          const plan = await offer()
          expect(plan).not.toBe(WHY.reading)
          return plan
        }, { interval: 5 })
        expect(typeof got === "string" ? got : "a plan").toBe(want)
        // a newer one read back since the plan was made: the click signs nothing
        if (want === "a plan") expect(signRecord(got as Plan, me, NOW * 1000, { ...NONE_FOUND, above: NOW - 5 })).toEqual({ text: WHY.newer })
      }
    } finally { vi.useRealTimers() }
  })

  it("offers nothing over a card older than a copy whose key was removed, where the records could not be read", async () => {
    saveForeign("ann", await kept(NOW - 5))
    const second = await newKey(), record = await requests(NOW - 9, { signerKey: second.credential_id })
    keys = { ...keys, keys: [second], removed: [{ credential_id: cred, at: NOW }] }
    answer = FAILED
    const foreign: ForeignInfo = { from: "person", who: "erin", home: "recipes", post: "p", iat: NOW - 9, known: NOW - 9, record: b64u(record) }
    const { requests: own } = await readOwn(api, "ann")
    expect(own).toMatchObject({ state: "unread", lost: loadForeign("ann")?.envelope })
    expect(await prepare(foreign, me, { homes: { ...data, names: { "s-erin": "erin" } } as HomesAnswer, keys, own }, NOW)).toBe(WHY.newer)
  })
})

type El = { type: unknown; props: Record<string, unknown> }
/** Every element of a tree, with what the list of the person's own homes draws. */
function elements(node: unknown, out: El[] = []): El[] {
  if (Array.isArray(node)) node.forEach((n) => elements(n, out))
  else if (typeof node === "object" && node !== null && "props" in node) {
    const el = node as El
    out.push(el)
    const { row, data: of } = el.props as { row?: (home: unknown, d: unknown) => unknown; data?: HomesAnswer }
    if (typeof row === "function" && of) elements(of.owned.map((h) => row(h, of)), out)
    elements(Object.values(el.props).filter((v) => typeof v === "object"), out)
  }
  return out
}

/** Every element of a tree, with the function components called on the way, as `all` in PatternSwitch.test.tsx
 * does: since the #1892 split a switch's lines stand in components of their own. */
function elementsDeep(node: unknown, out: El[] = []): El[] {
  if (Array.isArray(node)) node.forEach((n) => elementsDeep(n, out))
  else if (typeof node === "object" && node !== null && "props" in node) {
    const el = node as El
    out.push(el)
    if (typeof el.type === "function") elementsDeep((el.type as (p: unknown) => unknown)(el.props), out)
    else elementsDeep(el.props.children, out)
  }
  return out
}

/** Every element of a tree, calling only the named hook-free wrappers on the way (ErrorNote, OfferedInbox):
 * the page's other components keep their element, not their drawing, so no hook slots move under the walk. */
function elementsNamed(node: unknown, names: string[], out: El[] = []): El[] {
  if (Array.isArray(node)) { node.forEach((n) => elementsNamed(n, names, out)); return out }
  if (typeof node !== "object" || node === null || !("props" in node)) return out
  const el = node as El
  out.push(el)
  const type = el.type as { name?: string } | string
  if (typeof type === "function" && names.includes(type.name ?? "")) elementsNamed((type as (p: unknown) => unknown)(el.props), names, out)
  else elementsNamed((el.props as { children?: unknown }).children, names, out)
  return out
}

describe("the own `pattern` record, from the console's answer to the switch (RT-6.70 step 8)", () => {
  const record = (over: Partial<Parameters<typeof patternEnvelope>[0]> = {}) => patternEnvelope({
    ...by(NOW - 900), home: "garden", pattern: "ad-hoc", until: NOW + 30 * DAY, reviewers: true, ...over })

  /** The Manage page once it read its own records: the home's row and what its switch is given. */
  const garden = async (): Promise<{ noCoordinator: unknown; pressed: string[] }> => {
    api = { ...api, homes: async () => data }
    vi.stubGlobal("document", { addEventListener: () => {}, removeEventListener: () => {} })
    const inner = () => render(() => {
      const shell = Homes({ api, me }) as unknown as El & { type: (p: unknown) => unknown }
      return elements(shell.type(shell.props))
    })
    const row = () => inner().find((e) => e.type === HomeRow && (e.props.home as { name: string }).name === "garden")
    await vi.waitFor(() => { expect(((row()?.props.children as El | undefined)?.props.by as PatternBy | undefined)?.own).toBeDefined() })
    const found = row() as El
    const given = (found.props.children as El).props.by as PatternBy
    forget()
    const tree = elementsDeep(render(() => PatternSwitch({ home: "garden", by: given, tasks: null })))
    const pressedIn = (label: string): string => {
      const yes = tree.find((e) => e.props.group === `${label} of garden`)?.props.yes
      return yes === true ? "Yes" : yes === false ? "No" : ""
    }
    return { noCoordinator: found.props.noCoordinator, pressed: [pressedIn("Coordinator"), pressedIn("Reviewers")] }
  }

  it("shows the record's values in the row and the switch", async () => {
    answer = came(["garden", await record()])
    expect(await garden()).toEqual({ noCoordinator: true, pressed: ["No", "Yes"] })
  })

  it("takes no record dated in the future, of another signer or with a broken signature", async () => {
    const mine = text(await record()), other = JSON.parse(text(await record({ pattern: "coordinator" }))) as { object: string }
    const broken = new TextEncoder().encode(mine.replace((JSON.parse(mine) as { object: string }).object, other.object))
    for (const [raw, shown] of [
      [await record({ now: NOW + 7200 }), ["", ""]],
      [await record({ signer: "bob" }), ["Yes", "No"]],
      [broken, ["Yes", "No"]],
    ] as const) {
      reopen()
      answer = came(["garden", raw])
      expect(await garden()).toEqual({ noCoordinator: false, pressed: shown })
    }
  })

  it("takes for the second read after the gesture only this call's complete answer, never an earlier one's", async () => {
    const raw = await record() // signed at NOW - 900, Reviewers Yes
    answer = came(["garden", raw])
    const own = (await readOwn(api, "ann")).patterns
    const given: PatternBy = { api, anchor: "ann", view: keys, own }
    for (const [second, sends] of [[{ state: "reading", records: [] } as TrustOwn, false], [FAILED, false], [came(["garden", raw]), true]] as const) {
      trustSend.mockClear()
      answer = second
      const signing = signPattern(given, "garden", "coordinator", NOW, true, { pattern: undefined, reviewers: true, iat: NOW - 900 })
      if (sends) await signing
      else await expect(signing).rejects.toThrow("Not sent: could not read the current setting.")
      expect(trustSend).toHaveBeenCalledTimes(sends ? 1 : 0)
    }
  })

  it("tells the switch's second read that the session ended, not that it could not read", async () => {
    const { SignedOutError } = await import("../api/http")
    const raw = await record()
    answer = came(["garden", raw])
    const given: PatternBy = { api, anchor: "ann", view: keys, own: (await readOwn(api, "ann")).patterns }
    answer = new SignedOutError()
    await expect(signPattern(given, "garden", "coordinator", NOW, true, { reviewers: true, iat: NOW - 900 }))
      .rejects.toBeInstanceOf(SignedOutError)
    expect(trustSend).not.toHaveBeenCalled()
  })

  it("lets no older, slower answer replace a newer one", async () => {
    const newer = came(["garden", await record()])
    let slow: (got: TrustOwn) => void = () => {}
    const answers = [new Promise<TrustOwn>((go) => { slow = go }), Promise.resolve(newer)]
    api = { ...api, trustOwn: () => answers.shift() as Promise<TrustOwn> }
    const first = readOwn(api, "ann")
    expect((await readOwn(api, "ann")).patterns?.found.size).toBe(1)
    slow(came())
    expect((await first).patterns?.found.size).toBe(1)
  })
})

describe("the Sign of the signed settings where a home may not be written (#1812)", () => {
  const signIn = (markup: string): string => /<button type="button" class="homes-primary"[^>]*>Sign</.exec(markup)?.[0] ?? ""
  const pairOf = (home: string): string => renderToStaticMarkup(<>{page().pair(home)}</>)

  it("checks every home picked anew, in the row and, once that is closed, in the box", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]   // an agent of hers in garden, none in recipes
    trust = { left: 300, covered: ["garden"] }
    await settled()
    page().approvals.setView(keys)
    page().approvals.pickHome("recipes", "host")
    opened = "recipes"
    expect(signIn(pairOf("recipes"))).toContain('disabled=""')
    expect(signIn(pairOf("recipes"))).toContain("No agent of yours runs in recipes")
    opened = null // the row is closed: the button stands in the box, and is as off there
    expect(page().settings).toMatchObject({ pending: true, noRight: true })
    expect(signIn(html())).toContain('disabled=""')
    expect(signIn(html())).toContain("No agent of yours runs in recipes")
    // a pick in the home with her agent beside it does not open it: recipes would be passed over
    page().approvals.pickHome("garden", "host")
    opened = "garden"
    expect(signIn(pairOf("garden"))).toContain('disabled=""')
    page().approvals.pickHome("recipes", "")
    expect(signIn(pairOf("garden"))).not.toContain("disabled")
    expect(page().settings.noRight).toBeUndefined()
  })

  it("a foreign-requests pick of such a home counts as well", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden"] }
    await settled()
    page().approvals.setView(keys)
    page().foreign.pickHome("recipes", "nobody")
    expect(page().settings.why).toContain("recipes")
    trust = { left: 0, covered: [] } // the window is over: recipes still has no agent of hers
    expect(page().settings.noRight).toBe(true)
  })

  it("with no agent at all the box's Sign is off, once the list is really read", async () => {
    trust = { left: 300, covered: [] }
    await settled()
    page().approvals.setView(keys)
    page().approvals.pick("host")
    expect(page().settings).toMatchObject({ noRight: true, boxOff: expect.stringContaining("in any home") as string })
    expect(signIn(html())).toContain('disabled=""')
    expect(signIn(html())).toContain("No agent of yours runs in any home")
    mine = null // the login service has no such route: the page cannot know
    expect(page().settings.noRight).toBeUndefined()
    expect(signIn(html())).not.toContain("disabled")
    mine = []
    trust = undefined // a server that says no trust state: nothing is gated
    expect(page().settings.noRight).toBeUndefined()
    expect(page().settings.boxOff).toBeUndefined()
  })

  it("an agent home that may be written keeps the default's Sign on", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }, { name: "b", home: "recipes", last_login: 0 }]
    trust = { left: 300, covered: ["garden"] } // recipes waits for the renewal: the default still reaches garden
    await settled()
    page().approvals.setView(keys)
    page().approvals.pick("host")
    expect(page().settings.noRight).toBeUndefined()
    trust = { left: 300, covered: [] }
    expect(page().settings.noRight).toBe(true)
    expect(page().settings.boxOff).toContain("in any home")
  })
})

describe("the Manage page as a whole: what it hands to its homes (#1812)", () => {
  type El = ReactElement<Record<string, unknown> & { children?: ReactNode }>
  /** Every host element of the page, each component run with hooks of its own. */
  function grown(node: ReactNode, path = "", out: El[] = []): El[] {
    if (Array.isArray(node)) { node.forEach((n, i) => grown(n as ReactNode, `${path}/${i}`, out)); return out }
    if (!isValidElement(node)) return out
    const el = node as El
    if (typeof el.type === "function") {
      const id = `${path}/${el.type.name}:${el.key ?? ""}`
      return grown(scoped(id, () => (el.type as (p: unknown) => ReactNode)(el.props)), id, out)
    }
    out.push(el)
    return grown(el.props.children, `${path}/${String(el.type)}`, out)
  }
  const said = (node: ReactNode): string => Array.isArray(node) ? node.map(said).join("")
    : typeof node === "string" || typeof node === "number" ? String(node) : ""
  const onMe = vi.fn(), onAddAgent = vi.fn()
  let follow: string | undefined
  let login: Operator
  let homes: HomesAnswer
  const stale = { ...me, loginFreshUntil: Date.now() - 1, freshLogin: "/login?fresh=1" } as Operator
  const fresh = { ...me, loginFreshUntil: Date.now() + 600_000, freshLogin: "/login?fresh=1" } as Operator
  const tree = (): El[] => {
    const out = grown(render(() => Homes({ api, me: login, follow, onMe, onAddAgent })))
    render(() => null) // the effects of the components below the page
    return out
  }
  const text = (): string => tree().map((e) => said(e.props.children)).join("|")
  const labelled = (label: string): El[] => tree().filter((e) => e.props["aria-label"] === label)
  const button = (word: string): El | undefined => tree().find((e) => e.type === "button" && said(e.props.children) === word)
  const click = (e: El | undefined): void => { (e?.props.onClick as (() => void) | undefined)?.() }
  const rowAdd = (home: string): El[] => labelled(`Add agent to ${home}`).filter((e) => e.props.className === "homes-icon")
  const blocked = (): void => { vi.stubGlobal("window", { open: () => null, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } }) }
  const closed = (): void => { vi.stubGlobal("window", { open: () => ({ closed: true }), addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } }) }

  beforeEach(() => {
    api = { ...api, homes: async () => homes, myAgents: async () => ({ agents: mine ?? [], ...(trust ? { trust } : {}) }), me: async () => who }
    vi.stubGlobal("document", { addEventListener: () => {}, removeEventListener: () => {} })
    login = fresh
    follow = undefined
    homes = data
    onMe.mockClear()
    onAddAgent.mockClear()
  })

  it("a home of another person: the note, one Add agent, the follow's Save off, and on again with her agent there", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden"] }
    follow = "recipes"
    await vi.waitFor(() => { expect(text()).toContain("No agent of yours here") })
    expect(rowAdd("recipes")).toEqual([])                       // the open row leaves its own out
    expect(labelled("Add agent to recipes").length).toBe(1)     // the note's
    click(labelled("Add agent to recipes")[0])
    expect(onAddAgent).toHaveBeenCalledWith("recipes")
    const pick = labelled("Accept tasks from in recipes")[0]
    ;(pick?.props.onChange as (e: { target: { value: string } }) => void)({ target: { value: "on" } })
    await vi.waitFor(() => { expect(labelled("Save with passkey for recipes")[0]?.props).toMatchObject({ disabled: true, title: NO_RIGHT_TIP }) })
  })

  it("a home of another person: a login older than 10 minutes gets its fresh one before the follow's passkey", async () => {
    mine = [{ name: "a", home: "recipes", last_login: 0 }]
    trust = { left: 300, covered: ["recipes"] }
    follow = "recipes"
    login = stale
    await vi.waitFor(() => { expect(text()).toContain("Accept tasks from") })
    expect(text()).not.toContain("No agent of yours here")
    expect(rowAdd("recipes").length).toBe(1)
    const pick = labelled("Accept tasks from in recipes")[0]
    ;(pick?.props.onChange as (e: { target: { value: string } }) => void)({ target: { value: "on" } })
    await vi.waitFor(() => { expect(labelled("Save with passkey for recipes")[0]?.props.disabled).toBe(false) })
    closed()
    who = fresh
    const read = vi.spyOn(api, "me")
    click(labelled("Save with passkey for recipes")[0])
    await vi.waitFor(() => { expect(trustSend).toHaveBeenCalledTimes(1) }, 3000)
    expect(read).toHaveBeenCalled()                              // the pop-up came first
    expect(onMe).toHaveBeenCalledWith(expect.objectContaining({ loginFreshUntil: fresh.loginFreshUntil }))
  })

  it("a home of another person: the follow's fields are locked while the pop-up is open, and what is seen is sent", async () => {
    mine = [{ name: "a", home: "recipes", last_login: 0 }]
    trust = { left: 300, covered: ["recipes"] }
    follow = "recipes"
    login = stale
    who = stale
    const pop = { closed: false }
    vi.stubGlobal("window", { open: () => pop, addEventListener: () => {}, removeEventListener: () => {}, location: { origin: "" } })
    await vi.waitFor(() => { expect(labelled("Accept tasks from in recipes").length).toBe(1) })
    const pick = (): El | undefined => labelled("Accept tasks from in recipes")[0]
    const conditions = (): unknown[] => ["Whose coordinator in recipes", "Sandboxed agents only in recipes", "Repo pattern for recipes", "Hosts for recipes"]
      .map((label) => labelled(label)[0]?.props.disabled)
    ;(pick()?.props.onChange as (e: { target: { value: string } }) => void)({ target: { value: "on" } })
    await vi.waitFor(() => { expect(labelled("Save with passkey for recipes")[0]?.props.disabled).toBe(false) })
    expect([pick()?.props.disabled, ...conditions()]).toEqual([false, false, false, false, false])
    click(labelled("Save with passkey for recipes")[0])
    expect([pick()?.props.disabled, ...conditions()]).toEqual([true, true, true, true, true]) // nothing is taken back under it
    pop.closed = true // the person closes the window without signing in
    await vi.waitFor(() => { expect(text()).toContain("Sign-in closed.") }, 3000)
    expect([pick()?.props.disabled, pick()?.props.value]).toEqual([false, "on"]) // open again, with what stands there
    expect(trustSend).not.toHaveBeenCalled()
    pop.closed = false
    click(labelled("Save with passkey for recipes")[0])
    expect(pick()?.props.disabled).toBe(true)
    who = fresh
    pop.closed = true
    await vi.waitFor(() => { expect(trustSend).toHaveBeenCalledTimes(1) }, 3000)
    const env = loads(new TextEncoder().encode(trustSend.mock.calls[0]?.[0].envelope)) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ kind: "follow", persons: ["erin"] }) // the follow that was seen
  })

  it("a halted own home says nothing, so its open row keeps its Add agent", async () => {
    homes = { ...data, owned: [...data.owned, { name: "shed", public: false, halt: { by: "s0", admin: false, at: 1 } }] } as HomesAnswer
    mine = []
    trust = { left: 300, covered: [] }
    await vi.waitFor(() => { expect(labelled("Edit shed").length).toBe(1) })
    click(labelled("Edit shed")[0])
    await vi.waitFor(() => { expect(labelled("Edit shed")[0]?.props["aria-expanded"]).toBe(true) })
    expect(text()).not.toContain("No agent of yours here")
    expect(rowAdd("shed").length).toBe(1)
  })

  /** Picks both switches of the pattern in garden (RT-6.70 step 8): Coordinator and Reviewers. */
  const choose = (coordinator: "Yes" | "No", reviewers: "Yes" | "No"): void => {
    for (const [group, word] of [["Coordinator of garden", coordinator], ["Reviewers of garden", reviewers]]) {
      click((labelled(group)[0]?.props.children as El[]).find((b) => b.props.children === word))
    }
  }

  it("an own home: the note, one Add agent, No coordinator kept off; and the fresh login before its passkey", async () => {
    mine = []
    trust = { left: 300, covered: [] }
    await vi.waitFor(() => { expect(labelled("Edit garden").length).toBe(1) })
    expect(rowAdd("garden").length).toBe(1)                      // a closed row keeps its own
    click(labelled("Edit garden")[0])
    await vi.waitFor(() => { expect(labelled("No agent of yours in garden").length).toBe(1) })
    expect(rowAdd("garden")).toEqual([])
    expect(labelled("Add agent to garden").length).toBe(1)
    choose("No", "No")
    expect(button("Save with passkey")?.props).toMatchObject({ disabled: true, title: NO_RIGHT_TIP })
  })

  it("an own home with her agent: a login older than 10 minutes gets its fresh one before the switch's passkey", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden"] }
    login = stale
    await vi.waitFor(() => { expect(labelled("Edit garden").length).toBe(1) })
    click(labelled("Edit garden")[0])
    await vi.waitFor(() => { expect(labelled("Coordinator of garden").length).toBe(1) })
    expect(text()).not.toContain("No agent of yours here")
    choose("No", "No")
    expect(button("Save with passkey")?.props.disabled).toBe(false)
    blocked()
    click(button("Save with passkey"))
    await vi.waitFor(() => { expect(text()).toContain("Sign-in pop-up blocked.") })
    expect(trustSend).not.toHaveBeenCalled()
    closed()
    who = fresh
    click(button("Save with passkey"))
    await vi.waitFor(() => { expect(onMe).toHaveBeenCalled() }, 3000)
  })
})

describe("RT-6.52 step 1b a home that waits for an agent and is not covered yet (#1902)", () => {
  it("is a target of the save all the same: a refusal there ends under \"Not updated\", with \"Send again\"", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden"], waits: ["recipes"] } // waits: the open homes without an agent of hers where the login service gives the right; covered: the homes the session's credential names
    await settled()
    page().approvals.setView(keys)
    page().approvals.pick("host")
    expect(page().settings.noRight).toBeUndefined() // the default still reaches garden
    trustSend.mockImplementation(async ({ home }) => { if (home === "recipes") throw new TrustRefused("refused", 403) })
    try {
      page().settings.sign()
      page().settings.gesture()
      await vi.waitFor(() => { expect(loadApprovals("ann")).not.toBeNull() })
      expect(trustSend.mock.calls.map((c) => c[0].home).sort()).toEqual(["garden", "recipes"])
      expect(loadApprovals("ann")).toMatchObject({ took: ["garden"], failed: ["recipes"] })
      expect(html()).toContain("Not updated: recipes")
      expect(html()).toContain(">Send again<")
    } finally {
      trustSend.mockImplementation(async () => {})
    }
  })

  it("is a target of the foreign requests' save too", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden"], waits: ["recipes"] }
    await settled()
    page().approvals.setView(keys)
    page().foreign.pick("nobody")
    trustSend.mockImplementation(async ({ home }) => { if (home === "recipes") throw new TrustRefused("refused", 403) })
    try {
      expect(await page().foreign.sign("picked")).toBe(true)
      expect(trustSend.mock.calls.map((c) => c[0].home).sort()).toEqual(["garden", "recipes"])
      expect(loadForeign("ann")).toMatchObject({ took: ["garden"], failed: ["recipes"] })
      expect(page().foreign.missing).toEqual(["recipes"])
      expect(html()).toContain("Accept foreign requests from, not updated: recipes")
    } finally {
      trustSend.mockImplementation(async () => {})
    }
  })

  it("\"Send again\" for approvals asks who holds the record, then compares with the click: a copy replaced meanwhile is not sent", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden", "recipes"], waits: ["recipes"] }
    saveApprovals("ann", await keptApprovals(NOW - 9, { failed: ["recipes"] }))
    await settled()
    page().approvals.setView(keys)
    expect(html()).toContain("Not updated: recipes")
    const newer = await keptApprovals(NOW - 5), read = api.trustOwn
    const shown = page() // the page as the click finds it: every reading it started has ended
    await idle()
    let asked = 0
    api.trustOwn = async () => { asked++; saveApprovals("ann", newer); return read() } // another tab signs while the bus is asked
    const go = shown.approvals.go("again")
    expect(asked).toBe(1) // the click itself found nothing changed
    expect(await go).toBe(false)
    expect(trustSend).not.toHaveBeenCalled()
    expect(page().approvals.againNote?.text).toBe(CHANGED_TEXT)
    expect(loadApprovals("ann")).toEqual(newer)
  })
})

describe("RT-6.52 step 1b a home without an agent while nothing says whether the login may write it (#1902)", () => {
  const refuseRecipes = (): void => {
    trustSend.mockImplementation(async ({ home }) => { if (home === "recipes") throw new TrustRefused("refused", 403) })
  }
  const signApprovals = async (): Promise<void> => {
    page().approvals.setView(keys)
    page().approvals.pick("host")
    page().settings.sign()
    page().settings.gesture()
    await vi.waitFor(() => { expect(loadApprovals("ann")).not.toBeNull() })
  }
  const signForeign = async (): Promise<void> => {
    page().approvals.setView(keys)
    page().foreign.pick("nobody")
    expect(await page().foreign.sign("picked")).toBe(true)
  }

  it("the console does not know the login service's list: a refusal of the approvals there ends under \"Not updated\"", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden"], waits_known: false }
    await settled()
    refuseRecipes()
    try {
      await signApprovals()
      expect(trustSend.mock.calls.map((c) => c[0].home).sort()).toEqual(["garden", "recipes"])
      expect(loadApprovals("ann")).toMatchObject({ took: ["garden"], failed: ["recipes"] })
      expect(html()).toContain("Not updated: recipes")
      expect(html()).toContain(">Send again<")
    } finally {
      trustSend.mockImplementation(async () => {})
    }
  })

  it("the console does not know the login service's list: a refusal of the foreign requests there is a failure too", async () => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden"], waits_known: false }
    await settled()
    refuseRecipes()
    try {
      await signForeign()
      expect(loadForeign("ann")).toMatchObject({ took: ["garden"], failed: ["recipes"] })
      expect(page().foreign.missing).toEqual(["recipes"])
      expect(html()).toContain("Accept foreign requests from, not updated: recipes")
    } finally {
      trustSend.mockImplementation(async () => {})
    }
  })

  it("no agent anywhere and the list not known: \"Sign\" is not held back", async () => {
    mine = []
    trust = { left: 300, covered: [], waits_known: false }
    await settled()
    page().approvals.setView(keys)
    page().approvals.pick("host")
    expect(page().settings.noRight).toBeUndefined()
  })

  it.each([
    ["approvals", signApprovals, () => loadApprovals("ann")],
    ["foreign requests", signForeign, () => loadForeign("ann")],
  ] as const)("a login service before 0.134.0 names no list and nothing unknown: the refusal there is passed over as before: %s", async (_kind, sign, kept) => {
    mine = [{ name: "a", home: "garden", last_login: 0 }]
    trust = { left: 300, covered: ["garden"] }
    await settled()
    refuseRecipes()
    try {
      await sign()
      expect(trustSend.mock.calls.map((c) => c[0].home).sort()).toEqual(["garden", "recipes"])
      expect(kept()).toMatchObject({ took: ["garden"], failed: [] })
      expect(html()).not.toContain("Not updated")
      expect(page().foreign.missing).toEqual([])
    } finally {
      trustSend.mockImplementation(async () => {})
    }
  })
})
