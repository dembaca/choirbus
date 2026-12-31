import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { listing } from "./hookTestHelper"
import type { HomesAnswer, Operator } from "../api/types"
import { loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { loadRetired } from "../trust/retiredStore"
import { goneHomes, sendAgain, signApprovals, targetsFor } from "./approvalsSign"
import { deliverRecord } from "./ForeignAsk"
import { SignedApprovals } from "./SignedApprovals"
import { useApprovals } from "./useApprovals"
import { signForeign, useForeign } from "./useForeign"
import { ownFound } from "./ownInTest"
import { useSettingsSigning } from "./useSettingsSigning"

vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

const NOW = 1_800_000_000
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [] } as unknown as Operator
const retiredAt = { by: "s0", admin: false, at: NOW }
type Row = { name: string; state?: "retired" }
/** An answer of `GET /v1/homes`: `live` is the person's own, `acme` a member's row, `offered` an offer; `own` and
 * `member` add to them, a row with a `state` as retired. */
const answer = (own: Row[] = [], member: Row[] = []): HomesAnswer => ({
  owned: [{ name: "live" }, ...own.map((h) => h.state ? { name: h.name, retired: retiredAt } : { name: h.name })],
  offered: [{ name: "offered" }],
  member: [{ name: "acme", state: "active" }, ...member.map((h) => ({ name: h.name, state: h.state ?? "active" }))],
  names: {},
}) as unknown as HomesAnswer
const GONE = ["mine-old", "theirs-old"]
/** `left` is in no list and was never seen as retired. */
const STAY = ["acme", "left", "offered"]
/** The homes while the two retired ones are still listed, and after the term: they are in no list any more. */
const listed = (): HomesAnswer => answer([{ name: "mine-old", state: "retired" }], [{ name: "theirs-old", state: "retired" }])
const old = Object.fromEntries([...GONE, ...STAY].map((h) => [h, NOW + 100]))
const delivery = { iat: NOW, until: NOW + 100, envelope: "{}", exp: NOW + 100, took: ["live"], old, failed: [...GONE, ...STAY] }
const approvals: SavedApprovals = { default: "most", homes: [], ...delivery }
const foreign: SavedForeign = { default: "nobody", homes: [], ...delivery }

function storage(): void {
  const kept = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) },
  })
}
afterEach(() => { vi.unstubAllGlobals() })

function api() {
  return { ...mockApi(), ...listing("a2V5"), trustSend: vi.fn(async (_to: { home: string; envelope: string }) => {}) }
}
const sentTo = (a: ReturnType<typeof api>): string[] => a.trustSend.mock.calls.map(([to]) => to.home).sort()

function Page({ homes }: { homes: HomesAnswer | null }) {
  const a = useApprovals({ own: ownFound, api: mockApi(), me, data: homes, mine: [], now: NOW * 1000 })
  const f = useForeign({ own: ownFound, api: mockApi(), me, data: homes, mine: [], view: null, now: NOW * 1000 })
  const s = useSettingsSigning(a, f)
  return <SignedApprovals a={a} f={f} s={s} api={mockApi()} me={me} data={homes ?? answer()} />
}
/** The two lines, "Not updated" of the signed approvals and of the foreign requests, as the homes each names. */
function lines(homes: HomesAnswer | null): string[][] {
  const html = renderToStaticMarkup(<Page homes={homes} />).replace(/<!-- -->/g, "")
  return [/>Not updated: ([^<]*)</, /, not updated: ([^<]*)</].map((line) => (line.exec(html)?.[1] ?? "").split(", ").sort())
}
const both = (homes: string[]): string[][] => [[...homes].sort(), [...homes].sort()]

function keep(): void {
  saveApprovals("ann", approvals)
  saveForeign("ann", foreign)
}

describe("RT-6.52 a retired home gets no record and is not listed as lacking one (#1797)", () => {
  it("drops one listed as retired from both lines, and keeps the record", () => {
    storage()
    keep()
    expect(lines(listed())).toEqual(both(STAY))
    expect([loadApprovals("ann"), loadForeign("ann")]).toEqual([approvals, foreign])
  })

  it("still leaves it out after its term, when it is in no list, also before the homes are read", () => {
    storage()
    keep()
    lines(listed())
    expect(lines(answer())).toEqual(both(STAY))
    expect(lines(null)).toEqual(both(STAY))
    expect(loadRetired("ann").sort()).toEqual(GONE)
    expect(loadRetired("bob")).toEqual([])
  })

  it("forgets the mark of a home listed as active again", () => {
    storage()
    keep()
    lines(listed())
    const back = answer([{ name: "mine-old" }], [{ name: "theirs-old" }])
    expect(lines(back)).toEqual(both([...GONE, ...STAY]))
    expect(loadRetired("ann")).toEqual([])
    expect(lines(answer())).toEqual(both([...GONE, ...STAY]))
  })

  it("keeps a home it never saw as retired", () => {
    storage()
    keep()
    expect(lines(answer())).toEqual(both([...GONE, ...STAY]))
    expect(lines(null)).toEqual(both([...GONE, ...STAY]))
    expect([...GONE, ...STAY].filter(goneHomes(answer(), "ann"))).toEqual([])
  })

  it("writes one answer down once, so an older one in another tab undoes no mark", () => {
    storage()
    const stale = answer([{ name: "mine-old" }])
    goneHomes(stale, "ann")
    goneHomes(listed(), "ann")
    goneHomes(stale, "ann")
    expect(loadRetired("ann").sort()).toEqual(GONE)
  })

  const refusing = () => { throw new Error("refused") }
  it.each([
    ["without", undefined],
    ["with a throwing", { getItem: refusing, setItem: refusing }],
  ])("goes by the list alone %s localStorage", (_how, store) => {
    vi.stubGlobal("localStorage", store)
    expect(GONE.filter(goneHomes(listed(), "ann"))).toEqual(GONE)
    expect(GONE.filter(goneHomes(answer(), "ann"))).toEqual([])
    expect(() => renderToStaticMarkup(<Page homes={listed()} />)).not.toThrow()
  })

  const signed = { anchor: "ann", signerKey: "a2V5", rp: "console.example", now: NOW + 1 }
  /** The term is over: the retired homes were seen and are in no list any more. */
  function later() {
    storage()
    goneHomes(listed(), "ann")
    return targetsFor(answer(), [], "ann")
  }
  const HOMES = ["acme", "left", "live", "offered"]

  it("sends a new chat-approvals record to none of them", async () => {
    const to = later()
    const a = api()
    await signApprovals({ ...signed, api: a, level: "host", homes: [], last: approvals, targets: to })
    expect(sentTo(a)).toEqual(HOMES)
  })

  it("sends a new foreign-requests record to none of them", async () => {
    const to = later()
    const a = api()
    await signForeign({ ...signed, api: a, last: foreign, setting: { def: "nobody", own: {}, people: {} }, targets: to })
    expect(sentTo(a)).toEqual(HOMES)
  })

  it("sends the kept record again to none of them", async () => {
    const to = later()
    const a = api()
    await sendAgain({ api: a, anchor: "ann", last: approvals, now: NOW + 1, targets: to })
    expect(sentTo(a)).toEqual(STAY)
  })

  it("sends the Asks page's record to none of them", async () => {
    later()
    const a = api()
    await deliverRecord(a, {
      rec: { ...foreign, took: [] }, here: "live", others: ["acme"], anchor: "ann", gone: goneHomes(answer(), "ann"),
    })
    expect(sentTo(a)).toEqual(HOMES)
  })
})
