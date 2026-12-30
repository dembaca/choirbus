import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import type { HomesAnswer, MyAgent, Operator } from "../api/types"
import { saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { saveForeign, type SavedForeign } from "../trust/foreignStore"
import { GestureDialog } from "./GestureDialog"
import { useApprovals, type Approvals } from "./useApprovals"
import { useForeign, type Foreign } from "./useForeign"
import { ownFound, seenAny } from "./ownInTest"
import { useSettingsSigning, type Flow } from "./useSettingsSigning"

const NOW = 1_800_000_000
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [] } as unknown as Operator
const data = {
  owned: [{ name: "shop", public: false }], member: [], offered: [],
  names: { s1: "Erin" }, member_anchors: { s1: "erin" },
} as unknown as HomesAnswer

const approvals = (patch: Partial<SavedApprovals> = {}): SavedApprovals => ({
  default: "most", homes: [], iat: NOW, until: NOW + 100, envelope: "{}", exp: NOW + 100, took: ["shop"], old: {}, failed: [], ...patch,
})
const foreign = (patch: Partial<SavedForeign> = {}): SavedForeign => ({
  default: "nobody", homes: [], own: [], iat: NOW, until: NOW + 100, envelope: "{}", exp: NOW + 100, took: ["shop"], old: {},
  failed: [], ...patch,
})

beforeEach(() => {
  const kept = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) },
  })
})
afterEach(() => { vi.unstubAllGlobals() })

/** An agent that states a signed approvals record of the number `iat`. */
const agent = (iat: number): MyAgent => ({ name: "a", home: "shop", last_login: 0, approvals: { level: "none", iat } })

/** The dialog before the gesture `at` of "Sign" over both records, after `pick`; `mine`: the agents' list, read and
 * empty unless said. */
function dialog(
  at: number, pick?: (a: Approvals, f: Foreign) => void, wanted: Flow["wanted"] = "picked",
  { mine, over = false }: { mine: readonly MyAgent[] | null | undefined; over?: boolean } = { mine: [] },
): string {
  let picked = false
  let started = !over
  function Page() {
    const a = useApprovals({ own: ownFound, api: mockApi(), me, data, mine, now: NOW * 1000 })
    const f = useForeign({ own: ownFound, api: mockApi(), me, data, mine, view: null, now: NOW * 1000 })
    const s = useSettingsSigning(a, f)
    if (!started) { started = true; a.startOver() } else if (!picked && pick) { picked = true; pick(a, f) }
    return <GestureDialog a={a} f={f} s={{ ...s, flow: { steps: ["approvals", "foreign"], at, wanted, seen: seenAny } }} data={data} />
  }
  return renderToStaticMarkup(<Page />)
}

/** The dialog as text: the setting's name, then one line per home. */
function said(html: string): string[] {
  const what = /sign__what">([^<]*)</.exec(html)?.[1] ?? ""
  const lines = [...html.matchAll(/<li><span class="foreign-after__home">(.*?)<\/li>/g)]
    .map((m) => (m[1] ?? "").replace(/<\/span><div class="sign__says">/, ": ").replace(/<\/div><div>/g, " | ").replace(/<[^>]*>/g, ""))
  return [what, ...lines]
}

const both = (a: Approvals, f: Foreign): void => { a.pickHome("shop", "none"); f.pickHome("shop", "approved") }

describe("the dialog before a signature names what is signed (RT-6.52 step 1b, RT-6.63 step 1, #1801)", () => {
  it("names both settings with old and new value where nobody is approved", () => {
    saveApprovals("ann", approvals())
    saveForeign("ann", foreign())
    expect(said(dialog(0, both))).toEqual(["Signed approvals", "shop: Default (All but routine) → Off", "Other homes: All but routine"])
    expect(said(dialog(1, both))).toEqual(["Accept foreign requests from", "shop: Default (Nobody) → People I approve", "Other homes: Nobody"])
  })

  it("names the default setting's change too, and a dash where this browser knows no record", () => {
    const pick = (a: Approvals, f: Foreign): void => { a.pick("host"); f.pick("nobody") }
    expect(said(dialog(0, pick))).toEqual(["Signed approvals", "Other homes: All → Host only"])
    expect(said(dialog(1, pick))).toEqual(["Accept foreign requests from", "Other homes: — → Nobody"])
  })

  it("reads All as the old value where no record is kept here and no agent states one", () => {
    const pick = (a: Approvals): void => { a.pickHome("shop", "host") }
    expect(said(dialog(0, pick))).toEqual(["Signed approvals", "shop: Default (All) → Host only", "Other homes: All"])
  })

  it("shows no old approvals where no record is kept here and an agent states one", () => {
    const pick = (a: Approvals): void => { a.pickHome("shop", "host") }
    expect(said(dialog(0, pick, "picked", { mine: [agent(NOW)], over: true })))
      .toEqual(["Signed approvals", "shop: — → Host only", "Other homes: — → All"])
  })

  it("shows no old approvals while the agents' list is not read", () => {
    saveApprovals("ann", approvals())
    const pick = (a: Approvals): void => { a.pickHome("shop", "host") }
    expect(said(dialog(0, pick, "picked", { mine: undefined })))
      .toEqual(["Signed approvals", "shop: — → Host only", "Other homes: — → All but routine"])
  })

  it("keeps the approved persons, at the gesture that signs them", () => {
    saveApprovals("ann", approvals({ homes: [{ home: "shop", level: "host" }] }))
    saveForeign("ann", foreign({ homes: [{ home: "shop", level: "approved", people: ["erin", "carl"] }], own: ["shop"] }))
    const pick = (a: Approvals, f: Foreign): void => { a.pickHome("shop", ""); f.take("shop", "carl") }
    expect(said(dialog(0, pick))).toEqual(["Signed approvals", "shop: Host only → Default (All but routine)", "Other homes: All but routine"])
    expect(said(dialog(1, pick))).toEqual(["Accept foreign requests from", "shop: People I approve | Erin, −carl", "Other homes: Nobody"])
  })

  it("names every setting that Renew signs, never nothing", () => {
    saveApprovals("ann", approvals())
    saveForeign("ann", foreign())
    expect(said(dialog(0, undefined, "renew"))).toEqual(["Signed approvals", "Other homes: All but routine"])
    expect(said(dialog(1, undefined, "renew"))).toEqual(["Accept foreign requests from", "Other homes: Nobody"])
  })

  // no layout engine here: the dialog's own classes and the rules that let them wrap
  it("is built as the dialog that signs several settings, which does not scroll sideways at 390 px", () => {
    const html = dialog(1, both)
    for (const cls of ["approvals-scrim", "approvals-ask sign", "sign__list sign__list--cols", "sign__row", "sign__says", "sign__foot"]) {
      expect(html).toContain(`class="${cls}"`)
    }
    const css = readFileSync(fileURLToPath(new URL("./Homes.css", import.meta.url)), "utf8")
    expect(css).toMatch(/\.sign \{ width: 100%; max-width: 460px;/)
    expect(css).toMatch(/\.sign__row \{[^}]*grid-template-columns: 28px minmax\(0, 1fr\) auto/)
    expect(css).toMatch(/\.sign__row \.foreign-after li \{ flex-wrap: wrap;/)
    expect(css).toMatch(/\.sign__says \{[^}]*min-width: 0; overflow-wrap: anywhere/)
    expect(css).toMatch(/\.sign__foot \{[^}]*flex-wrap: wrap/)
    // the line that says what is lost names no home: across the row
    expect(css).toMatch(/\.sign__list--cols \.approvals-ends \{ grid-column: 1 \/ -1; \}/)
  })
})
