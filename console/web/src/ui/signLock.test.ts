// The Manage page's signers send within the lock that the dialog before a removal judges in (#1768, RT-6.55 step 5):
// taken after the gesture, since a browser asks for the passkey only right after a click.
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { TrustRefused, type ConsoleApi } from "../api/types"
import { SEND_MS } from "../trust/limit"
import { loadPattern, savePattern } from "../trust/patternStore"
import { b64u } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { signApprovals } from "./approvalsSign"
import { pageGlobals } from "./hookTestHelper"
import { signPattern } from "./PatternSwitch"
import { RATE_WAIT_MS } from "./rateWait"
import { FOLLOW_DEFAULT, signFollow } from "./TrustFollow"
import { signForeign } from "./useForeign"

const NOW = Math.floor(Date.now() / 1000), soft = softPasskey("https://console.example")
const targets = { required: ["garden"], other: [] }
let order: string[], key: string, by: { api: ConsoleApi; anchor: string; signerKey: string; rp: string; now: number }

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
  by = { api: { ...mockApi(), trustSend: async () => { order.push("send") } }, anchor: "ann", signerKey: key, rp: "console.example", now: NOW }
})
afterEach(() => { vi.unstubAllGlobals() })

const check = (): void => { order.push("check") }

it.each([
  ["approvals", ["check"], () => signApprovals({ ...by, targets, level: "most", homes: [], last: null, check })],
  ["foreign requests", ["person", "check"], () => signForeign({ ...by, targets, setting: { def: "approved", own: {}, people: {} }, last: null, asked: { check, person: () => { order.push("person") } } })],
  ["a follow", ["check"], () => signFollow({ ...by, home: { name: "garden", owner: "s", owner_anchor: "erin", state: "active" }, choice: { ...FOLLOW_DEFAULT, on: true }, check })],
  ["the pattern", [], () => signPattern({ api: by.api, anchor: "ann", view: { rp_id: "console.example", keys: [{ credential_id: key }], removed: [] } as never }, "garden", "ad-hoc", NOW)],
])("%s: gesture, lock, check, send", async (_what, asked, sign) => {
  await sign()
  expect(order).toEqual(["gesture", "cb.sign.ann", ...asked, "send", "free"])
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
  expect(order).toEqual(["gesture", "cb.sign.ann", "send", "send", "send", "send", "free"])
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
