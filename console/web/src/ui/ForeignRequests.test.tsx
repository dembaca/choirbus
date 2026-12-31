import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { listing } from "./hookTestHelper"
import type { HomesAnswer, MyAgent, Operator } from "../api/types"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { foreignRequestLevel, loads, normalAnchor, parse, unb64u, type ForeignRequests } from "../trust/signedobj"
import {
  ANSWERS_TO, DROPPED_TEXT, homeOf, MarkedPeople, quietGesture, ForeignCell, ForeignDefault, ForeignSelect, ONLY_YOU, OTHERS_LABEL,
  OthersGet, UNKNOWN_EARLIER,
} from "./ForeignRequests"
import { GestureDialog } from "./GestureDialog"
import {
  anchorNames, approvalLines, approvedAfter, earliestEnd, entriesOf, foreignBox, foreignInForce, foreignNumbers, NO_FOREIGN_PICKS,
  publicHome, settingOfRecord, statedForeign, type ForeignPicks,
} from "./foreignState"
import { SignedApprovals } from "./SignedApprovals"
import { useApprovals, type Approvals } from "./useApprovals"
import { signForeign, useForeign, type Foreign } from "./useForeign"
import { NONE_FOUND, standingOf, statedTop } from "./standing"
import { ownFound, seenAny } from "./ownInTest"
import { ELSEWHERE_TEXT } from "./SettingState"
import { pairOf, useSettingsSigning, type SettingsSigning } from "./useSettingsSigning"

vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

const vectors = JSON.parse(readFileSync(
  fileURLToPath(new URL("../../../../tests/vectors/foreign-requests.json", import.meta.url)), "utf8")) as {
  anchors: { why: string; given: string; anchor: string }[]
}

const NOW = 1_800_000_000
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [] } as unknown as Operator
const data = {
  owned: [{ name: "shop", public: false }, { name: "open", public: true }], member: [{ name: "acme", state: "active" }],
  offered: [], names: { s1: "Erin", s2: "Bob Smith" }, member_anchors: { s1: "erin", s2: "bob.smith" },
} as unknown as HomesAnswer
const saved = (patch: Partial<SavedForeign> = {}): SavedForeign => ({
  default: "nobody", homes: [{ home: "shop", level: "approved", people: ["erin", "carl"] }], own: ["shop"],
  iat: NOW, until: NOW + 100, envelope: "{}", exp: NOW + 100, took: ["shop", "open", "acme"], old: {}, failed: [], ...patch,
})
const picks = (patch: Partial<ForeignPicks>): ForeignPicks => ({ ...NO_FOREIGN_PICKS, ...patch })
const agent = (iat: number): MyAgent => ({ name: "a", home: "shop", last_login: 0, foreign_requests: { iat } })

function storage(): void {
  const kept = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) },
  })
}
afterEach(() => { vi.unstubAllGlobals() })

function Page({ mine = null, show }: {
  mine?: readonly MyAgent[] | null; show?: (f: Foreign, s: SettingsSigning, a: Approvals) => React.ReactNode
}) {
  const a = useApprovals({ own: ownFound, api: mockApi(), me, data, mine, now: NOW * 1000 })
  const f = useForeign({ own: ownFound, api: mockApi(), me, data, mine, view: null, now: NOW * 1000 })
  const s = useSettingsSigning(a, f)
  return <>{show ? show(f, s, a) : <SignedApprovals a={a} f={f} s={s} api={mockApi()} me={me} data={data} />}</>
}
const html = (show?: (f: Foreign, s: SettingsSigning, a: Approvals) => React.ReactNode, mine: readonly MyAgent[] | null = null): string =>
  renderToStaticMarkup(<Page mine={mine} show={show} />)

/** Whether the page says that a newer record than `last` was signed elsewhere, once everything was read. */
const foreignElsewhere = (last: SavedForeign | null, mine: MyAgent[], over: number | null = null): boolean =>
  standingOf({ saved: last, stated: statedTop(foreignNumbers(mine), NONE_FOUND, NOW), mine, side: NONE_FOUND, over }) === "elsewhere"

