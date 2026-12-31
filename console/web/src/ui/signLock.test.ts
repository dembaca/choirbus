// The Manage page's signers send within the lock that the dialog before a removal judges in (#1768, RT-6.55 step 5):
// taken after the gesture, since a browser asks for the passkey only right after a click.
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { TrustRefused, type ConsoleApi } from "../api/types"
import { SEND_MS } from "../trust/limit"
import { loadApprovals } from "../trust/approvalsStore"
import { loadFollows } from "../trust/followStore"
import { loadForeign } from "../trust/foreignStore"
import { loadMandate } from "../trust/mandateStore"
import { loadPattern, savePattern } from "../trust/patternStore"
import { b64u } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { signApprovals } from "./approvalsSign"
import { listing, pageGlobals } from "./hookTestHelper"
import { signMandate } from "./MandateSign"
import { signPattern } from "./PatternSwitch"
import { RATE_WAIT_MS } from "./rateWait"
import { CHANGED_TEXT } from "./standing"
import { FOLLOW_DEFAULT, signFollow } from "./TrustFollow"
import { signForeign } from "./useForeign"

const NOW = Math.floor(Date.now() / 1000), soft = softPasskey("https://console.example")
const targets = { required: ["garden"], other: [] }
let order: string[], key: string, listed: string[] | Error, by: { api: ConsoleApi; anchor: string; signerKey: string; rp: string; now: number }

beforeEach(async () => {
  order = []
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
  vi.stubGlobal("PublicKeyCredential", class {})
  vi.stubGlobal("navigator", {
    credentials: { ...soft.credentials, get: (o: CredentialRequestOptions) => { order.push("gesture"); return soft.credentials.get(o) } },
    locks: { request: async (name: string, _how: object, job: () => Promise<unknown>) => { order.push(name); const got = await job(); order.push("free"); return got } },
  })
  const made = await soft.credentials.create({}) as { rawId: ArrayBuffer }
  key = b64u(new Uint8Array(made.rawId))
  listed = [key, "c2Vjb25k"]
  const keysList = async () => { order.push("list"); if (listed instanceof Error) throw listed; return listing(...listed).keysList() }
  by = { api: { ...mockApi(), keysList, trustSend: async () => { order.push("send") } }, anchor: "ann", signerKey: key, rp: "console.example", now: NOW }
})
afterEach(() => { vi.unstubAllGlobals() })

const check = (): void => { order.push("check") }

type Send = [string, string[], () => Promise<unknown>]
const view = () => ({ rp_id: "console.example", keys: [{ credential_id: key }], removed: [] }) as never
const SIGNS: Send[] = [
  ["approvals", ["check"], () => signApprovals({ ...by, targets, level: "most", homes: [], last: null, check })],
  ["foreign requests", ["person", "check"], () => signForeign({ ...by, targets, setting: { def: "approved", own: {}, people: {} }, last: null, asked: { check, person: () => { order.push("person") } } })],
  ["a follow", ["check"], () => signFollow({ ...by, home: { name: "garden", owner: "s", owner_anchor: "erin", state: "active" }, choice: { ...FOLLOW_DEFAULT, on: true }, check })],
  ["the pattern", [], () => signPattern({ api: by.api, anchor: "ann", view: view() }, "garden", "ad-hoc", NOW)],
]
const mandate = () => signMandate({ api: by.api, anchor: "ann", view: view() }, "garden", { coordinator: "web", untilDay: "", note: "" }, NOW)
/** What this browser keeps of each. */
const kept = () => [loadApprovals("ann"), loadForeign("ann"), loadFollows("ann").garden ?? null, loadPattern("ann", "garden"), loadMandate("ann", "garden")]

it.each(SIGNS)("%s: gesture, lock, key list, check, send", async (_what, asked, sign) => {
  await sign()
  expect(order).toEqual(["gesture", "cb.sign.ann", "list", ...asked, "send", "free"])
})

it("the mandate: gesture, key list, send", async () => {
  await mandate()
  expect(order).toEqual(["gesture", "list", "send"])
})

it.each([...SIGNS, ["the mandate", [], mandate] as Send])("%s: sends and keeps nothing where its passkey went from the list during the gesture, another one is left (#1768)", async (_what, _asked, sign) => {
  listed = ["c2Vjb25k"]
  const e = await sign().then(() => null, (e: unknown) => e)
  expect(e).toMatchObject({ message: CHANGED_TEXT, view: { keys: [{ credential_id: "c2Vjb25k" }] } })
  expect(order.filter((o) => ["gesture", "list", "send"].includes(o))).toEqual(["gesture", "list"])
  expect(kept()).toEqual([null, null, null, null, null])
})

it.each([...SIGNS, ["the mandate", [], mandate] as Send])("%s: a list that cannot be read stops nothing", async (_what, _asked, sign) => {
  listed = new Error("down")
  await sign()
  expect(order).toContain("send")
})

it("the limit is one request's: a wait at the console's own limit goes on past it, within the lock", async () => {
  let refusals = 3
  by.api.trustSend = async () => { order.push("send"); if (refusals-- > 0) throw new TrustRefused("rate", 429, null) }
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
  try {
    const waiting = { left: new AbortController().signal, freshUntil: undefined, say: () => {} }
    const done = signApprovals({ ...by, targets, level: "most", homes: [], last: null, waiting })
    await vi.waitFor(() => { expect(order).toContain("send") })
    expect(3 * RATE_WAIT_MS).toBeGreaterThan(SEND_MS)
    await vi.advanceTimersByTimeAsync(3 * RATE_WAIT_MS)
    expect(await done).toMatchObject({ problem: null, saved: { took: ["garden"] } })
  } finally { vi.useRealTimers() }
  expect(order).toEqual(["gesture", "cb.sign.ann", "list", "send", "send", "send", "send", "free"])
})

it("keeps the newer pattern that another tab signed while the passkey was asked for", async () => {
  const view = { rp_id: "console.example", keys: [{ credential_id: key }], removed: [] } as never
  const real = navigator.credentials, newer = { pattern: "coordinator" as const, iat: NOW + 5, until: NOW + 500 }
  vi.stubGlobal("navigator", { credentials: { get: async (o: CredentialRequestOptions) => { const got = await real.get(o); savePattern("ann", "garden", newer); return got } } })
  await signPattern({ api: by.api, anchor: "ann", view }, "garden", "ad-hoc", NOW)
  expect(loadPattern("ann", "garden")).toEqual(newer)
  savePattern("ann", "garden", { ...newer, iat: NOW + 6 })
  expect(loadPattern("ann", "garden")?.iat).toBe(NOW + 6)
})
