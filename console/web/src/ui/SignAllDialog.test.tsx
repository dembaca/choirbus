import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { SignAllDialog } from "./SignAllDialog"
import type { RowState, SignRow, SignRun } from "./signRun"

const JAN = 1_800_705_600, MAR = 1_805_889_600
const act = { sign: () => {}, later: () => {} }
const row = (id: string, state: RowState, patch: Partial<SignRow["item"]> = {}): SignRow => ({
  state, item: { id, what: "Accept tasks from", lines: [{ home: id, text: "Coordinator" }], on: state === "ok",
    until: state === "ok" ? MAR : null, sign: async () => MAR, ...patch },
})
const foreign = (state: RowState): SignRow => row("foreign", state, {
  what: "Accept foreign requests from", lines: [{ home: "garden", text: "People I approve" }, { home: "recipes", text: "Nobody" }], on: true, until: JAN,
})
const html = (rows: SignRow[], patch: Partial<SignRun> = {}): string =>
  renderToStaticMarkup(<SignAllDialog run={{ rows, at: 0, login: null, ...patch }} act={act} />)

describe("the dialog after the first passkey (RT-6.64 step 8)", () => {
  it("lists a row per signature: a follow Off, the foreign requests On until their end, home by home", () => {
    const box = html([row("recipes", "open"), foreign("open")])
    for (const t of [
      'aria-label="Sign 2 settings"', ">Accept tasks from<", ">recipes<", ">Coordinator<", 'pill--offline">Off<',
      ">Accept foreign requests from<", ">garden<", ">People I approve<", 'pill--online">On<', ">until 23 Jan<",
      'aria-label="2 passkey touches"', ">Later<", ">Sign<",
    ]) expect(box).toContain(t)
    expect(box.match(/aria-label="not signed"/g)).toHaveLength(2)
    expect(box).not.toMatch(/<p[ >]/) // it explains itself
  })

  it("while it waits: the row in hand, the place, no second gesture", () => {
    const box = html([row("recipes", "now"), foreign("open")])
    expect(box).toContain('sign__row--now" aria-current="step"')
    expect(box).toContain('aria-label="waiting for your passkey"')
    expect(box).toContain(">1 of 2<")
    expect(box).toMatch(/disabled="">Waiting for your passkey…</)
  })

  it("after a cancelled one: Off, Cancelled and Continue; the signed one On with its end", () => {
    const box = html([row("recipes", "ok"), row("docs", "cancelled"), foreign("open")], { at: 1 })
    for (const t of ['aria-label="signed"', ">until 24 Mar<", ">Cancelled<", ">2 of 3<", ">Continue<", ">Later<"]) expect(box).toContain(t)
  })

  it("after a refused one: Refused with its reason as a tooltip, and Try again", () => {
    const box = html([row("recipes", "ok"), { ...row("docs", "refused"), why: "Nothing was sent (rate)." }])
    for (const t of ['title="Nothing was sent (rate)."', ">Refused<", ">1 of 2 signed<", ">Try again<"]) expect(box).toContain(t)
  })

  it("with a login that is too old: Log in again in the button's place", () => {
    const box = html([row("recipes", "ok"), foreign("open")], { at: 1, login: "/login?fresh=1" })
    expect(box).toMatch(/href="\/login\?fresh=1"[^>]*>Log in again</)
    expect(box).not.toContain(">Continue<")
  })

  it("once all are signed: Done alone", () => {
    const box = html([row("recipes", "ok"), foreign("ok")])
    expect(box).toContain("<h3>2 settings signed</h3>")
    expect(box).toContain(">Done<")
    expect(box).not.toContain(">Later<")
  })

  it("shows nothing while it is not open", () => {
    expect(renderToStaticMarkup(<SignAllDialog run={null} act={act} />)).toBe("")
  })
})
