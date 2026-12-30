import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { stateLabel } from "./agents"
import { PrChip } from "./PrChip"

describe("the pull request beside the branch (#201)", () => {
  it("is a link to the server's GitHub address", () => {
    const html = renderToStaticMarkup(<PrChip pr={{ number: 48, url: "https://github.com/acme/atlas/pull/48" }} />)
    expect(html).toContain('href="https://github.com/acme/atlas/pull/48"')
    expect(html).toContain('rel="noopener noreferrer"')
    expect(html).toContain("#48")
  })

  it.each([null, "javascript:alert(1)", "https://example.com/acme/atlas/pull/48",
    "https://github.com.example.com/a/b/pull/1", "https://github.com/a/b/pull/1?x=1",
    "https://github.com/a/../pull/1", "https://github.com/a/./pull/1"])(
    "is text only for %s", (url) => {
      expect(renderToStaticMarkup(<PrChip pr={{ number: 48, url }} />)).toBe('<span class="chip chip--pr">#48</span>')
    })
})

describe("an agent that does not take up what waits (#201)", () => {
  it("says for how long", () => {
    expect(stateLabel({ state: "silent", untakenSince: Date.now() - 12 * 60_000 })).toBe("no response · 12 min")
  })

  it("says no time it does not know, and leaves other states alone", () => {
    expect(stateLabel({ state: "silent" })).toBe("no response")
    expect(stateLabel({ state: "offline", untakenSince: 1 })).toBe("offline")
  })
})
