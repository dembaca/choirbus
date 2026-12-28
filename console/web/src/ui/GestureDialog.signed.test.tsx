import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { mockApi } from "../api/mock"
import type { HomesAnswer, KeysView, Operator } from "../api/types"
import { saveForeign } from "../trust/foreignStore"
import { loads, unb64u } from "../trust/signedobj"
import { LEVEL_NAMES } from "./approvalsState"
import { FOREIGN_NAMES } from "./foreignState"
import { GestureDialog } from "./GestureDialog"
import { forget, pageGlobals, render } from "./hookTestHelper"
import { useApprovals } from "./useApprovals"
import { useForeign } from "./useForeign"
import { ownFound, seenAny } from "./ownInTest"
import { useSettingsSigning, type Step } from "./useSettingsSigning"

const NOW = Math.floor(Date.now() / 1000)
const VIEW: KeysView = {
  rp_id: "console.example", origin: "https://console.example", removed: [],
  keys: [{ credential_id: "b2xk", alg: "ES256", public_key: "cHVi", label: "laptop", added: 1 }],
}
const data = {
  owned: [{ name: "garden", public: false }, { name: "shed", public: false }], member: [], offered: [], names: {},
} as unknown as HomesAnswer
const me = { username: "ann", anchor: "ann" } as unknown as Operator
const trustSend = vi.fn(async (_: { home: string; envelope: string }) => {})
const api = { ...mockApi(), trustSend, keysList: async () => VIEW }

beforeEach(() => {
  forget()
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
})
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks() })

const page = () => render(() => {
  const a = useApprovals({ own: ownFound, api, me, data, mine: [] })
  const f = useForeign({ own: ownFound, api, me, data, mine: [], view: VIEW })
  return { a, f, s: useSettingsSigning(a, f) }
})

/** What the dialog says each home holds after the signature, a followed default by its level. */
function dialogSays(step: Step): Record<string, string> {
  const { a, f, s } = page()
  const flow = { steps: [step], at: 0, wanted: "picked" as const, seen: seenAny }
  const html = renderToStaticMarkup(<GestureDialog a={a} f={f} s={{ ...s, flow }} data={data} />)
  const lines = html.matchAll(/foreign-after__home">([^<]*)<\/span><div class="sign__says"><div>(.*?)<\/div>/g)
  return Object.fromEntries([...lines].map(([, home, value]) =>
    [home, (value ?? "").replace(/<[^>]*>/g, "").split(" → ").pop() ?? ""]))
}

interface Signed { default: string; homes: { home: string; level: string }[] }

/** The same, from the record that went out last: a home it writes no level for follows its default. */
function recordSays(names: Record<string, string>): Record<string, string> {
  const envelope = loads(new TextEncoder().encode(trustSend.mock.lastCall?.[0].envelope)) as { object: string }
  const signed = loads(unb64u(envelope.object)) as unknown as Signed
  return Object.fromEntries([...signed.homes.map((h) => [h.home, names[h.level]]), ["Other homes", names[signed.default]]])
}

/** The dialog's lines with "Default (…)" read as its level. */
const levels = (said: Record<string, string>): Record<string, string> =>
  Object.fromEntries(Object.entries(said).map(([home, v]) => [home, v.replace(/^Default \((.*)\)$/, "$1")]))

describe("the dialog names what its gesture signs (RT-6.52 step 1b, RT-6.63 step 1, #1801)", () => {
  it("as the signed approvals' record holds it", async () => {
    page().a.setView(VIEW)
    page().a.pick("host")
    page().a.pickHome("garden", "none")
    const shown = dialogSays("approvals")
    expect(shown).toEqual({ garden: "Off", "Other homes": "Host only" })
    expect(await page().a.go("picked")).toBe(true)
    expect(recordSays(LEVEL_NAMES)).toEqual(shown)
  })

  it("as the foreign requests' record holds it, a home kept for its persons too", async () => {
    saveForeign("ann", {
      default: "nobody", homes: [{ home: "shed", level: "nobody", people: ["erin"] }], own: [], iat: NOW, until: NOW + 100,
      envelope: "{}", exp: NOW + 100, took: ["shed"], old: {}, failed: [],
    })
    page().f.pick("approved")
    page().f.pickHome("garden", "members")
    const shown = dialogSays("foreign")
    expect(shown).toEqual({ garden: "Home members", shed: "Default (People I approve)", "Other homes": "People I approve" })
    expect(await page().f.sign("picked")).toBe(true)
    expect(recordSays(FOREIGN_NAMES)).toEqual(levels(shown))
  })
})
