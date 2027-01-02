import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("./ownRead", async (orig) => {
  const { NONE_FOUND } = await import("./standing")
  const read = { approvals: NONE_FOUND, requests: NONE_FOUND } // everything came, and nothing was ever signed
  return { ...(await orig<typeof import("./ownRead")>()), useOwnRead: () => ({ read, turn: 0, later: false, again: () => {} }) }
})
vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { mockApi } from "../api/mock"
import { TrustRefused, type HomesAnswer, type KeysView, type Operator } from "../api/types"
import { loadFollows, saveFollow, type SavedFollow } from "../trust/followStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { sign } from "../trust/passkey"
import { b64u, loads, unb64u } from "../trust/signedobj"
import { KEYS_UNREAD, NEEDS_KEY, parseUnsigned, UNSIGNED } from "../trust/unsigned"
import { ForeignCell, ForeignDefault } from "./ForeignRequests"
import { GestureDialog } from "./GestureDialog"
import { earliestEnd, foreignInForce } from "./foreignState"
import { FRESH_MESSAGE, FRESH_NOTES } from "./freshLogin"
import { forget, pageGlobals, render } from "./hookTestHelper"
import { useHomeSettings } from "./homeSettings"
import { RATE_WAIT_MS } from "./rateWait"
import { SignedApprovals } from "./SignedApprovals"
import { FOLLOW_DEFAULT, followLook, LIST_UNREAD, NO_PASSKEY, OtherHomes, ownSignerKey, followSignerOf, saveLabel, signFollow, unsignedLook, useFollowSave } from "./TrustFollow"
import { failureText } from "./TrustParts"
import { useApprovals } from "./useApprovals"
import { useForeign } from "./useForeign"
import { ownFound, seenAny } from "./ownInTest"
import { useSettingsSigning } from "./useSettingsSigning"

const NOW = Math.floor(Date.now() / 1000), DAY = 86400
const NONE: KeysView = { rp_id: "console.example", origin: "https://console.example", keys: [], removed: [] }
const LISTED: KeysView = { ...NONE, keys: [{ credential_id: "b2xk", alg: "ES256", public_key: "cHVi", label: "laptop", added: 1 }] }
const REMOVED: KeysView = { ...NONE, removed: [{ credential_id: "b2xk", at: 1 }] }
const HOME = { name: "recipes", owner: "s-erin", owner_anchor: "erin", state: "active" as const }
const data = { owned: [{ name: "garden", public: false }], member: [HOME], offered: [], names: {} } as unknown as HomesAnswer
const me = { username: "ann", anchor: "ann" } as unknown as Operator
const record = (patch: Partial<SavedForeign> = {}): SavedForeign => ({
  default: "approved", homes: [{ home: "garden", level: "nobody", people: [] }], own: ["garden"], until: NOW + 30 * DAY, iat: NOW,
  envelope: "{}", exp: NOW + 7 * DAY, took: ["garden", "recipes"], old: {}, failed: [], unsigned: true, ...patch,
})

const trustSend = vi.fn(async (_: { home: string; envelope: string }) => {})
/** The login service's key list as it is now, whatever the page read before. */
let listed: KeysView | Error = NONE
const api = { ...mockApi(), trustSend, keysList: async () => { if (listed instanceof Error) throw listed; return listed } }
const sentAt = (n: number) => new TextEncoder().encode(trustSend.mock.calls[n][0].envelope)
const signedAt = (n: number) => {
  const env = loads(sentAt(n)) as { object: string; proofs: object }
  return { proofs: Object.keys(env.proofs), obj: loads(unb64u(env.object)) as Record<string, unknown> }
}

beforeEach(() => {
  forget()
  listed = NONE
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.clearAllMocks() })

