import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"
import { SignAllDialog } from "./SignAllDialog"
import type { RowState, SignRow, SignRun } from "./signRun"
import type { Note } from "./useApprovals"

const JAN = 1_800_705_600, MAR = 1_805_889_600
const act = { sign: () => {}, later: () => {} }
const row = (id: string, state: RowState, patch: Partial<SignRow["item"]> = {}): SignRow => ({
  state, item: { id, seen: id, what: "Accept tasks from", lines: [{ home: id, text: "Coordinator" }], on: state === "ok",
    until: state === "ok" ? MAR : null, sign: async () => MAR, ...patch },
})
const foreign = (state: RowState): SignRow => row("foreign", state, {
  what: "Accept foreign requests from", lines: [{ home: "garden", text: "People I approve" }, { home: "recipes", text: "Nobody" }], on: true, until: JAN,
})
const html = (rows: SignRow[], patch: Partial<SignRun> = {}, shown: { busy?: boolean; note?: Note } = {}): string =>
  renderToStaticMarkup(<SignAllDialog run={{ rows, at: 0, stale: false, ...patch }} act={act} busy={shown.busy ?? false} note={shown.note ?? null} />)

describe("the dialog after the first passkey (RT-6.64 step 8)", () => {
  it("gives a home's name the row's width and breaks it within a word only where it must", () => {
    const box = html([foreign("open")])
    // the lines are the row's own child, across the name's and the state's columns
    expect(box).toMatch(/<\/div><ul class="foreign-after">/)
    const css = sourceText("ui/Homes.css")
    expect(css).toMatch(/\.sign__row \.foreign-after \{ grid-column: 2 \/ -1;/)
    expect(css).toMatch(/\.sign__row \.foreign-after__home \{[^}]*max-width: 100%;[^}]*overflow-wrap: break-word;/)
  })

  it("starts what each home says in one column across the rows, below the name where the window is narrow", () => {
    expect(html([row("recipes", "open"), foreign("open")])).toContain('<ul class="sign__list sign__list--cols">')
    const css = sourceText("ui/Homes.css")
    expect(css).toMatch(/\.sign__list--cols \{ display: grid; grid-template-columns: 28px fit-content\(45%\) minmax\(0, 1fr\) auto;/)
    expect(css).toMatch(/\.sign__list--cols \.sign__row \{ grid-column: 1 \/ -1; grid-template-columns: subgrid; \}/)
    expect(css).toMatch(/\.sign__list--cols \.foreign-after li \{ display: grid; grid-template-columns: subgrid; \}/)
    expect(css).toMatch(/@media \(max-width: 420px\) \{ \.sign__list--cols [^{]*\.sign__says \{ grid-column: 1 \/ -1; \}/)
  })

  it("says a stopped row's reason itself, not only in a tooltip (#1910)", () => {
    const said = "No answer: it may have been sent."
    // the row stayed open where the send got no answer: its own words stand beside "not signed"
    const box = html([{ ...row("recipes", "open"), why: said }, foreign("ok")])
    expect(box).toContain(`<span class="chip chip--danger">${said}</span>`)
    expect(box).not.toContain(`title="${said}"`)
  })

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

  it("shows each thing a follow says on a line of its own beside the home, as plain text", () => {
    const box = html([row("recipes", "open", { lines: [{ home: "recipes", text: "Coordinator: <b>Erin</b>", more: ["Sandboxed only: no", "Hosts: mac1"] }] })])
    expect(box).toContain('<span class="foreign-after__home">recipes</span><div class="sign__says">'
      + "<div>Coordinator: &lt;b&gt;Erin&lt;/b&gt;</div><div>Sandboxed only: no</div><div>Hosts: mac1</div></div>")
  })

  it("while it waits: the row in hand, the place, no second gesture", () => {
    const box = html([row("recipes", "now"), foreign("open")], {}, { busy: true })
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

  it("a row that was read anew says Changed until its own click", () => {
    const box = html([row("recipes", "ok"), { ...foreign("open"), changed: true }], { at: 1 })
    for (const t of [">Changed<", ">2 of 2<", ">Continue<"]) expect(box).toContain(t)
  })

  it("with a login that ran out: the button Sign in again, no link away and no explaining text", () => {
    const box = html([row("recipes", "ok"), foreign("open")], { at: 1, stale: true })
    expect(box).toMatch(/<button type="button" class="homes-primary">Sign in again<\/button>/)
    expect(box).not.toMatch(/>Continue<|<a |<p[ >]/)
  })

  it("while the pop-up is open: no second click; the note where none came, with the plain fresh login if it was blocked", () => {
    expect(html([foreign("open")], {}, { busy: true })).toMatch(/disabled="">Sign</)
    const box = html([foreign("open")], {}, { note: { text: "Sign-in pop-up blocked.", login: "/login?fresh=1" } })
    expect(box).toContain('Sign-in pop-up blocked. <a href="/login?fresh=1">Sign in again</a>')
    expect(box).toMatch(/class="homes-primary">Sign</)
  })

  it("once all are signed: Done alone", () => {
    const box = html([row("recipes", "ok"), foreign("ok")])
    expect(box).toContain("<h3>2 settings signed</h3>")
    expect(box).toContain(">Done<")
    expect(box).not.toContain(">Later<")
  })

  it("shows nothing while it is not open", () => {
    expect(renderToStaticMarkup(<SignAllDialog run={null} act={act} busy={false} note={null} />)).toBe("")
  })
})