describe("foreign requests on the Manage page (ADR-045, #1495)", () => {
  it("spells an anchor as the shared vectors do", () => {
    for (const v of vectors.anchors) expect(normalAnchor(v.given), v.why).toBe(v.anchor)
  })

  it("keeps everyone approved earlier, and gives a home without a level of its own the default's", () => {
    const record = saved({ default: "approved", own: [], homes: [{ home: "shop", level: "approved", people: ["erin"] }] })
    const moved = foreignBox(record, picks({ def: "nobody" })).draft
    expect(entriesOf(moved)).toEqual([{ home: "shop", level: "nobody", people: ["erin"] }])
    // an expired record's persons stay in the next one
    expect(settingOfRecord(saved({ until: NOW - 1 })).people).toEqual({ shop: ["erin", "carl"] })
    const picked = foreignBox(saved(), picks({ homes: { acme: "members" }, removed: { shop: ["carl"] } })).draft
    expect(entriesOf(picked)).toEqual([
      { home: "shop", level: "approved", people: ["erin"] }, { home: "acme", level: "members", people: [] },
    ])
  })

  it("waits for a signature only once something is picked", () => {
    expect(foreignBox(null, NO_FOREIGN_PICKS)).toMatchObject({ pending: false, base: { def: "approved" } })
    expect(foreignBox(null, picks({ def: "approved" })).pending).toBe(true)
    expect(foreignBox(saved(), picks({ def: "nobody" })).pending).toBe(false)
    expect(foreignBox(saved(), picks({ removed: { shop: ["carl"] } })).pending).toBe(true)
  })

  it("takes a higher number at an agent for a record signed elsewhere, also where this browser has none", () => {
    expect(foreignElsewhere(saved(), [agent(NOW + 1)])).toBe(true)
    expect(foreignElsewhere(saved(), [agent(NOW)])).toBe(false)
    expect(foreignElsewhere(null, [agent(5)])).toBe(true)
    expect(foreignElsewhere(null, [agent(0)])).toBe(false)
  })

  it("knows a level only where the home took the record, and after its end only Nobody", () => {
    expect(foreignInForce(saved(), "shop", NOW)).toBe("approved")
    expect(foreignInForce(saved({ took: [] }), "shop", NOW)).toBeNull()
    expect(foreignInForce(saved(), "shop", NOW + 100)).toBeNull()
    expect(foreignInForce(saved(), "open", NOW + 100)).toBe("nobody")
  })

  it("lists who is approved after signing, every home, a public one without Home members", () => {
    const after = approvedAfter(settingOfRecord(saved({ default: "members" })), ["open", "acme"], (h) => h === "open")
    expect(after).toEqual([
      { home: "open", level: "approved", people: [] }, { home: "acme", level: "members", people: [] },
      { home: "shop", level: "approved", people: ["erin", "carl"] },
    ])
    expect(anchorNames(data)("bob.smith")).toBe("Bob Smith")
    expect(anchorNames(data)("carl")).toBe("carl")
  })

  it("signs the whole record for 30 days under a number after the last one", async () => {
    storage()
    const trustSend = vi.fn(async () => {})
    const got = await signForeign({
      api: { ...mockApi(), ...listing("a2V5"), trustSend }, anchor: "ann", signerKey: "a2V5", rp: "console.example", now: NOW,
      targets: { required: ["shop"], other: [] }, last: saved({ iat: NOW + 7 }), setting: settingOfRecord(saved()),
    })
    const env = loads(new TextEncoder().encode(got.saved?.envelope ?? "")) as { object: string }
    const [kind, obj] = parse(unb64u(env.object))
    expect(kind).toBe("foreign-requests")
    expect(obj).toMatchObject({ signer: "ann", default: "nobody", iat: NOW + 8, until: NOW + 8 + 30 * 86400 })
    expect(foreignRequestLevel(obj as unknown as ForeignRequests, "shop")).toEqual(["approved", ["erin", "carl"]])
    expect(loadForeign("ann")?.took).toEqual(["shop", "open", "acme"])
    expect(trustSend).toHaveBeenCalledTimes(3) // every home that held the record before, too
  })

  it("preselects People I approve without a record and signs nothing by itself", () => {
    storage()
    const box = html()
    expect(box).toContain(">Accept foreign requests from<")
    // nobody chose it: outlined, not pressed
    expect(box).toMatch(/aria-pressed="false" class="approvals-level--unset">People I approve</)
    expect(box).toContain(">not set<")
    expect(box).not.toContain(">Sign<")
    expect(box).not.toContain("Renew")
    const cell = html((f) => <ForeignCell f={f} home="shop" />)
    expect(cell).toContain(">—<")
  })

  it("shows the record's level and its approved persons by name, each with a ×", () => {
    storage()
    saveForeign("ann", saved())
    expect(html((f) => <ForeignCell f={f} home="shop" />)).toMatch(/home-row__value--own">People I approve</)
    const select = html((f) => <ForeignSelect f={f} home="shop" data={data} />)
    expect(select).toContain('aria-label="Take back your yes for Erin"')
    expect(select).toContain('aria-label="Take back your yes for carl"')
    expect(html((f) => <ForeignSelect f={f} home="open" open data={data} />)).not.toContain("Home members")
  })

  it("reads a signed Home members as People I approve in another person's public home, signing nothing", () => {
    storage()
    saveForeign("ann", saved({ default: "nobody", homes: [{ home: "acme", level: "members", people: [] }], own: ["acme"] }))
    const row = (open: boolean | undefined): string => {
      const homes = { ...data, member: [{ name: "acme", state: "active", public: open }] } as unknown as HomesAnswer
      const flow = { steps: ["foreign" as const], at: 0, wanted: "picked" as const, seen: seenAny }
      return html((f, s, a) => (
        <>
          <span>{f.pending ? "pending" : "as signed"}</span>
          <ForeignCell f={f} home="acme" open={publicHome(homes, "acme")} />
          <ForeignSelect f={f} home="acme" open={publicHome(homes, "acme")} data={homes} />
          <GestureDialog a={a} f={f} s={{ ...s, flow }} data={homes} />
        </>
      ))
    }
    const shown = row(true)
    expect(shown).not.toContain("Home members")
    expect(shown).not.toContain("→")
    expect(shown).toMatch(/home-row__value--own">People I approve</)
    expect(shown).toContain('<option value="approved" selected="">People I approve</option>')
    // the dialog names acme's own level as the page reads it (#1801)
    expect(shown).toContain('acme</span><div class="sign__says"><div>People I approve</div></div>')
    expect(shown).toContain(">as signed<")
    expect(loadForeign("ann")?.homes[0]?.level).toBe("members")
    // without an explicit true, as before: a private home and a login service that says nothing
    for (const open of [false, undefined]) {
      expect(row(open)).toContain('<option value="members" selected="">Home members</option>')
      expect(row(open)).toContain('acme</span><div class="sign__says"><div>Home members</div></div>')
    }
  })

  it("says that someone signed elsewhere and offers nothing to change it", () => {
    storage()
    saveForeign("ann", saved())
    const box = html(undefined, [agent(NOW + 1)])
    expect(box).toContain(ELSEWHERE_TEXT)
    expect(box).not.toContain('aria-label="Renew"')
    expect(box).toContain(">Start over<")
    const select = html((f) => <ForeignSelect f={f} home="shop" data={data} />, [agent(NOW + 1)])
    expect(select).toContain("disabled")
    expect(select).not.toContain("Take back")
  })

  it("after Start over signs above the highest number an agent states, and says what is dropped", async () => {
    storage()
    saveForeign("ann", saved())
    const mine = [agent(NOW + 50)]
    expect(foreignElsewhere(saved(), mine, NOW + 50)).toBe(false)
    expect(foreignElsewhere(saved(), [agent(NOW + 51)], NOW + 50)).toBe(true)
    expect(statedForeign([agent(NOW + 50), agent(NOW + 4000)], NOW)).toBe(NOW + 50)
    const got = await signForeign({
      api: { ...mockApi(), ...listing("a2V5"), trustSend: vi.fn(async () => {}) }, anchor: "ann", signerKey: "a2V5", rp: "console.example",
      now: NOW, targets: { required: ["shop"], other: [] }, last: saved(), stated: NOW + 50,
      setting: foreignBox(null, picks({ def: "approved" })).draft,
    })
    expect(got.saved).toMatchObject({ iat: NOW + 51, homes: [], default: "approved" })
    const flow = { steps: ["foreign" as const], at: 0, wanted: "picked" as const, seen: seenAny }
    const dialog = html((f, s, a) => <GestureDialog a={a} f={{ ...f, dropped: true }} s={{ ...s, flow }} data={data} />)
    expect(dialog).toContain(DROPPED_TEXT)
  })

  it("offers Renew after the record ended", () => {
    storage()
    saveForeign("ann", saved({ until: NOW - 1, exp: NOW - 1 }))
    expect(html()).toContain('aria-label="Renew"')
  })

  it("shows the earlier end of the two at the top, none for Nobody alone", () => {
    const approvals = { default: "most", homes: [], until: NOW + 500 }
    expect(earliestEnd(approvals, saved(), NOW)).toBe(NOW + 100)
    expect(earliestEnd({ ...approvals, default: "all" }, saved(), NOW)).toBe(NOW + 100)
    expect(earliestEnd(approvals, saved({ homes: [] }), NOW)).toBe(NOW + 500)
    expect(earliestEnd(null, saved({ homes: [] }), NOW)).toBeNull()
    expect(earliestEnd(approvals, saved(), NOW + 100)).toBe(NOW + 500)
    storage()
    saveForeign("ann", saved({ until: NOW + 3 * 86400 }))
    expect(html()).toContain("term-soon")
  })

  it("lists before a gesture every home with someone approved or lost, the changes marked, none with nobody (#1594)", () => {
    storage()
    // nobody before or after: no line
    saveForeign("ann", saved({ default: "approved", homes: [{ home: "shop", level: "nobody", people: [] }] }))
    const flow = { steps: ["foreign" as const], at: 0, wanted: "picked" as const, seen: seenAny }
    const dialog = html((f, s, a) => <GestureDialog a={a} f={f} s={{ ...s, flow }} data={data} />)
    expect(dialog).toContain('shop</span><div class="sign__says"><div>Nobody</div></div>') // nobody there: no names
    expect(dialog).toContain('Other homes</span><div class="sign__says"><div>People I approve</div></div>')
    // approved and unchanged: shown plainly
    saveForeign("ann", saved())
    const same = html((f, s, a) => <GestureDialog a={a} f={f} s={{ ...s, flow }} data={data} />)
    expect(same.match(/foreign-after__home/g)).toHaveLength(2) // shop and the default
    expect(same).toContain("<div>People I approve</div><div><span>Erin</span><span>, carl</span></div>")
    // carl taken back with his ×: the dialog shows him lost, Erin plainly
    let took = false
    const lost = html((f, s, a) => {
      if (!took) { took = true; f.take("shop", "carl") }
      return <GestureDialog a={a} f={f} s={{ ...s, flow }} data={data} />
    })
    expect(lost).toContain("<span>Erin</span><span>, <strong>−carl</strong></span>")
    // one new, one lost, one unchanged; a home whose level turns Nobody loses its persons
    const before = { def: "nobody" as const, own: { shop: "approved" as const, acme: "approved" as const }, people: { shop: ["erin", "carl"], acme: ["bob"] } }
    const after = { def: "nobody" as const, own: { shop: "approved" as const, acme: "nobody" as const }, people: { shop: ["erin", "zoe"], acme: ["bob"] } }
    expect(approvalLines({ before, after }, { homes: ["shop", "acme", "open"], open: () => false })).toEqual([
      { home: "shop", members: null, people: [{ who: "erin", mark: "" }, { who: "zoe", mark: "+" }, { who: "carl", mark: "−" }] },
      { home: "acme", members: null, people: [{ who: "bob", mark: "−" }] },
    ])
  })

  it("shows Home members, chosen, kept or dropped, and the default's as one line (ADR-045 point 2, #1594)", () => {
    const set = (def: "nobody" | "approved" | "members", own: Record<string, "nobody" | "approved" | "members">, people: Record<string, string[]> = {}) =>
      ({ def, own, people })
    const at = (b: ReturnType<typeof set>, a: ReturnType<typeof set>) => approvalLines({ before: b, after: a }, { homes: ["shop", "acme"], open: () => false })
    expect(at(set("approved", {}), set("approved", { shop: "members" }))).toEqual([{ home: "shop", members: "+", people: [] }])
    expect(at(set("approved", { shop: "members" }, { shop: ["erin"] }), set("approved", { shop: "members" }, { shop: ["erin"] })))
      .toEqual([{ home: "shop", members: "", people: [{ who: "erin", mark: "" }] }])
    expect(at(set("approved", { shop: "members" }), set("approved", { shop: "approved" }))).toEqual([{ home: "shop", members: "−", people: [] }])
    // the default for all homes: one "Other homes" line, no line per home
    expect(at(set("approved", {}), set("members", {}))).toEqual([{ home: null, members: "+", people: [] }])
    expect(at(set("members", {}), set("members", {}))).toEqual([{ home: null, members: "", people: [] }])
    const html = renderToStaticMarkup(<>{at(set("approved", {}), set("members", { shop: "members" }, { shop: ["erin"] }))
      .map((l) => <MarkedPeople key={homeOf(l)} line={l} name={(n) => n} />)}</>)
    expect(html).toContain("<strong>+Home members</strong>")
    expect(html).toContain("<strong>+erin</strong>")
  })

  it("lists a home the record names only by its own level, gone from the page, at Home members (#1594)", () => {
    const gone = { def: "approved" as const, own: { "old-lab": "members" as const }, people: {} }
    // Renew signs the same setting: the home stands plainly with Home members
    expect(approvalLines({ before: gone, after: gone }, { homes: ["shop"], open: () => false }))
      .toEqual([{ home: "old-lab", members: "", people: [] }])
    // Nobody or People I approve without persons there still drop out
    const quietOwn = { def: "approved" as const, own: { "old-lab": "nobody" as const, x: "approved" as const }, people: {} }
    expect(approvalLines({ before: quietOwn, after: quietOwn }, { homes: ["shop"], open: () => false })).toEqual([])
    storage()
    saveForeign("ann", saved({ default: "approved", homes: [{ home: "old-lab", level: "members", people: [] }], own: ["old-lab"] }))
    const flow = { steps: ["foreign" as const], at: 0, wanted: "renew" as const, seen: seenAny }
    let quiet: boolean | null = null
    const dialog = html((f, s, a) => { quiet = quietGesture(f, "renew", data); return <GestureDialog a={a} f={f} s={{ ...s, flow }} data={data} /> })
    expect(quiet).toBe(false)
    expect(dialog).toContain('old-lab</span><div class="sign__says"><div>Home members</div></div>')
  })

  it("asks before a gesture that gives or takes Home members (#1594)", () => {
    storage()
    saveForeign("ann", saved({ homes: [] })) // a record known here, nobody approved: quiet so far
    let quiet: boolean[] = []
    let picked = false
    const flow = { steps: ["foreign" as const], at: 0, wanted: "picked" as const, seen: seenAny }
    const dialog = html((f, s, a) => {
      if (!picked) { picked = true; f.pickHome("shop", "members") }
      quiet = [quietGesture(f, "picked", data)]
      return <GestureDialog a={a} f={f} s={{ ...s, flow }} data={data} />
    })
    expect(quiet).toEqual([false])
    expect(dialog).toContain('shop</span><div class="sign__says"><div><strong>Default (Nobody) → Home members</strong></div></div>')
  })

  it("signs at the click itself where the question is left out, else opens it", () => {
    storage()
    for (const quiet of [true, false]) {
      const spy = vi.fn(async () => true)
      let picked = false
      let clicked = false
      let flowSeen: unknown = "unset"
      function Probe() {
        const a = useApprovals({ own: ownFound, api: mockApi(), me, data, mine: null, now: NOW * 1000 })
        const f = useForeign({ own: ownFound, api: mockApi(), me, data, mine: null, view: null, now: NOW * 1000 })
        if (!picked) { picked = true; f.pickHome("shop", "approved") }
        const s = useSettingsSigning(a, { ...f, sign: spy }, () => quiet)
        flowSeen = s.flow
        if (f.pending && !clicked) { clicked = true; s.sign() }
        return null
      }
      renderToStaticMarkup(<Probe />)
      expect(clicked).toBe(true)
      if (quiet) { expect(spy).toHaveBeenCalledWith("picked"); expect(flowSeen).toBeNull() }
      else { expect(spy).not.toHaveBeenCalled(); expect(flowSeen).toMatchObject({ steps: ["foreign"] }) }
    }
  })

  it("leaves the question out only with nobody to show and nothing to lose (ADR-045 point 2, #1594)", () => {
    storage()
    let quiet: boolean[] = []
    const probe = () => html((f) => { quiet = [quietGesture(f, "picked", data), quietGesture({ ...f, dropped: true }, "picked", data)]; return null })
    probe()
    expect(quiet).toEqual([true, false]) // never set: the first signature loses nothing
    html((f) => { quiet = [quietGesture({ ...f, standing: "started" }, "picked", data)]; return null })
    expect(quiet).toEqual([false]) // started over: approvals signed elsewhere are not kept
    saveForeign("ann", saved({ homes: [] }))
    probe()
    expect(quiet).toEqual([true, false])
    saveForeign("ann", saved())
    probe()
    expect(quiet).toEqual([false, false]) // someone to show
  })

  it("shows before a gesture who will be approved, home by home, and where this browser knows no record", () => {
    storage()
    const flow = { steps: ["approvals", "foreign"] as const, at: 0, wanted: "picked" as const, seen: seenAny }
    const dialog = (at = 1, of: Partial<Foreign> = {}) => html((f, s, a) => <GestureDialog a={a} f={{ ...f, ...of }} s={{ ...s, flow: { ...flow, at, steps: [...flow.steps] } }} data={data} />)
    expect(dialog()).not.toContain(UNKNOWN_EARLIER) // never set: nothing of another browser is lost
    expect(dialog(1, { standing: "started" })).toContain(UNKNOWN_EARLIER)
    expect(dialog()).toContain("2 of 2")
    expect(dialog(0)).toContain("1 of 2")
    expect(dialog(0)).not.toContain(UNKNOWN_EARLIER) // the approvals' gesture signs no foreign requests
    saveForeign("ann", saved())
    expect(dialog()).toContain("<span>Erin</span><span>, carl</span>")
    expect(dialog()).not.toContain(">acme<") // no entry there
    expect(dialog(0)).not.toContain("Erin")
    expect(dialog()).not.toContain(UNKNOWN_EARLIER)
  })

  it("puts Sign and Discard in the open home whose own setting changed", () => {
    const quiet = { pending: false, draft: { def: "all" }, base: { def: "all" }, pairAt: () => null }
    const box = foreignBox(saved(), picks({ removed: { shop: ["carl"] } }))
    expect(pairOf(quiet as never, box as never, ["shop", null])).toBe("shop")
    expect(pairOf(quiet as never, box as never, ["acme", null])).toBeNull()
    const def = foreignBox(saved(), picks({ def: "approved" }))
    expect(pairOf(quiet as never, def as never, ["shop"])).toBeNull()
  })

  it("shows what others get at each level: answers by the level, tasks and approvals only from you (ADR-045 points 6, 7)", () => {
    const item = (out: string, name: string, text: string) => expect(out).toContain(`aria-label="${name}: ${text.replace("'", "&#x27;")}"`)
    for (const level of ["nobody", "approved", "members"] as const) {
      const out = renderToStaticMarkup(<OthersGet level={level} />)
      expect(out).toContain(OTHERS_LABEL)
      item(out, "Answers", ANSWERS_TO[level])
      expect(out).toContain(`data-allowed="${level !== "nobody"}"`)
      item(out, "Tasks", ONLY_YOU)
      item(out, "Approvals", ONLY_YOU)
      expect(out.match(/data-allowed="false"/g)?.length).toBe(level === "nobody" ? 3 : 2)
    }
    expect(ANSWERS_TO.nobody).toBe("to you and your own agents only")
    // the default card follows the level its buttons show: "People I approve" preselected without a record
    const card = html((f) => <ForeignDefault f={f} />)
    item(card, "Answers", ANSWERS_TO.approved)
    // a record signed in another browser shows no level, so no column either
    const elsewhere = html((f) => <ForeignDefault f={{ ...f, standing: "elsewhere", locked: true, pressed: null }} />)
    expect(elsewhere).not.toContain(OTHERS_LABEL)
  })
})
