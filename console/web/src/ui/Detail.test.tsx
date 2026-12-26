import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import type { AgentCard } from "../api/types"
import { Detail, PostRow } from "./Detail"

function card(extra: Partial<AgentCard> = {}): AgentCard {
  return {
    name: "agent-a", displayName: "agent-a", statedName: "", nameShared: false, home: "~bus-dev", guests: [],
    state: "online", crown: false, harness: "claude-code", model: "opus", task: "", role: "member",
    for: "dion", autonomous: false, trusts: [], capabilities: [], project: "ai-agent-bus",
    branch: "main", pr: null, ctx: null, limits: null, version: "0.103.0",
    openAsks: 0, asksForOperator: 0, helloAt: null, lastPostAt: null, background: null, helloPostId: "",
    tasks: [], ...extra,
  }
}

const shown = (c: AgentCard) => renderToStaticMarkup(
  <Detail api={mockApi()} card={c} ask={null} asks={[]} onClose={() => {}} onFail={() => {}} />)

describe("the drawer's on-the-bus-since time (#367, RT-6.43)", () => {
  it("says n/a when the presence states no bus start, never a made-up time", () => {
    const html = shown(card())
    expect(html).toContain("on the bus for n/a")
    expect(html).toContain("<dt>On the bus since</dt><dd>n/a</dd>")
  })

  it("shows the stated bus start", () => {
    const html = shown(card({ helloAt: Date.now() - 3 * 3600 * 1000 }))
    expect(html).toContain("on the bus for 3 h")
    expect(html).toMatch(/<dt>On the bus since<\/dt><dd>[^<]+ · 3 h ago<\/dd>/)
  })
})

// #1464: a post keeps its formatting, through the asks' renderer.
describe("a post in a thread (#1464)", () => {
  const row = (message: string, truncated?: boolean) =>
    renderToStaticMarkup(<PostRow post={{ id: "p", rootId: null, author: "a", at: 0, message, truncated }} />)

  it("keeps lists, code blocks, tables and quotes, the bus word as its chip", () => {
    const html = row("`RESULT` · **done**\n\n- one\n\n```sh\nls *.py\n```\n| a | b |\n|---|---|\n| 1 | 2 |\n> q")
    expect(html).toContain(">RESULT</span>")
    expect(html).toContain('<div class="md thread__message"><p><strong>done</strong></p><ul>')
    expect(html).toContain("<code>ls *.py</code></pre><div class=\"md__table\"")
    expect(html).toContain("<blockquote><p>q</p></blockquote>")
    expect(html).not.toContain("truncated")
  })

  it("stays text: markup in a post is never HTML, and no image loads", () => {
    const html = row("<img src=x onerror=alert(1)> ![i](https://e.example/t.png)")
    expect(html).not.toContain("<img")
    expect(html).toContain("&lt;img src=x onerror=alert(1)&gt; ![i](https://e.example/t.png)")
  })

  const MARK = '<span class="thread__cut">truncated</span></div></li>'

  it("closes a code block the cut left open and marks the cut outside it", () => {
    expect(row("Run:\n```sh\nrm -r bui", true)).toContain("<code>rm -r bui</code></pre></div>" + MARK)
  })

  it("closes a table the cut left open and marks the cut outside it", () => {
    const html = row("| a | b |\n|---|---|\n| 1 | 2 |\n| thr", true)
    expect(html).toContain('<td>thr</td><td colSpan="1"></td></tr></tbody></table></div></div>' + MARK)
  })

  it("is linear on one very long line", () => {
    const cost = (n: number) => {
      const text = "*a ~~b **c [d](https://e.example) `f` ".repeat(n)
      let best = Infinity
      for (let i = 0; i < 3; i++) {
        const t0 = performance.now()
        row(text)
        best = Math.min(best, performance.now() - t0)
      }
      return Math.max(best, 0.5) / n
    }
    cost(500) // warm-up
    expect(cost(4_000) / cost(500)).toBeLessThan(3)
  }, 30_000)
})
