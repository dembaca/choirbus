// The agent list's row (#311): its narrow arrangement follows the list's width, not the
// window's, since the panel and an open graph take room beside it.
import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"

describe("AgentList.css in a narrow list (#311)", () => {
  const css = sourceText("ui/AgentList.css")

  it("turns narrow by the list's width, wide enough there for a whole id", () => {
    expect(css).toMatch(/\.rows\s*\{[^}]*container-type: inline-size/)
    const [, limit, narrow] = css.match(/@container \(max-width: (\d+)px\) \{([\s\S]*?)\n\}/)!
    // wide, the first column is (list - 246 px of padding, gaps and the fourth column) / 3:
    // 26 characters of 12 px mono are 188 px
    expect((Number(limit) - 246) / 3).toBeGreaterThanOrEqual(188)
    expect(narrow).toContain("grid-template-columns: minmax(0, 1fr) auto;")
    expect(css).not.toContain("@media (max-width: 700px)")
  })

  it("never lets an id run into the next column", () => {
    expect(css).toMatch(/\.agents__name > span\.mono\s*\{[^}]*min-width: 0;[^}]*overflow-wrap: anywhere;/)
  })
})

describe("AgentList.css in the condensed line", () => {
  const css = sourceText("ui/AgentList.css")
  /** One container step of the file, from its header to its closing line. */
  const step = (limit: number, last = false): string => {
    const at = last ? css.lastIndexOf(`@container (max-width: ${limit}px)`)
      : css.indexOf(`@container (max-width: ${limit}px)`)
    return css.slice(at, css.indexOf("\n}", at))
  }
  const columns = (text: string): string =>
    text.match(/\.agents__row--condensed\s*\{[^}]*\}/)![0]
      .match(/grid-template-columns:([^;]+);/)![1].trim()
  const tracks = (cols: string): string[] => cols.match(/minmax\([^)]*\)/g)!

  it("gives each column the width its words need, and the task what is left", () => {
    const wide = columns(css)
    // name 20 rem, state word 10 rem, context 6.5 rem, task at least 9 rem, today 5 rem
    expect(wide).toBe("20rem 10rem 6.5rem minmax(9rem, 1fr) 5rem")
    // no "auto" and no "max-content": a longer name, another state word or an "–" moves nothing
    expect(wide).not.toMatch(/\bauto\b/)
    expect(wide).not.toContain("max-content")
    // the task alone takes the rest, and it alone has a floor
    expect(tracks(wide)).toEqual(["minmax(9rem, 1fr)"])
    expect((wide.match(/fr\b/g) ?? []).length).toBe(1)
  })

  it("gives way by those widths: today below 1000 px, the context below 840, two lines below 680", () => {
    const wide = step(1000)
    expect(columns(wide)).toBe("20rem 10rem 6.5rem minmax(9rem, 1fr)")
    expect(wide).toContain(".agents__row--condensed .agents__today { display: none; }")
    const mid = step(840, true)
    expect(columns(mid)).toBe("20rem 10rem minmax(9rem, 1fr)")
    expect(mid).toContain(".agents__row--condensed > .ctx, .agents__row--condensed > .ctx__text { display: none; }")
    const tight = step(680)
    expect(columns(tight)).toBe("minmax(0, 1fr) auto")
    // the task takes the second line, so the name keeps the width of its eight characters
    expect(tight).toContain(".agents__row--condensed > .agents__task-text { grid-column: 1 / -1; grid-row: 2; }")
    expect(tight).toContain(".agents__row--condensed > .agents__name { grid-column: 1; grid-row: 1; }")
  })

  it("never cuts what stands beside a name, and cuts the name's own text first", () => {
    expect(css).toMatch(/\.agents__row--condensed > \.agents__name\s*\{[^}]*min-width: 0;/)
    // a role's symbols stand in a span of their own (RowRoles), not only the crown's and the guest's
    const kept = css.match(/\.agents__row--condensed > \.agents__name > \.chip,[^}]*flex: none; \}/)![0]
    for (const mark of [".chip", ".crown", ".guest", '[role="img"]', ".led"]) expect(kept).toContain(`> ${mark}`)
  })

  it("keeps the state word to the start of its column, and cuts it rather than the task", () => {
    const pill = css.match(/\.agents__row--condensed > \.pill \{[^}]*\}/)![0]
    expect(pill).toContain("justify-self: start;")
    expect(pill).toContain("white-space: nowrap;")
    expect(pill).toContain("text-overflow: ellipsis;")
  })

  it("lines today's posts up at the right edge of their column", () => {
    const today = css.match(/\.agents__row--condensed \.agents__today \{[^}]*\}/)![0]
    expect(today).toContain("flex-direction: row;")
    expect(today).toContain("justify-content: flex-end;")
  })
})
