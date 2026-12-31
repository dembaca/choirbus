// RT-6.55 step 5: "Accept tasks from" of a home (`mandate`, #1383) in the dialog before a passkey is removed (#1768).
import { describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
import { endNoted, loadMandate, noteEnd, saveMandate } from "../trust/mandateStore"
import { ownSettings } from "../trust/ownSettings"
import { loads, MANDATE_NOTE_MAX, unb64u, type Json } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { forget } from "./hookTestHelper"
import {
  approvals, buttons, came, click, DAY, follow, given, html, mandate, NOW, ORIGIN, pattern, person, plan, read, removalPage, type Row, SIGN, table, words,
} from "./removalTestHelper"

removalPage(softPasskey(ORIGIN))

const day = (sec: number): string => new Date(sec * 1000).toISOString().slice(0, 10)
const OWN = "This home's coordinator", LABEL = "Accept tasks from"
const until = (iat: number, coordinator = "web"): string => `Coordinator of ${coordinator} until ${day(iat + 10 * DAY)}`
const END = { coordinator: "", note: "" }

describe("RT-6.55 step 5 the mandate that ends with a passkey (#1383, #1768)", () => {
  it("names per home the coordinator and the end date that hold now, and the home's own without the passkey", async () => {
    given.answer = came(["garden", await mandate(NOW - 9)], ["meadow", await mandate(NOW - DAY, { home: "meadow", coordinator: "ops" })],
      ["shop", await mandate(NOW - 9, { home: "shop" })])
    expect(await table()).toEqual([[LABEL, ["garden,shop", until(NOW - 9), OWN], ["meadow", until(NOW - DAY, "ops"), OWN]]])
    expect((await plan()).signs.map((a) => a.id)).toEqual(["mandate garden", "mandate meadow", "mandate shop"])
  })

  it("the newest counts, whoever signed it: a newer one by another key ends nothing, an older one does not come back", async () => {
    const mine = await mandate(NOW - 50), newer = await mandate(NOW - 9, { coordinator: "ops" }, given.laptop)
    for (const rows of [[mine, newer], [newer, mine]]) {
      given.answer = came(...rows.map((raw): Row => ["garden", raw]))
      expect(await table()).toEqual([])
    }
    given.answer = came(["garden", mine], ["garden", await mandate(NOW - 90, { coordinator: "ops" }, given.laptop)])
    expect(await table()).toEqual([[LABEL, ["garden", until(NOW - 50), OWN]]])
  })

  it("of two of one second the end counts, else the one that came first", async () => {
    const mine = await mandate(NOW - 9), end = await mandate(NOW - 9, END, given.laptop), other = await mandate(NOW - 9, { coordinator: "ops" }, given.laptop)
    const shown = async (...rows: Row[1][]) => { given.answer = came(...rows.map((raw): Row => ["garden", raw])); return table() }
    expect([await shown(mine, end), await shown(end, mine), await shown(other, mine)]).toEqual([[], [], []])
    expect(await shown(mine, other)).toEqual([[LABEL, ["garden", until(NOW - 9), OWN]]])
  })

  it.each([
    ["past its end date", { until: NOW - 1 }], ["one that ends the mandate", END],
  ])("leaves out %s, and signs none again, whatever is older", async (_why, over) => {
    given.answer = came(["garden", await mandate(NOW - 50)], ["garden", await mandate(NOW - 9, over)])
    expect((await plan()).parts).toEqual([])
    expect((await plan()).signs).toEqual([])
  })

  it("says that one only this browser knows is unsure, but not where that copy is an end or past its date", async () => {
    given.answer = came(["garden", await mandate(NOW - 50)])
    const copy = { coordinator: "ops", note: "", iat: NOW - 5, until: NOW + DAY }
    saveMandate("ann", "garden", copy)
    saveMandate("ann", "meadow", copy)
    expect((await plan()).parts).toMatchObject([{ kind: "mandate", unsure: true, rows: [], signs: [] }])
    localStorage.setItem("cb.trust.mandate.ann", "{}")
    given.answer = came()
    saveMandate("ann", "meadow", { ...copy, coordinator: "" })
    saveMandate("ann", "garden", { ...copy, until: NOW - 1 })
    expect((await plan()).parts).toEqual([])
  })

  const signAll = async (): Promise<Row[]> => {
    const sent: Row[] = [], send = given.api.trustSend
    given.api.trustSend = async (b) => { await send(b); sent.push([b.home, new TextEncoder().encode(b.envelope)]) }
    person()
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    return sent
  }

  it("signs it again with the other key: coordinator, home, note and end date stay, the end date also at the longest term", async () => {
    const iat = NOW - 3 * DAY, over = { until: iat + 30 * DAY, note: "x".repeat(MANDATE_NOTE_MAX) }, raw = await mandate(iat, over)
    given.answer = came(["garden", raw])
    await read()
    const sent = await signAll()
    const object = (r: Row[1]) => loads(unb64u((loads(r) as { object: string }).object)) as Record<string, Json>
    const { iat: at, exp: _exp, nonce: _nonce, signer_key, ...rest } = object(sent[0][1])
    const { iat: _iat0, exp: _exp0, nonce: _nonce0, signer_key: _key0, ...before } = object(raw)
    expect([sent.length, sent[0][0], rest, signer_key]).toEqual([1, "garden", before, given.laptop.credential_id])
    expect(given.order).toEqual(["gesture 1", "send garden", "remove"])
    expect(loadMandate("ann", "garden")).toEqual({ coordinator: "web", iat: at, ...over })

    const left = { ...given.keys, keys: [given.laptop], removed: [{ credential_id: given.phone.credential_id, at: NOW }] }
    const own = await ownSettings([{ home: "garden", raw }, { home: "garden", raw: sent[0][1] }], "ann", left, NOW + 60)
    expect(own.mandate.get("garden")).toMatchObject({ state: "in-force", at: 1 })
  })

  it("stands beside the tasks from another person's home, and both are signed again", async () => {
    given.answer = came(["shop", await follow(NOW - 9)], ["garden", await mandate(NOW - 9)], ["garden", await pattern(NOW - 9)], ["garden", await approvals(NOW - 9, {}, given.laptop)])
    expect((await table()).map(([label, row]) => [label, row[0]])).toEqual([[LABEL, "shop"], [LABEL, "garden"], ["Coordinator", "garden"]])
    await read()
    expect(html()).toContain("3 signatures")
    expect((await signAll()).map(([home]) => home)).toEqual(["shop", "garden", "garden"])
    expect(given.order.at(-1)).toBe("remove")
  })

  it("one whose end date passes while the dialog stands open asks for no passkey, and removes nothing", async () => {
    given.answer = came(["garden", await mandate(NOW - 9, { until: NOW + 60 })])
    await read()
    person()
    vi.spyOn(Date, "now").mockImplementation(() => (NOW + 61) * 1000)
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("Changed meanwhile") })
    expect([given.prompts, given.order]).toEqual([0, []])
  })
})

