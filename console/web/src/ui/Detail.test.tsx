import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import type { AgentCard, Ask } from "../api/types"
import { Detail, PostRow } from "./Detail"

function card(extra: Partial<AgentCard> = {}): AgentCard {
  return {
    name: "agent-a", displayName: "agent-a", statedName: "", nameShared: false, home: "~bus-dev", guests: [],
    state: "online", crown: false, harness: "claude-code", model: "opus", task: "", role: "member",
    for: "dion", autonomous: false, trusts: [], capabilities: [], project: "ai-agent-bus",
    branch: "main", pr: null, ctx: null, limits: null, version: "0.103.0",
    openAsks: 0, asksForOperator: 0, helloAt: null, lastPostAt: null, background: null, helloPostId: "",
    ...extra,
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

describe("the drawer's posts (#1644, RT-6.43 step 17)", () => {
  it("shows the number and the curve the card states, nothing without one", () => {
    const html = shown(card({ ownOrTrusted: true, posts24h: 37, postCurve: Array<number>(12).fill(2) }))
    expect(html).toContain("<b>37</b> today")
    expect(html).toContain('aria-label="posts in the last hour"')
    expect(shown(card({ ownOrTrusted: true, posts24h: null }))).not.toContain("posts today")
  })
})

describe("an expired ask in the drawer (#1820)", () => {
  const late: Ask = {
    id: "a3", by: "agent-a", displayName: "agent-a", home: "dev", kind: "approval", human: "dion", need: "Too late?",
    at: 1, end: "expired", forMe: true, mayAnswer: true, agentGone: false, threadId: "a3", answers: [], chosen: null,
  }
  const drawer = (c: AgentCard | null, ask: Ask | null, asks: Ask[]) => renderToStaticMarkup(
    <Detail api={mockApi()} card={c} ask={ask} asks={asks} onClose={() => {}} onFail={() => {}} />)

  it("is none of the agent's open asks and waits on nobody", () => {
    const html = drawer(card(), null, [late])
    expect(html).not.toContain("Its open asks")
    expect(html).not.toContain("Waiting on you")
    expect(html).not.toContain("for you")
    expect(drawer(card(), null, [{ ...late, end: "open" }])).toContain('aria-label="Waiting on you"')
  })

  it("opened alone says it expired, without a mark whose it is", () => {
    const html = drawer(null, { ...late, agentGone: true }, [late])
    expect(html).toContain(">Expired ask</h2>")
    expect(html).toContain(">away</span>")
    for (const gone of ["Waiting on you", "for you", "may answer", "Answer it in"]) expect(html).not.toContain(gone)
  })
})

// #311: the drawer's chip follows the row's — "for you" only while the ask waits on you.
describe("an ask this login sent an answer to, in the drawer (#311)", () => {
  const open: Ask = {
    id: "a5", by: "agent-a", displayName: "agent-a", home: "dev", kind: "approval", human: "dion",
    need: "Ship it?", at: 1, end: "open", forMe: true, mayAnswer: true, agentGone: false,
    threadId: "a5", answers: [], chosen: null,
  }
  const drawer = (ask: Ask) => renderToStaticMarkup(
    <Detail api={mockApi()} card={card()} ask={ask} asks={[ask]} onClose={() => {}} onFail={() => {}} />)

  it("says \"sent\" without \"for you\", as its row on the Asks page does", () => {
    expect(drawer(open)).toContain("for you")            // open: it still waits on you
    const sent = drawer({ ...open, sent: "go" as const })
    expect(sent).toContain(">sent</span>")
    expect(sent).not.toContain("for you")                // the answer went out; nobody is asked
    expect(sent).not.toContain("may answer")             // and it is still the ask's own, not another's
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
    expect(html).toContain('<code><span class="wrap-start"></span>ls <span class="wrap-word">*.py</span></code></pre><div class="md__table"')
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
    expect(row("Run:\n```sh\nrm -r bui", true)).toContain(
      '<code><span class="wrap-start"></span>rm <span class="wrap-word">-r</span> bui</code></pre></div>' + MARK)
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

describe("the drawer's machine (#1623)", () => {
  it("says n/a when the record states no machine, never a made-up one", () => {
    const html = shown(card({ machine: null }))
    expect(html).toContain("<dt>Runs on</dt><dd>n/a</dd>")
  })

  it("leaves the line out where the viewer may not see the machine", () => {
    expect(shown(card())).not.toContain("Runs on")
  })

  it("shows the machine the record states, and its cluster's namespace", () => {
    expect(shown(card({ machine: "dion-mbp" }))).toContain("<dt>Runs on</dt><dd>dion-mbp</dd>")
    expect(shown(card({ machine: "Kubernetes · agents" }))).toContain(
      '<dt>Runs on</dt><dd>Kubernetes · agents</dd>')
  })
})
