import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"

const css = sourceText("ui/Detail.css")
const tsx = sourceText("ui/Detail.tsx")

describe("the agent drawer's task table at 390 px (#283)", () => {
  it("scrolls inside its container, not the page", () => {
    expect(css).toMatch(/\.detail__rows-wrap\s*\{[^}]*overflow-x:\s*auto/)
    expect(tsx).toMatch(/<div className="detail__rows-wrap">\s*<table className="detail__rows">/)
  })
})

describe("the thread and the latest posts follow the approved picture (#796 review)", () => {
  it("draws a line between the latest rows: only the first row loses its top one", () => {
    expect(css).toMatch(/\.latest__posts li:first-child \.latest__row\s*\{ border-top: 0; \}/)
    expect(css).not.toMatch(/\.latest__row:first-child/)
  })

  it("carries the chat button's symbol for other sites after its words", () => {
    expect(css).toMatch(/\.thread__chat-btn svg\s*\{[^}]*margin-left: 6px/)
  })
})
