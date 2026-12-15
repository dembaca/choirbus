import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"

const css = sourceText("ui/Homes.css")
const tsx = sourceText("ui/Homes.tsx") + sourceText("ui/TrustFollow.tsx") // her agents; the homes of other people

describe("the member's Manage page rows (#927)", () => {
  it("gives the rows of the homes she belongs to and of her agents padding, a separator and a gap", () => {
    const row = /\.homes-row\s*\{([^}]*)\}/.exec(css)?.[1] ?? ""
    expect(row).toMatch(/padding:\s*10px 16px/)
    expect(row).toMatch(/border-top:\s*1px solid var\(--line\)/)
    expect(css).toMatch(/\.homes-row__name\s*\{[^}]*overflow-wrap:\s*anywhere/)
    expect(css).toMatch(/\.homes-row__meta\s*\{[^}]*gap:/)
    expect(tsx.match(/className="homes-row__meta"/g)).toHaveLength(2)
  })

  it("styles the Add agent button in the page head like the page's other primary buttons", () => {
    expect(css).toMatch(/\.page-head \.homes-primary\s*\{[^}]*height/)
  })
})
