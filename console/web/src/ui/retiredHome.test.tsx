import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import type { HomesAnswer, MyAgent, Operator } from "../api/types"
import { loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { goneHomes, sendAgain, signApprovals, targetsFor } from "./approvalsSign"
import { deliverRecord } from "./ForeignAsk"
import { SignedApprovals } from "./SignedApprovals"
import { useApprovals } from "./useApprovals"
import { signForeign, useForeign } from "./useForeign"
import { useSettingsSigning } from "./useSettingsSigning"

vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

const NOW = 1_800_000_000
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [] } as unknown as Operator
const retiredAt = { by: "s0", admin: false, at: NOW }
/** `live` and `acme` are active; `mine-old` (own) and `theirs-old` (a member's row) are listed as retired; the
 * homes `left` and `served` are in no list, and only `served` still has an agent of the person's. */
const data = {
  owned: [{ name: "live" }, { name: "mine-old", retired: retiredAt }], offered: [{ name: "offered" }],
  member: [{ name: "acme", state: "active" }, { name: "theirs-old", state: "retired" }], names: {},
} as unknown as HomesAnswer
const mine = [{ name: "a", home: "served", last_login: 0 }, { name: "b", home: "mine-old", last_login: 0 }] as MyAgent[]
const GONE = ["mine-old", "theirs-old", "left"]
const STAY = ["acme", "offered", "served"]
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
  return { ...mockApi(), trustSend: vi.fn(async (_to: { home: string; envelope: string }) => {}) }
}
const sentTo = (a: ReturnType<typeof api>): string[] => a.trustSend.mock.calls.map(([to]) => to.home).sort()

function Page({ homes, agents }: { homes: HomesAnswer | null; agents: readonly MyAgent[] | null }) {
  const a = useApprovals({ api: mockApi(), me, data: homes, mine: agents, now: NOW * 1000 })
  const f = useForeign({ api: mockApi(), me, data: homes, mine: agents, view: null, now: NOW * 1000 })
  const s = useSettingsSigning(a, f)
  return <SignedApprovals a={a} f={f} s={s} api={mockApi()} me={me} data={homes ?? data} />
}
/** The two lines, "Not updated" of the signed approvals and of the foreign requests, as the homes each names. */
function lines(homes: HomesAnswer | null = data, agents: readonly MyAgent[] | null = mine): string[][] {
  const html = renderToStaticMarkup(<Page homes={homes} agents={agents} />).replace(/<!-- -->/g, "")
  return [/>Not updated: ([^<]*)</, /, not updated: ([^<]*)</].map((line) => (line.exec(html)?.[1] ?? "").split(", ").sort())
}
const both = (homes: string[]): string[][] => [[...homes].sort(), [...homes].sort()]

function keep(): void {
  storage()
  saveApprovals("ann", approvals)
  saveForeign("ann", foreign)
}

describe("RT-6.52 a retired home gets no record and is not listed as lacking one (#1797)", () => {
  it("tells a retired home from one that still counts", () => {
    const gone = goneHomes(data, mine)
    expect(GONE.filter(gone)).toEqual(GONE)
    expect([...STAY, "live"].filter(gone)).toEqual([])
  })

  it("keeps every home while the homes are not read, and a home in no list while the agents are not known", () => {
    expect(GONE.filter(goneHomes(null, mine))).toEqual([])
    for (const unknown of [null, undefined]) expect(GONE.filter(goneHomes(data, unknown))).toEqual(["mine-old", "theirs-old"])
  })

  it("drops an entry kept in the browser from both lines, and keeps the record", () => {
    keep()
    expect(lines()).toEqual(both(STAY))
    expect([loadApprovals("ann"), loadForeign("ann")]).toEqual([approvals, foreign])
    expect(lines(null)).toEqual(both([...GONE, ...STAY]))
    expect(lines(data, null)).toEqual(both([...STAY, "left"]))
  })

  const signed = { anchor: "ann", signerKey: "a2V5", rp: "console.example", now: NOW + 1 }
  const to = targetsFor(data, mine)
  const HOMES = ["acme", "live", "offered", "served"]

  it("sends a new chat-approvals record to none of them", async () => {
    storage()
    const a = api()
    await signApprovals({ ...signed, api: a, level: "host", homes: [], last: approvals, targets: to })
    expect(sentTo(a)).toEqual(HOMES)
  })

  it("sends a new foreign-requests record to none of them", async () => {
    storage()
    const a = api()
    await signForeign({
      ...signed, api: a, last: foreign, setting: { def: "nobody", own: {}, people: {} }, targets: to,
    })
    expect(sentTo(a)).toEqual(HOMES)
  })

  it("sends the kept record again to none of them", async () => {
    storage()
    const a = api()
    await sendAgain({ api: a, anchor: "ann", last: approvals, now: NOW + 1, targets: to })
    expect(sentTo(a)).toEqual(STAY)
  })

  it("sends the Asks page's record to none of them", async () => {
    storage()
    const a = api()
    await deliverRecord(a, {
      rec: { ...foreign, took: [] }, here: "live", others: ["acme"], anchor: "ann", gone: goneHomes(data, mine),
    })
    expect(sentTo(a)).toEqual(["acme", "live", "offered", "served"])
  })
})
