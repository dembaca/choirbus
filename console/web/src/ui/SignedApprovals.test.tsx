import { renderToStaticMarkup } from "react-dom/server"
import type { ReactNode } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mockApi } from "../api/mock"
import { listing } from "./hookTestHelper"
import { TrustRefused, type HomesAnswer, type MyAgent, type Operator } from "../api/types"
import { saveForeign } from "../trust/foreignStore"
import { lacking, loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { b64u, chatApprovalLevel, loads, parse, unb64u } from "../trust/signedobj"
import { approvalHomes, holdersOf, sendAgain, settled, signApprovals, targetsOf } from "./approvalsSign"
import { ApprovalsCell, ApprovalsSelect, memberApprovals } from "./ApprovalsHome"
import { boxState, holding, levelShown, approvalNumbers, NO_PICKS, pairHome, NUMBER_AHEAD_SEC, statedNumber, statedText, type Picks } from "./approvalsState"
import { OffDialog, OFF_QUESTION, OFF_WARNING, SignedApprovals } from "./SignedApprovals"
import { settlesPick, useApprovals, type Approvals } from "./useApprovals"
import { useForeign } from "./useForeign"
import { useSettingsSigning } from "./useSettingsSigning"

vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))
import { NONE_FOUND, standingOf, statedTop } from "./standing"
import { ownFound } from "./ownInTest"
import { sign } from "../trust/passkey"

const NOW = 1_800_000_000
const Member = ({ a }: { a: Approvals }) => {
  const parts = memberApprovals(a, "acme")
  return <>{parts.cell}{parts.select}</>
}
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [] } as unknown as Operator
const data = { owned: [{ name: "shop", retired: false }, { name: "old", retired: true }],
  member: [{ name: "acme", state: "active" }], offered: [], names: {} } as unknown as HomesAnswer
const saved = (patch: Partial<SavedApprovals> = {}): SavedApprovals => ({
  default: "most", homes: [], iat: NOW, until: NOW + 100, envelope: "{}", exp: NOW + 100, took: [], old: {}, failed: [], ...patch,
})

function storage(): void {
  const kept = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) },
  })
}
afterEach(() => { vi.unstubAllGlobals() })

function Page({ now, mine, who = me, show, answer = data }: {
  now: number; mine: readonly MyAgent[] | null | undefined; who?: Operator; show?: (a: Approvals) => ReactNode
  answer?: HomesAnswer
}) {
  const a = useApprovals({ own: ownFound, api: mockApi(), me: who, data: answer, mine, now: now * 1000 })
  const f = useForeign({ own: ownFound, api: mockApi(), me: who, data: answer, mine, view: a.view, now: now * 1000 })
  const s = useSettingsSigning(a, f)
  return <>{show ? show(a) : <SignedApprovals a={a} f={f} s={s} api={mockApi()} me={who} data={answer} />}</>
}
const box = (now = NOW, mine: readonly MyAgent[] | null = null): string =>
  renderToStaticMarkup(<Page now={now} mine={mine} />)
const agent = (home: string, approvals?: MyAgent["approvals"]): MyAgent =>
  ({ name: `${home}-${approvals?.level ?? "old"}`, home, last_login: 0, ...(approvals ? { approvals } : {}) })
const picks = (def: Picks["def"], homes: Picks["homes"] = {}): Picks => ({ def, homes })

/** Whether the page says that a newer record than `last` was signed elsewhere, once everything was read. */
const newerElsewhere = (last: { iat: number }, mine: readonly MyAgent[] | null | undefined): boolean =>
  standingOf({ saved: last, stated: statedTop(approvalNumbers(mine), NONE_FOUND, NOW), mine, side: NONE_FOUND, over: null }) === "elsewhere"

