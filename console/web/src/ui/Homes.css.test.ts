import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"

const css = sourceText("ui/Homes.css")
const tsx = sourceText("ui/Homes.tsx") + sourceText("ui/TrustFollow.tsx") // her agents; the homes of other people

describe("the member's Manage page rows (#927)", () => {
  it("lays out the rows of other people's homes like her own", () => {
    expect(css).toMatch(/\.home-row__main\s*\{[^}]*padding:\s*10px 16px/)
    expect(tsx.match(/className="home-row__main"/g)?.length).toBeGreaterThan(1) // own and another's
  })

  it("styles the Add agent button in the page head like the page's other primary buttons", () => {
    expect(css).toMatch(/\.page-head \.homes-primary\s*\{[^}]*height/)
  })
})
