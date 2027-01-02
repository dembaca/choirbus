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
  /** The columns a block gives the condensed row, as written. */
  const columns = (block: string): string =>
    block.match(/\.agents__row--condensed\s*\{[^}]*\}/)![0]
      .match(/grid-template-columns:([^;]+);/)![1].trim()
  const tracks = (cols: string): string[] => cols.match(/minmax\([^)]*\)/g)!

  it("divides the list the same way in every row: no width follows a row's content", () => {
    const wide = columns(css)
    expect(wide).toBe("minmax(0, 1.8fr) minmax(0, .55fr) minmax(0, .8fr) minmax(9em, 2.5fr) minmax(0, .5fr)")
    // no "auto" and no "max-content": a longer name, another state word or an "n/a" moves nothing
    expect(wide).not.toMatch(/\bauto\b/)
    expect(wide).not.toContain("max-content")
    const [, narrow] = css.match(/@container \(max-width: \d+px\) \{([\s\S]*?)\n\}/)!
    const small = columns(narrow)
    expect(small).toBe("minmax(0, 1.9fr) minmax(0, .7fr) minmax(7em, 1.6fr) minmax(0, .6fr)")
    expect(small).not.toMatch(/\bauto\b/)
    expect(small).not.toContain("max-content")
  })

  it("leaves the free space to the task, and gives a floor to the task alone", () => {
    const wide = tracks(columns(css))
    expect(wide).toHaveLength(5)
    // every column is a share of the list …
    expect(wide.filter((t) => /fr\)$/.test(t))).toHaveLength(5)
    // … and only the task cannot fall to nothing
    expect(wide.filter((t) => !t.startsWith("minmax(0,"))).toEqual(["minmax(9em, 2.5fr)"])
  })

  it("never cuts what stands beside a name, and cuts the name's own text first", () => {
    expect(css).toMatch(/\.agents__row--condensed > \.agents__name\s*\{[^}]*min-width: 0;/)
    // a role's symbols stand in a span of their own (RowRoles), not only the crown's and the guest's
    const kept = css.match(/\.agents__row--condensed > \.agents__name > \.chip,[^}]*flex: none; \}/)![0]
    for (const mark of [".chip", ".crown", ".guest", '[role="img"]', ".led"]) expect(kept).toContain(`> ${mark}`)
    // the id beside the name takes an ellipsis, never a letter per line
    expect(css).toMatch(/\.agents__row--condensed > \.agents__name > span\.mono \{[^}]*white-space: nowrap;/)
    expect(css).toMatch(/\.agents__row--condensed > \.pill \{[^}]*white-space: nowrap;/)
  })

  it("lines today's posts up at the right edge of their column", () => {
    expect(css).toMatch(/\.agents__row--condensed \.agents__today \{[^}]*justify-content: flex-end;/)
  })

  it("gives way in a narrow list with the context bar, and keeps four columns there", () => {
    const [, narrow] = css.match(/@container \(max-width: \d+px\) \{([\s\S]*?)\n\}/)!
    expect(narrow).toContain(".agents__row--condensed > .ctx, .agents__row--condensed > .ctx__text { display: none; }")
    const small = tracks(columns(narrow))
    expect(small).toHaveLength(4)
    expect(small[2]).toBe("minmax(7em, 1.6fr)")
  })
})