describe("RT-6.52 the Manage page's Default Settings box (#1379)", () => {
  it("shows All, every class signed and nothing to renew where this browser signed nothing", () => {
    storage()
    const html = box()
    expect(html).toContain(">Default Settings<")
    expect(html).toContain(">Require Signed Approvals<")
    expect(html).toMatch(/aria-pressed="true">All</)
    expect(html.match(/data-signed="true"/g)).toHaveLength(3)
    expect(html).toContain("Your Passkeys")
    expect(html).not.toContain("Renew")
    expect(html).not.toContain(">Sign<")
  })

  it("shows what this browser signed, its end and Renew; after the end no level is pressed, and Renew takes it", () => {
    storage()
    saveApprovals("ann", saved({ until: NOW + 20 * 86400, exp: NOW + 20 * 86400 }))
    const html = box()
    expect(html).toMatch(/aria-pressed="true">All but routine</)
    expect(html.match(/data-signed="false"/g)).toHaveLength(1)
    expect(html).toContain("until ")
    expect(html).toContain('aria-label="Renew"')
    const late = box(NOW + 20 * 86400)
    expect(late).not.toContain('aria-pressed="true"')
    expect(late).toMatch(/term-soon">.*ended /)
    expect(late).toContain('aria-label="Renew"')
    expect(late.match(/data-signed="true"/g)).toHaveLength(3) // "All" holds again
    // "All" ends in nothing else: it stays pressed
    saveApprovals("ann", saved({ iat: NOW + 1, default: "all" }))
    expect(box(NOW + 100)).toMatch(/aria-pressed="true">All</)
    expect(box(NOW + 100)).not.toContain("ended ")
  })

  it("marks its end and Renew amber in the last 7 days, and nothing where All holds (#1493)", () => {
    storage()
    const day = 86400
    saveApprovals("ann", saved({ until: NOW + 8 * day, exp: NOW + 8 * day }))
    expect(box()).toContain("until ")
    expect(box()).not.toContain("term-soon")
    expect(box()).not.toContain("approvals-renew--soon")
    expect(box(NOW + day)).toContain("term-soon")
    expect(box(NOW + day)).toContain("approvals-renew--soon")
    expect(box(NOW + day)).not.toContain("ends in")
    saveApprovals("ann", saved({ default: "all", until: NOW + day, exp: NOW + day }))
    expect(box()).not.toContain("term-soon")
    expect(box()).not.toContain("approvals-renew--soon")
  })

  it("keeps a change pending until signed, and asks only on the way to Off", () => {
    const at = (s: SavedApprovals | null, p: Picks) => boxState(s, p, NOW, false)
    expect(at(saved(), picks("host"))).toMatchObject({ base: { def: "most" }, draft: { def: "host" }, pending: true, asks: false })
    expect(at(saved(), picks("none"))).toMatchObject({ pending: true, asks: true })
    expect(at(saved({ default: "none" }), picks("none"))).toMatchObject({ pending: false, asks: false })
    expect(at(saved(), picks("most")).pending).toBe(false)
    // nothing known here: "All" can still be signed, to withdraw what another browser signed
    expect(at(null, picks("all"))).toMatchObject({ base: { def: "all" }, pending: true })
    expect(at(null, NO_PICKS).pending).toBe(false)
    expect(holding(saved(), NOW + 100)).toBeNull()
    const html = renderToStaticMarkup(<OffDialog onCancel={() => {}} onConfirm={() => {}} />)
    expect(OFF_QUESTION).toBe("Turn signing off?")
    expect(OFF_WARNING).toBe("Be aware that anyone with access to your Mattermost account can approve as you without a second authentication factor.")
    expect(html).toContain(OFF_QUESTION)
    expect(html).toContain(OFF_WARNING)
  })

  it("holds a level per home, following the default until it has its own", () => {
    const own = saved({ homes: [{ home: "shop", level: "host" }] })
    const at = (p: Picks) => boxState(own, p, NOW, false)
    expect(at(picks(null, { shop: "" }))).toMatchObject({ draft: { def: "most", homes: {} }, pending: true, asks: false })
    expect(at(picks(null, { shop: "host" })).pending).toBe(false)
    expect(at(picks(null, { acme: "none" }))).toMatchObject({ draft: { homes: { shop: "host", acme: "none" } }, asks: true })
    // the change stands in one open home's forms; a changed default keeps it in the box
    expect(pairHome(at(picks(null, { acme: "host" })), ["acme", null])).toBe("acme")
    expect(pairHome(at(picks(null, { acme: "host" })), ["shop", null])).toBeNull()
    expect(pairHome(at(picks("all", { acme: "host" })), ["acme"])).toBeNull()
    // an own home open and another person's being edited, both changed: the first alone
    expect(pairHome(at(picks(null, { shop: "all", acme: "all" })), ["shop", "acme"])).toBe("shop")
    expect(pairHome(at(picks(null, { acme: "all" })), ["shop", "acme"])).toBe("acme")
  })

  it("asks before \"Default\" turns a home off under a default of Off", () => {
    const own = saved({ default: "none", homes: [{ home: "shop", level: "all" }] })
    expect(boxState(own, picks(null, { shop: "" }), NOW, false)).toMatchObject({ draft: { homes: {} }, pending: true, asks: true })
    expect(boxState(own, picks(null, { shop: "host" }), NOW, false).asks).toBe(false)
    // and a home that is off already is not asked about again
    const off = saved({ default: "none", homes: [{ home: "shop", level: "none" }] })
    expect(boxState(off, picks(null, { shop: "" }), NOW, false).asks).toBe(false)
  })

  it("offers no level per home where the box offers none, without the person's anchor", () => {
    storage()
    const show = (who: Operator) => renderToStaticMarkup(<Page now={NOW} mine={[]} who={who}
      show={(a) => <><ApprovalsSelect a={a} home="shop" /><Member a={a} /></>} />)
    const without = show({ ...me, anchor: undefined })
    expect(without).not.toContain("<select")
    expect(without).not.toContain("Edit")
    expect(without).toContain("Signed approvals") // the row still says what the agents state
    expect(show(me)).toContain("<select")
  })

  it("locks the setting, with Start over, once an agent states a newer number than this browser signed", () => {
    storage()
    saveApprovals("ann", saved({ homes: [{ home: "shop", level: "none" }], failed: ["shop"] }))
    const same = [agent("shop", { level: "most", until: NOW + 100, iat: NOW })]
    const later = [agent("shop", { level: "most", until: NOW + 100, iat: NOW + 1 })]
    expect(newerElsewhere(saved(), same)).toBe(false)
    expect(newerElsewhere(saved(), later)).toBe(true)
    expect(newerElsewhere(saved(), [agent("shop"), { ...agent("acme"), approvals: { level: "all" } }])).toBe(false)
    expect(box(NOW, same)).toContain('aria-label="Renew"')
    const html = box(NOW, later)
    expect(html).toMatch(/<fieldset class="approvals-levels" aria-label="Require Signed Approvals" disabled="">/)
    expect(html).not.toMatch(/aria-pressed="true">(All|Host only|Off)/)
    expect(html).toContain("Changed elsewhere")
    expect(html).toContain('aria-label="Start over: Require Signed Approvals"')
    expect(html).not.toContain("Renew")
    expect(html).not.toContain("Send again")
    expect(html).not.toContain("until ")
    // nothing this browser holds is carried into what gets signed next
    expect(boxState(saved({ homes: [{ home: "shop", level: "none" }] }), picks("host"), NOW, true).draft).toEqual({ def: "host", homes: {} })
  })

  it("says in each row what the agents there state, an ended level as All, and a dash for none", () => {
    const mine = [agent("shop", { level: "host", until: NOW + 100 }), agent("shop", { level: "all" }), agent("shop"),
      agent("acme", { level: "none", until: NOW })]
    expect(statedText(mine, "shop", NOW)).toBe("Host only, All")
    expect(statedText(mine, "acme", NOW)).toBe("All")
    expect(statedText(mine, "other", NOW)).toBe("—")
    expect(statedText(undefined, "shop", NOW)).toBe("—")
  })

  it("draws a row's cell and select from the same state, for an own home and another's", () => {
    storage()
    saveApprovals("ann", saved({ homes: [{ home: "shop", level: "host" }] }))
    const html = renderToStaticMarkup(<Page now={NOW} mine={[agent("shop", { level: "host", until: NOW + 100 })]}
      show={(a) => <><ApprovalsCell a={a} home="shop" /><ApprovalsSelect a={a} home="shop" /><Member a={a} /></>} />)
    expect(html).toContain("Signed approvals")
    expect(html).toContain(">Host only</span>")
    expect(html).toMatch(/<option value="host" selected="">Host only</)
    expect(html).toContain('aria-label="Signed approvals of acme"')
    expect(html).not.toContain(">Sign<") // nothing picked
  })

  it("keeps a level picked and not signed over a \"Send again\"", () => {
    expect(settlesPick("again")).toBe(false)
    expect((["picked", "off", "renew"] as const).map(settlesPick)).toEqual([true, true, true])
    // the record sent again is the one signed before, so the pick is still a change after it
    expect(boxState(saved({ failed: ["shop"] }), picks("host"), NOW, false)).toMatchObject({ draft: { def: "host" }, pending: true })
  })

  it("reads a stored setting only in the record's shape", () => {
    storage()
    for (const bad of ["x", "null", JSON.stringify({ ...saved(), default: "some" }), JSON.stringify({ ...saved(), homes: [{ home: "a" }] })]) {
      localStorage.setItem("cb.trust.approvals.ann", bad)
      expect(loadApprovals("ann")).toBeNull()
    }
  })

  const api = (refuse: Record<string, string> = {}) => ({ ...mockApi(), ...listing("a2V5"), trustSend: vi.fn(async ({ home }: { home: string; envelope: string }) => {
    const state = refuse[home]
    if (state !== undefined) throw new TrustRefused(state, 403, state === "login_stale" ? "/login?fresh=1" : null)
  }) })
  const run = (a: ReturnType<typeof api>, patch: Partial<Parameters<typeof signApprovals>[0]> = {}) => signApprovals({
    api: a, anchor: "ann", signerKey: "a2V5", rp: "console.example", now: NOW, level: "host", homes: [], last: null,
    targets: { required: ["shop"], other: ["acme"] }, ...patch,
  })

  it("names every live home, the ones with an agent of the person's first", () => {
    expect(approvalHomes(data)).toEqual(["shop", "acme"])
    expect(targetsOf(["shop", "acme"], [{ home: "acme" }, { home: "gone" }] as never)).toEqual({ required: ["acme"], other: ["shop"] })
    expect(targetsOf(["shop"], null)).toEqual({ required: [], other: ["shop"] })
  })

  it("signs one record with one gesture for 30 days and sends it to every home", async () => {
    storage()
    vi.mocked(sign).mockClear()
    const a = api()
    const got = await run(a)
    expect(sign).toHaveBeenCalledTimes(1)
    expect(a.trustSend.mock.calls.map((c) => c[0].home)).toEqual(["shop", "acme"])
    expect(a.trustSend.mock.calls[0][0].envelope).toBe(a.trustSend.mock.calls[1][0].envelope)
    const env = loads(new TextEncoder().encode(a.trustSend.mock.calls[0][0].envelope)) as { object: string }
    const obj = parse(unb64u(env.object))[1] as Record<string, unknown>
    expect(obj).toMatchObject({ kind: "chat-approvals", signer: "ann", default: "host", homes: [], iat: NOW, until: NOW + 30 * 86400 })
    expect(chatApprovalLevel(obj as never, "shop")).toBe("host")
    expect(got.problem).toBeNull()
    expect(loadApprovals("ann")).toEqual(got.saved)
  })

  it("numbers a record after the highest the agents state, but not after one far ahead", async () => {
    const at = (iat: number) => agent("shop", { level: "none", until: NOW + 100, iat })
    expect(statedNumber([at(NOW + 90), at(NOW + NUMBER_AHEAD_SEC + 1), agent("acme")], NOW)).toBe(NOW + 90)
    expect(statedNumber([at(NOW + NUMBER_AHEAD_SEC)], NOW)).toBe(NOW + NUMBER_AHEAD_SEC)
    expect(statedNumber(undefined, NOW)).toBe(0)
    storage()
    // another browser with a fast clock signed: the withdrawal must still be the newest
    const got = await run(api(), { level: "all", stated: statedNumber([at(NOW + 90)], NOW) })
    expect(got.saved?.iat).toBe(NOW + 91)
    expect(newerElsewhere(got.saved ?? { iat: 0 }, [at(NOW + 90)])).toBe(false)
  })

  it("numbers a record after the one signed last, even with a clock that went back", async () => {
    storage()
    const got = await run(api(), { last: saved({ iat: NOW + 5 }) })
    expect(got.saved?.iat).toBe(NOW + 6)
  })

  it("passes over a home without an agent of the person's, and lists every other one that lacks the record", async () => {
    storage()
    expect((await run(api({ acme: "refused" }))).saved).toMatchObject({ took: ["shop"], failed: [] })
    expect((await run(api({ shop: "refused" }))).saved).toMatchObject({ took: ["acme"], failed: ["shop"] })
    expect((await run(api({ acme: "rate" }))).saved?.failed).toEqual(["acme"])
  })

  it("keeps a withdrawal listed for a home that runs the older record and refuses the newer one", async () => {
    storage()
    const off = (await run(api(), { level: "none" })).saved
    // the agent in shop has ended: the login service refuses the send, and the home holds "Off" until it ends
    const a = api({ shop: "refused" })
    const got = await run(a, { level: "all", last: off, targets: { required: [], other: ["shop", "acme"] } })
    expect(got.saved).toMatchObject({ default: "all", took: ["acme"], old: { shop: off?.until } })
    expect(lacking(loadApprovals("ann") as SavedApprovals, NOW + 1)).toEqual(["shop"])
    expect(box(NOW + 1)).toContain("Not updated: shop")
    expect(box(NOW + 1)).toContain(">Send again<")
    // still so after a third record, and gone only once the old one has ended
    const third = (await run(a, { level: "all", last: got.saved, targets: { required: [], other: ["shop"] } })).saved
    expect(third?.old.shop).toBe(off?.until)
    expect(lacking(third as SavedApprovals, off?.until ?? 0)).toEqual([])
    // an agent there again: the same signed record goes, without a gesture
    vi.mocked(sign).mockClear()
    const back = api()
    const sent = await sendAgain({ api: back, anchor: "ann", last: third as SavedApprovals, now: NOW + 2, targets: { required: ["shop"], other: [] } })
    expect(sign).not.toHaveBeenCalled()
    expect(back.trustSend.mock.calls).toEqual([[{ home: "shop", envelope: third?.envelope }]])
    expect(lacking(sent.saved as SavedApprovals, NOW + 2)).toEqual([])
    expect(box(NOW + 2)).not.toContain("Not updated")
  })

  it("a save reaches a home without an agent where the login may write it, and a refusal there is a failure (#1902)", async () => {
    storage()
    const waiting = targetsOf(["shop", "acme"], [agent("shop")], ["acme"])
    expect(waiting).toEqual({ required: ["shop", "acme"], other: [] })
    const a = api()
    const got = await run(a, { targets: waiting })
    expect(a.trustSend.mock.calls.map((c) => c[0].home)).toEqual(["shop", "acme"])
    expect(got).toMatchObject({ problem: null, saved: { took: ["shop", "acme"], failed: [], old: {} } })
    expect(box()).not.toContain("Not updated")
    // the bus refuses there though the login should have the right: listed, and the other homes have the record
    const no = await run(api({ acme: "refused" }), { targets: waiting, last: got.saved })
    expect(no.saved).toMatchObject({ took: ["shop"], failed: ["acme"] })
    expect(box(NOW + 1)).toContain("Not updated: acme")
  })

  it("with a login service before 0.134.0 a refusal in a home without an agent fails no save, and the home stays listed while it runs an older record (#1902)", async () => {
    storage()
    const older = targetsOf(["shop", "acme"], [agent("shop")])          // the trust state names no home that waits
    expect(older).toEqual({ required: ["shop"], other: ["acme"] })
    const first = await run(api({ acme: "refused" }), { targets: older })
    expect(first).toMatchObject({ problem: null, login: null, saved: { took: ["shop"], failed: [] } })
    expect(box()).not.toContain("Not updated")
    const next = await run(api({ acme: "refused" }), { targets: older, last: saved({ took: ["shop", "acme"], until: NOW + 500 }) })
    expect(next).toMatchObject({ problem: null, saved: { took: ["shop"], failed: [], old: { acme: NOW + 500 } } })
    expect(box(NOW + 2)).toContain("Not updated: acme")
  })

  it("\"Send again\" skips a home that holds the record already, and sends where the bus cannot say (#1902)", async () => {
    storage()
    const last = saved({ envelope: "{\"signed\":1}", took: ["shop"], failed: ["acme"], old: { lab: NOW + 50 } })
    const has = (...homes: string[]) => ({ state: "complete" as const, records: [
      ...homes.map((home) => ({ home, envelope: b64u(new TextEncoder().encode(last.envelope)) })),
      { home: "lab", envelope: b64u(new TextEncoder().encode("{\"older\":1}")) }] })
    const targets = { required: ["shop", "acme", "lab"], other: [] }
    const a = { ...api(), trustOwn: vi.fn(async () => has("shop", "acme")) }
    expect(await holdersOf(a, last.envelope)).toEqual(["shop", "acme"])
    const got = await sendAgain({ api: a, anchor: "ann", last, now: NOW + 1, targets })
    expect(a.trustSend.mock.calls.map((c) => c[0].home)).toEqual(["lab"])   // acme has it: one of its 32 places saved
    expect(got).toMatchObject({ problem: null, saved: { took: ["shop", "acme", "lab"], failed: [], old: {} } })
    expect(box(NOW + 1)).not.toContain("Not updated")
    // nothing to send at all: the copy is put right without a send
    const all = { ...api(), trustOwn: vi.fn(async () => has("acme", "lab")) }
    expect((await sendAgain({ api: all, anchor: "ann", last, now: NOW + 1, targets })).saved).toMatchObject({ failed: [], old: {} })
    expect(all.trustSend).not.toHaveBeenCalled()
    // a reading that is not complete, none (an older login service) or one that fails holds nothing back
    for (const own of [async () => ({ state: "reading" as const, records: [] }), async () => null, async () => { throw new Error("down") }]) {
      const b = { ...api(), trustOwn: vi.fn(own) }
      await sendAgain({ api: b as never, anchor: "ann", last, now: NOW + 1, targets })
      expect(b.trustSend.mock.calls.map((c) => c[0].home)).toEqual(["acme", "lab"])
    }
    expect(settled(last, [])).toBe(last)
  })

  it("\"Send again\" asks who holds the record first and checks after: what changed meanwhile sends and keeps nothing", async () => {
    storage()
    const last = saved({ envelope: "{\"signed\":1}", took: ["shop"], failed: ["acme"] })
    const targets = { required: ["shop", "acme"], other: [] }, order: string[] = []
    const a = { ...api(), trustOwn: vi.fn(async () => { order.push("holders"); return null }) }
    a.trustSend.mockImplementation(async ({ home }) => { order.push(`send ${home}`) })
    await sendAgain({ api: a, anchor: "ann", last, now: NOW + 1, targets, check: () => { order.push("check") } })
    expect(order).toEqual(["holders", "check", "send acme"])
    storage()
    const b = { ...api(), trustOwn: vi.fn(async () => null) }
    await expect(sendAgain({ api: b, anchor: "ann", last, now: NOW + 1, targets, check: () => { throw new Error("changed") } })).rejects.toThrow("changed")
    expect(b.trustSend).not.toHaveBeenCalled()
    expect(loadApprovals("ann")).toBeNull()
  })

  it("still names the home that missed a partly sent record after a reload", async () => {
    storage()
    await run(api({ acme: "rate" }))
    expect(box()).toContain("Not updated: acme")
  })

  it("drops a retired home this browser never saw listed, and keeps a living one that is missing (#1859)", () => {
    storage()
    saveApprovals("ann", saved({ old: { gone: NOW + 100, left: NOW + 100 }, failed: ["gone", "left"], took: ["shop"] }))
    saveForeign("ann", { default: "approved", homes: [], iat: NOW, until: NOW + 100, envelope: "{}", exp: NOW + 100,
      took: ["shop"], old: { gone: NOW + 100, left: NOW + 100 }, failed: ["gone", "left"] })
    const answer = { ...data, retired_names: ["gone"] } as HomesAnswer
    const html = renderToStaticMarkup(<Page now={NOW} mine={null} answer={answer} />)
    expect(html).toContain("Not updated: left<")
    expect(html).toContain("Accept foreign requests from, not updated: left<")
    // a login service before the field, in a browser that never heard of the retirement: as before
    storage()
    saveApprovals("ann", saved({ old: { gone: NOW + 100, left: NOW + 100 }, failed: ["gone", "left"], took: ["shop"] }))
    expect(box()).toContain("Not updated: gone, left")
  })

  it("lists every home not reached when the login runs out in the middle", async () => {
    storage()
    const stale = api({ b: "login_stale" })
    const got = await run(stale, { targets: { required: ["a"], other: ["b", "c"] } })
    expect(stale.trustSend).toHaveBeenCalledTimes(2)
    expect(got).toMatchObject({ login: "/login?fresh=1", saved: { took: ["a"], failed: ["b", "c"] } })
    expect(box()).toContain("Not updated: b, c")
  })

  it("does not let a late answer replace a newer record", () => {
    storage()
    saveApprovals("ann", saved({ iat: NOW + 9 }))
    saveApprovals("ann", saved({ default: "none" }))
    expect(loadApprovals("ann")?.iat).toBe(NOW + 9)
  })

  it("keeps nothing where no home took the record or the gesture was cancelled", async () => {
    storage()
    const nowhere = await run(api({ acme: "refused" }), { targets: { required: [], other: ["acme"] } })
    expect(nowhere).toMatchObject({ saved: null })
    expect(nowhere.problem).toContain("no agent of yours")
    vi.mocked(sign).mockRejectedValueOnce(new DOMException("cancelled", "NotAllowedError"))
    await expect(run(api())).rejects.toThrow("cancelled")
    expect(loadApprovals("ann")).toBeNull()
  })
})

describe("the level in force in a home's row (#1496)", () => {
  const base = { def: "most" as const, homes: { shop: "host" as const } }
  it("takes what agents state, else the record where the home took it, else nothing", () => {
    expect(levelShown("All", "shop", { took: ["shop"] }, base)).toEqual({ text: "All", own: true })
    expect(levelShown("—", "shop", { took: ["shop"] }, base)).toEqual({ text: "Host only", own: true })
    expect(levelShown("—", "acme", { took: ["acme"] }, base)).toEqual({ text: "All but routine", own: false })
    expect(levelShown("—", "acme", { took: ["shop"] }, base)).toBeNull()
    expect(levelShown("—", "acme", null, base)).toBeNull()
  })
  it("is neither the default nor the home's own where this browser does not know", () => {
    // another browser signed: nothing held here, base.homes empty
    const unknown = { def: "all" as const, homes: {} }
    expect(levelShown("Host only", "shop", null, unknown)).toEqual({ text: "Host only", own: null })
    expect(levelShown("Host only", "shop", { took: [] }, base)).toEqual({ text: "Host only", own: null })
  })
})

describe("RT-6.52 step 1c: a home's row right after signing (#1567)", () => {
  const OLD = NOW - 50
  const states = (level: "all" | "most" | "host" | "none", iat?: number, until = NOW + 100): MyAgent =>
    agent("shop", { level, until, ...(iat === undefined ? {} : { iat }) })
  /** The row of "shop", as the page draws it from what this browser signed at NOW and what the agents state. */
  const row = (signed: Partial<SavedApprovals>, mine: readonly MyAgent[] | null | undefined, picked: Picks = NO_PICKS, now = NOW): string => {
    const last = saved({ took: ["shop"], ...signed })
    const state = boxState(last, picked, now, newerElsewhere(last, mine))
    return renderToStaticMarkup(<ApprovalsCell a={{ ...state, mine, now }} home="shop" />)
  }
  /** The row's visible text, without the column's name and the mark's tooltip. */
  const text = (html: string): string =>
    html.replace(/<title>.*?<\/title>/g, "").replace(/^.*?Signed approvals<\/span>/, "").replace(/<[^>]+>/g, "")
  const mark = (html: string): string | null => /<svg[^>]* role="img" aria-label="([^"]*)"/.exec(html)?.[1] ?? null

  it("shows the tightened level at once, and that an agent there still works with the looser one", () => {
    const html = row({ default: "all" }, [states("none", OLD)])
    expect(text(html)).toBe("All")
    expect(mark(html)).toBe("Still Off at an agent there")
    expect(html).toContain("<title>Still Off at an agent there</title>")
  })

  it("does the same for a loosened level and for an agent that knows no record yet", () => {
    const html = row({ default: "none" }, [agent("shop", { level: "all" })])
    expect(text(html)).toBe("Off")
    expect(mark(html)).toBe("Still All at an agent there")
  })

  it("keeps the mark until no agent there states an older number, and only then", () => {
    const two = [states("all", NOW), states("none", OLD)]
    expect(text(row({ default: "all" }, two))).toBe("All")
    expect(mark(row({ default: "all" }, two))).toBe("Still Off at an agent there")
    const done = row({ default: "all" }, [states("all", NOW), states("all", NOW)])
    expect(text(done)).toBe("All")
    expect(mark(done)).toBeNull()
    // no timer: long after the signing an agent that never took it over is still named
    expect(mark(row({ default: "all", until: NOW + 9000 }, [states("none", OLD, NOW + 9000)], NO_PICKS, NOW + 8000))).toBe("Still Off at an agent there")
  })

  it("names every level such agents work with, an ended one as All, and no agent of another home", () => {
    const html = row({ default: "most" }, [states("none", OLD), states("host", OLD, NOW)])
    expect(mark(html)).toBe("Still Off, All at agents there")
    expect(mark(row({ default: "all" }, [{ ...states("none", OLD), home: "acme" }]))).toBeNull()
  })

  it("starts an unsigned pick from the level the row and the box show, and keeps the mark beside it", () => {
    const html = row({ default: "all" }, [states("none", OLD)], picks("none"))
    expect(text(html)).toBe("All → Off")
    expect(mark(html)).toBe("Still Off at an agent there")
  })

  it("takes the agents' word, without a mark, where a newer record was signed elsewhere", () => {
    const html = row({ default: "all" }, [states("host", NOW + 5), states("none", OLD)])
    expect(text(html)).toBe("Off, Host only")
    expect(mark(html)).toBeNull()
  })

  it("takes the agents' word, without a mark, in a home that did not take the record", () => {
    const html = row({ default: "all", took: ["acme"], failed: ["shop"] }, [states("none", OLD)])
    expect(text(html)).toBe("Off")
    expect(mark(html)).toBeNull()
    // a pick of the level stated there already moves nothing
    expect(text(row({ default: "all", took: ["acme"] }, [states("none", OLD)], picks("none")))).toBe("Off")
  })

  it("shows the record without a mark where no agent there states a level", () => {
    for (const mine of [[agent("shop")], [], null, undefined]) {
      const html = row({ default: "host" }, mine)
      expect(text(html)).toBe("Host only")
      expect(mark(html)).toBeNull()
    }
  })

  it("takes the agents' word again once the signed record has ended", () => {
    const html = row({ default: "none", until: NOW + 10 }, [states("host", OLD)], NO_PICKS, NOW + 10)
    expect(text(html)).toBe("Host only")
    expect(mark(html)).toBeNull()
  })
})