describe("RT-6.55 step 5 a mandate that the person ended here, its signed end not arrived (#1383, #1768)", () => {
  const ENDED = "You ended it in garden: not signed again."
  const calm = async (): Promise<void> => { await vi.waitFor(() => { expect(buttons().some((b) => b.props.disabled === true)).toBe(false) }, { timeout: 4000 }) }

  it("ends with the passkey and is not signed again, and the dialog says so", async () => {
    given.answer = came(["garden", await mandate(NOW - 9)], ["meadow", await mandate(NOW - 9, { home: "meadow" })])
    noteEnd("ann", "garden", NOW - 5)
    expect((await plan()).signs.map((a) => a.id)).toEqual(["mandate meadow"])
    await read()
    expect(html()).toContain(ENDED)
    expect(html()).toContain(until(NOW - 9)) // it counts until the passkey goes
    given.answer = came(["garden", await mandate(NOW - 9)])
    forget()
    noteEnd("ann", "garden", NOW - 5)
    await read()
    expect(words()).toEqual(["Cancel", "Remove only"])
  })

  it("the note speaks of no mandate given since, and of none after its 30 days", async () => {
    given.answer = came(["garden", await mandate(NOW - 9)])
    noteEnd("ann", "garden", NOW - 9 - 301) // the numbers of two browsers may be 300 s apart
    expect((await plan()).signs.map((a) => a.id)).toEqual(["mandate garden"])
    noteEnd("ann", "garden", NOW - 9 - 300)
    expect((await plan()).signs).toEqual([])
    noteEnd("ann", "garden", NOW - 30 * DAY)
    expect((await plan()).signs).toHaveLength(1)
  })

  it("an end noted between the gesture and the sending stops the sending", async () => {
    given.answer = came(["garden", await mandate(NOW - 9)])
    await read()
    person()
    const real = navigator.credentials
    vi.stubGlobal("navigator", { credentials: { get: async (o: CredentialRequestOptions) => { const got = await real.get(o); noteEnd("ann", "garden", NOW); return got } } })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("not signed (Changed meanwhile") })
    await calm()
    expect([given.order, loadMandate("ann", "garden")]).toEqual([["gesture 1"], null])
    click("Try again")
    await read()
    expect(html()).toContain(ENDED)
  })

  it.each([
    ["takes an older note away", false], ["leaves the note of an end tried during its sending", true],
  ])("a mandate signed again %s", async (_what, during) => {
    const old = await mandate(NOW - 9)
    given.answer = came(["garden", old])
    noteEnd("ann", "garden", NOW - 400)
    await read()
    person()
    const send = given.api.trustSend
    given.api.trustSend = async (b) => { await send(b); given.answer = came(["garden", old], ["garden", new TextEncoder().encode(b.envelope)]); if (during) noteEnd("ann", "garden", NOW + 60) }
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(loadMandate("ann", "garden")).toMatchObject({ coordinator: "web" })
    expect(endNoted("ann", "garden", NOW + 60)).toBe(during)
  })
})
