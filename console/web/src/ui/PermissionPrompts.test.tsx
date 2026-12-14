import { describe, expect, it } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"
import type { PermissionPrompt } from "../api/types"
import { mockApi } from "../api/mock"
import { PermissionPrompts, openPrompts } from "./PermissionPrompts"

// RT-6.43, ADR-015's amendment "permission prompts in the console, read only": the tool permission
// prompts the bridge relayed as a DM to the operator, shown beside the asks, answered nowhere here.

const NOW = 1_700_000_000_000
const row = (over: Partial<PermissionPrompt> = {}): PermissionPrompt => ({
  agent: "agent1", name: "Agent One", home: "web-app", id: "abcde", text: "Bash: ls", cut: false,
  asked: NOW / 1000 - 120, state: "open", closed: 0, where: "answer in the DM or the terminal", ...over })

describe("the permission prompts (RT-6.43, read only)", () => {
  it("shows nothing without a prompt", () => {
    expect(renderToStaticMarkup(<PermissionPrompts prompts={[]} nowMs={NOW} />)).toBe("")
  })

  it("shows the agent, the home, the text, its age and where to answer, and has no button", () => {
    const html = renderToStaticMarkup(
      <PermissionPrompts prompts={[row(), row({ id: "abcdf", state: "answered", text: "Write: x" })]} nowMs={NOW} />)
    expect(html.match(/asks to use a tool in web-app/g)).toHaveLength(2)
    expect(html).toContain("Bash: ls")
    expect(html).toContain("2 min")
    expect(html.match(/class="asks__meta small muted">answer in the DM or the terminal/g)).toHaveLength(2)
    expect(html).toContain(">answered<")
    expect(html).not.toContain("<button")           // nothing is answered here
  })

  it("says when the text was cut and shows the text as plain text, never as markup", () => {
    const html = renderToStaticMarkup(<PermissionPrompts prompts={[row({ cut: true, text: "<b>x</b>" })]} nowMs={NOW} />)
    expect(html).toContain("cut: the whole text is in the DM")
    expect(html).toContain("&lt;b&gt;x&lt;/b&gt;")
    expect(html).not.toContain("<b>x")
  })

  it("counts only the open ones as waiting", () => {
    expect(openPrompts([row(), row({ id: "abcdf", state: "answered" }), row({ id: "abcdg", state: "expired" })])).toHaveLength(1)
  })

  it("the mock serves an open and an answered one", async () => {
    const got = await mockApi().prompts()
    expect(got.map((p) => p.state)).toEqual(["open", "answered"])
  })
})
