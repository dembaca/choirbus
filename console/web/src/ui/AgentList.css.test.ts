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

describe("AgentList.css in the condensed line (#0134 lab find)", () => {
  const css = sourceText("ui/AgentList.css")

  it("keeps a fixed order of columns, and only the task takes the free space", () => {
    expect(css).toMatch(/\.agents__row--condensed\s*\{[^}]*grid-template-columns: minmax\(0, max-content\) auto auto minmax\(0, 1fr\) auto;/)
    // the task alone is the 1fr; the name may shrink to its own text, never below nothing
    expect(css).toMatch(/\.agents__row--condensed > \.agents__name\s*\{[^}]*min-width: 0;/)
  })

  it("never cuts what stands beside a name: the marks, the words and the state keep their room", () => {
    expect(css).toMatch(/\.agents__row--condensed > \.agents__name > \.chip,[\s\S]*?flex: none;/)
    expect(css).toMatch(/\.agents__row--condensed > \.pill\s*\{[^}]*white-space: nowrap;/)
  })

  it("gives way in a narrow list with the context bar, and leaves the state word its room", () => {
    const [, narrow] = css.match(/@container \(max-width: \d+px\) \{([\s\S]*?)\n\}/)!
    expect(narrow).toContain(".agents__row--condensed { grid-template-columns: minmax(0, max-content) auto minmax(0, 1fr) auto; }")
    expect(narrow).toContain(".agents__row--condensed > .ctx, .agents__row--condensed > .ctx__text { display: none; }")
  })
})