describe("RT-6.64 step 1: \"Accept tasks from\" without a passkey", () => {
  const choice = { ...FOLLOW_DEFAULT, on: true }
  it.each<[string, Partial<SavedFollow> | null]>([["its own", null], ["the newer one of another tab", { on: false, until: NOW + 91 * DAY }]])(
    "after its sending the form's row shows %s, as storage holds it", async (_which, newer) => {
      const other: SavedFollow | null = newer && { ...FOLLOW_DEFAULT, until: 0, owner: "erin", ...newer }
      trustSend.mockImplementationOnce(async () => { if (other) saveFollow("ann", "recipes", other) })
      const onSaved = vi.fn()
      const form = () => render(() => useFollowSave({ api, anchor: "ann", home: HOME, keys: "never", onSaved }))
      await vi.waitFor(() => { expect(form().ready).toBe(true) })
      await form().save(choice)
      expect(onSaved.mock.calls).toEqual([[loadFollows("ann").recipes]])
      expect(loadFollows("ann").recipes.on).toBe(other === null)
    })

  const send = (over: Partial<Parameters<typeof signFollow>[0]> = {}) =>
    signFollow({ api, anchor: "ann", signerKey: UNSIGNED, home: HOME, choice, now: NOW, rp: "console.example", ...over })

  it("goes out in the host's form, without a gesture, and is kept as not signed", async () => {
    const s = await send()
    const [kind, obj] = parseUnsigned(sentAt(0))
    expect(kind).toBe("follow")
    expect(obj).toMatchObject({ signer: "ann", home: "recipes", persons: ["erin"], iat: NOW, until: NOW + 90 * DAY })
    expect(sign).not.toHaveBeenCalled()
    expect(loadFollows("ann").recipes).toEqual({ ...s, unsigned: true })
  })

  it("numbers each record above the last one for that home, a signed one too, and a signed one is no longer marked", async () => {
    await send()
    await send({ choice: { ...choice, on: false } })
    listed = LISTED
    const signed = await send({ signerKey: "b2xk" })
    expect([parseUnsigned(sentAt(1))[1].iat, signedAt(2).obj.iat]).toEqual([NOW + 1, NOW + 2])
    expect(signedAt(2).proofs).toEqual(["assertion"])
    expect(signed.unsigned).toBeUndefined()
    expect(loadFollows("ann").recipes.unsigned).toBeUndefined()
  })

  it("does not go out once a passkey was made elsewhere, or where the list is not read", async () => {
    for (const [now, text] of [[LISTED, NEEDS_KEY], [REMOVED, NEEDS_KEY], [new Error("down"), KEYS_UNREAD]] as const) {
      listed = now
      await expect(send()).rejects.toThrow(text)
    }
    expect(trustSend).not.toHaveBeenCalled()
    expect(loadFollows("ann")).toEqual({})
  })

  it("is offered only to a person who never had one", () => {
    const keyOf = (view: KeysView | null, stored: string | null = null) => ownSignerKey(followSignerOf(view, stored, "console.example"))
    expect(keyOf(NONE)).toBe(UNSIGNED)
    expect(keyOf(LISTED)).toBe("b2xk")
    expect([keyOf(REMOVED), keyOf(null), keyOf(NONE, "b2xk")]).toEqual([null, null, null])
    expect([saveLabel(choice, true), saveLabel(FOLLOW_DEFAULT, true)]).toEqual(["Save", "Stop"])
  })

  it("holds until the first passkey, then shows Off until it is signed; unknown while the list is not read", () => {
    const s: SavedFollow = { ...choice, until: NOW + DAY, owner: "erin", unsigned: true }
    const look = followLook(s, "erin", NOW)
    expect(unsignedLook(look, s, "never")).toEqual({ ...look, mark: "set" })
    expect(unsignedLook(look, s, "key")).toEqual({ value: "Off", to: "Coordinator", mark: "due" })
    expect(unsignedLook(look, s, "gone")).toEqual({ value: "Off", to: "Coordinator", mark: "set" })
    expect(unsignedLook(look, s, "unread")).toEqual({ value: "—", to: "Coordinator", mark: "set" })
    expect(unsignedLook(look, { ...s, unsigned: undefined }, "key")).toEqual(look)
    const ended = followLook(s, "erin", NOW + DAY)
    expect(unsignedLook(ended, s, "key")).toEqual(ended)
  })

  it("the row says so in both states", async () => {
    await send()
    const row = (keys: "never" | "key") => renderToStaticMarkup(render(() =>
      <OtherHomes member={[HOME]} names={{}} api={api} me={me} keys={keys} />))
    forget()
    const before = row("never")
    expect(before).toContain('class="unsigned"')
    expect(before).toContain(">until ")
    const after = row("key")
    expect(after).toContain('class="unsigned unsigned--due"')
    expect(after).toMatch(/--default">Off<.*→<\/span>Coordinator</)
  })
})

/** The Manage page's two settings over a key list the page has read. */
const page = (view: KeysView | null, onView = vi.fn(), who = me) => render(() => {
  const a = useApprovals({ own: ownFound, api, me: who, data, mine: null })
  const f = useForeign({ own: ownFound, api, me: who, data, mine: null, view, onView })
  return { a, f, s: useSettingsSigning(a, f), onView }
})
const idle = async (view: KeysView | null) => vi.waitFor(() => { expect(page(view).s.busy).toBe(false) })

describe("RT-6.64 step 1: \"Accept foreign requests from\" without a passkey", () => {
  it("goes out unsigned, the whole setting, and is kept as not signed", async () => {
    page(NONE).f.pick("nobody")
    expect(page(NONE).s.unsigned).toBe(true)
    expect(await page(NONE).f.sign("picked")).toBe(true)
    const [kind, obj] = parseUnsigned(sentAt(0))
    expect([kind, obj.default, Number(obj.until) - obj.iat]).toEqual(["foreign-requests", "nobody", 30 * DAY])
    expect(trustSend.mock.calls.map((c) => c[0].home)).toEqual(["garden", "recipes"])
    expect(loadForeign("ann")).toMatchObject({ unsigned: true, default: "nobody" })
    expect(page(NONE).f.mark).toBe("set")
    expect(sign).not.toHaveBeenCalled()
  })

  it("does not go out where a passkey was made in another tab: the page learns of it", async () => {
    saveForeign("ann", record())
    const { f, onView } = page(NONE)
    listed = LISTED
    expect(await f.sign("renew")).toBe(false)
    expect(onView).toHaveBeenCalledWith(LISTED)
    expect(page(NONE).f.note?.text).toBe(NEEDS_KEY)
    page(NONE).f.again()
    await idle(NONE)
    expect(trustSend).not.toHaveBeenCalled()
    expect(loadForeign("ann")?.iat).toBe(NOW)
  })

  it("\"Send again\" skips a home whose subject holds the record already (#1902)", async () => {
    const last = record({ took: [], failed: ["garden", "recipes"] })
    saveForeign("ann", last)
    const was = api.trustOwn
    api.trustOwn = async () => ({ state: "complete", records: [{ home: "garden", envelope: b64u(new TextEncoder().encode(last.envelope)) }] })
    try {
      page(NONE).f.again()
      await idle(NONE)
      await vi.waitFor(() => { expect(loadForeign("ann")?.failed).toEqual([]) })
    } finally { api.trustOwn = was }
    expect(trustSend.mock.calls.map((c) => c[0].home)).toEqual(["recipes"])
    expect(loadForeign("ann")).toMatchObject({ took: ["garden", "recipes"], failed: [] })
    expect(page(NONE).f.missing).toEqual([])
  })

  const again = async (v: ReturnType<typeof page>): Promise<unknown> => { v.f.again(); return undefined }
  it.each([
    ["Save", (v: ReturnType<typeof page>) => v.f.sign("renew"), record()],
    ["Send again", again, record({ took: [], failed: ["garden", "recipes"] })],
  ])("%s asks the key list again after a wait at the console's limit", async (_how, go, last) => {
    vi.useFakeTimers()
    try {
      saveForeign("ann", last)
      const limit = async (): Promise<void> => { throw new TrustRefused("rate", 429, null) }
      trustSend.mockImplementationOnce(async () => {}).mockImplementationOnce(limit).mockImplementationOnce(limit)
      const open = page(NONE)
      const done = go(open)
      await vi.advanceTimersByTimeAsync(RATE_WAIT_MS) // nobody made a passkey: it goes out once more
      expect(trustSend).toHaveBeenCalledTimes(3)
      listed = LISTED
      await vi.advanceTimersByTimeAsync(5 * RATE_WAIT_MS)
      await done
      expect(trustSend).toHaveBeenCalledTimes(3)
      expect(open.onView).toHaveBeenCalledWith(LISTED)
      const now = page(NONE)
      expect([(go === again ? now.f.againNote : now.f.note)?.text, now.f.busy]).toEqual([NEEDS_KEY, false])
      expect(now.f.saved).toMatchObject({ took: ["garden"], failed: ["recipes"] })
    } finally { vi.useRealTimers() }
  })

  it.each([["the list not read", null, LIST_UNREAD], ["a removed passkey", REMOVED, NO_PASSKEY]])("with %s it goes nowhere and says why", async (_why, view, text) => {
    page(view).f.pick("nobody")
    expect(page(view).f.unsigned).toBe(false)
    expect(await page(view).f.sign("picked")).toBe(false)
    expect(page(view).f.note?.text).toBe(text)
    expect(trustSend).not.toHaveBeenCalled()
  })

  it("is signed whole after the first passkey, above its number, and what is picked stays picked", async () => {
    saveForeign("ann", record({ iat: NOW + 40 }))
    page(LISTED).f.pick("members")
    listed = LISTED
    const got = await page(LISTED).f.signLast()
    expect(got.saved?.unsigned).toBeUndefined()
    const { proofs, obj } = signedAt(0)
    expect(proofs).toEqual(["assertion"])
    expect(obj).toMatchObject({ signer_key: "b2xk", iat: NOW + 41, default: "approved", homes: [{ home: "garden", level: "nobody", people: [] }] })
    expect(page(LISTED).f).toMatchObject({ mark: null, pending: true, draft: { def: "members" } })
  })

  it("an unsigned record is sent to no home once there was a passkey", () => {
    saveForeign("ann", record({ took: ["garden"], failed: ["recipes"] }))
    expect(page(NONE).f.missing).toEqual(["recipes"])
    expect([page(LISTED).f.missing, page(REMOVED).f.missing, page(null).f.missing]).toEqual([[], [], []])
  })

  it("claims no more than the host does: an unsigned Nobody ends with its term", () => {
    const over = NOW + 30 * DAY
    expect([foreignInForce(record(), "garden", NOW), foreignInForce(record(), "garden", over)]).toEqual(["nobody", null])
    expect(foreignInForce(record({ unsigned: undefined }), "garden", over)).toBe("nobody")
    const nobody = record({ default: "nobody", homes: [] })
    expect(earliestEnd(null, nobody, NOW)).toBe(over)
    expect(earliestEnd(null, { ...nobody, unsigned: undefined }, NOW)).toBeNull()
  })

  it("the box and the rows mark it, grey before the first passkey and orange after; the button says Save", () => {
    saveForeign("ann", record())
    const html = (view: KeysView) => {
      const { f } = page(view)
      return renderToStaticMarkup(<><ForeignDefault f={f} /><ForeignCell f={f} home="garden" /></>)
    }
    expect(html(NONE).match(/class="unsigned"/g)).toHaveLength(2)
    expect(html(LISTED).match(/unsigned--due/g)).toHaveLength(2)
    const dialog = (view: KeysView) => {
      const { a, f, s } = page(view)
      return renderToStaticMarkup(<GestureDialog a={a} f={f} s={{ ...s, flow: { steps: ["foreign"], at: 0, wanted: "renew", seen: seenAny } }} data={data} />)
    }
    expect(dialog(NONE)).toMatch(/Save 1 setting<.*>Save</)
    expect(dialog(LISTED)).toMatch(/Sign 1 setting<.*>Sign</)
  })
})

describe("RT-6.64 step 1: Save with a login older than 10 minutes (RT-6.52 step 1b)", () => {
  const stale = { ...me, loginFreshUntil: Date.now() - 1, freshLogin: "/login?fresh=1" } as Operator
  /** A browser whose pop-up comes back at once; `api.me` then says that the login is fresh. */
  function popUp(who: Operator = me) {
    const pop = { closed: false, close: () => {} }, origin = "https://console.example"
    const open = vi.fn(() => pop)
    vi.stubGlobal("window", {
      open, location: { origin }, removeEventListener: () => {},
      addEventListener: (_: string, l: (e: unknown) => void) => {
        queueMicrotask(() => { l({ origin, source: pop, data: { type: FRESH_MESSAGE } }) })
      },
    })
    vi.spyOn(api, "me").mockResolvedValue({ ...who, loginFreshUntil: Date.now() + 600_000 })
    return open
  }
  const save = () => page(NONE, vi.fn(), stale).f.sign("picked")

  it("gets the fresh login first and then goes out without a signature", async () => {
    const open = popUp()
    page(NONE).f.pick("nobody")
    expect(await save()).toBe(true)
    expect(open).toHaveBeenCalledOnce()
    expect(parseUnsigned(sentAt(0))[1]).toMatchObject({ signer: "ann", default: "nobody" })
    expect(sign).not.toHaveBeenCalled()
  })

  it("goes nowhere where a passkey was made meanwhile, or another person signed in", async () => {
    popUp()
    listed = LISTED
    page(NONE).f.pick("nobody")
    expect(await save()).toBe(false)
    expect(page(NONE).f.note?.text).toBe(NEEDS_KEY)
    listed = NONE
    popUp({ ...me, username: "erin", anchor: "erin" })
    expect(await save()).toBe(false)
    expect(page(NONE).f.note?.text).toBe(FRESH_NOTES.other)
    expect(trustSend).not.toHaveBeenCalled()
  })
})

describe("RT-6.64 step 8: the box after the first passkey", () => {
  const settings = () => render(() => useHomeSettings({ api, me, data, mine: { agents: null }, open: null }))
  const box = () => {
    const { approvals, foreign, settings: s, signAll } = settings()
    const all = { ...signAll, run: null }
    return renderToStaticMarkup(<SignedApprovals a={approvals} f={foreign} s={s} all={all} api={api} me={me} data={data} />)
  }

  it("opens the dialog as the key list the page read gets its first key, and keeps the count and Sign after Later", async () => {
    saveForeign("ann", record())
    await signFollow({ api, anchor: "ann", signerKey: UNSIGNED, home: HOME, choice: { ...FOLLOW_DEFAULT, on: true }, now: NOW, rp: "" })
    settings().approvals.setView(NONE)
    expect(settings().signAll).toMatchObject({ run: null, due: 0 })
    expect(box()).not.toContain(">Sign<")
    settings().approvals.setView(LISTED)
    settings()
    expect(settings().signAll.run?.rows.map((r) => r.item.id)).toEqual(["follow recipes", "foreign"])
    settings().signAll.act.later()
    expect(settings().signAll.run).toBeNull()
    expect(box()).toMatch(/unsigned--due">.*2 not signed<\/span><button[^>]*>Sign</)
    expect(box()).not.toContain('aria-label="Renew"') // "Sign" does it
    settings().foreign.pick("members")
    expect(box()).toMatch(/>Discard</)
    expect(box()).not.toContain("2 not signed") // one "Sign" at a time
  })
})

describe("RT-6.64 step 1: the pair below a home's settings (#1594)", () => {
  it("says Save while the foreign requests go out without a signature, else Sign", () => {
    const at = () => render(() => useHomeSettings({ api, me, data, mine: { agents: null }, open: "garden" }))
    const pair = (view: KeysView) => {
      at().approvals.setView(view)
      return renderToStaticMarkup(<>{at().pair("garden")}</>)
    }
    at().foreign.pickHome("garden", "nobody")
    expect(pair(NONE)).toContain(">Save<")
    expect(pair(LISTED)).toContain(">Sign<")
  })
})

describe("RT-6.64: everything else needs a signature", () => {
  it("Require Signed Approvals goes nowhere without a passkey", async () => {
    page(NONE).a.setView(NONE)
    page(NONE).a.pick("host")
    expect(page(NONE).s.unsigned).toBe(false)
    page(NONE).s.sign()
    await idle(NONE)
    expect(page(NONE).a.note?.text).toBe(NO_PASSKEY)
    expect(trustSend).not.toHaveBeenCalled()
  })

  it("picked together, the foreign requests go alone and the approvals stay picked", async () => {
    page(NONE).a.setView(NONE)
    page(NONE).a.pick("none")
    page(NONE).f.pick("nobody")
    page(NONE).s.sign()
    expect(page(NONE).s).toMatchObject({ asksOff: false, flow: { steps: ["foreign"] } })
    page(NONE).s.gesture()
    await vi.waitFor(() => { expect(page(NONE).f.pending).toBe(false) })
    expect(trustSend.mock.calls.map((_, n) => parseUnsigned(sentAt(n))[0])).toEqual(["foreign-requests", "foreign-requests"])
    expect(page(NONE).a).toMatchObject({ pending: true, draft: { def: "none" } })
  })

  it("the server's reasons are said in words", () => {
    expect([failureText(new TrustRefused("passkey", 403)), failureText(new TrustRefused("keys_unread", 503))]).toEqual([NEEDS_KEY, KEYS_UNREAD])
  })
})
