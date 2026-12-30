import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import type { AgentCard, Ask, Post } from "../api/types"
import { Detail, headlineOf, needParts, threadRootOf } from "./Detail"
import { LockIcon } from "./icons"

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

function askWith(need: string): Ask {
  return {
    id: "a1", by: "agent-a", displayName: "agent-a", home: "dev", kind: "approval", human: "dion", need,
    at: 1, end: "open", forMe: true, mayAnswer: true, agentGone: false, threadId: "a1", answers: [], chosen: null,
  }
}

// the drawer with one ask: its need rendered by the ask block
const drawer = (need: string) => renderToStaticMarkup(
  <Detail api={mockApi()} card={null} ask={askWith(need)} asks={[]} onClose={() => {}} onFail={() => {}} />)

describe("the pieces of an ask's need at the post ids it names (#796)", () => {
  it("splits text and ids in order, wherever the ids stand", () => {
    expect(needParts("Look at n1:ai-agent-bus-dev:42, then n1:ai-agent-bus-dev:43"))
      .toEqual([
        { text: "Look at " },
        { id: "n1:ai-agent-bus-dev:42" },
        { text: ", then " },
        { id: "n1:ai-agent-bus-dev:43" },
      ])
  })

  it("keeps a need without ids one text, a bare id one id", () => {
    expect(needParts("nothing to open")).toEqual([{ text: "nothing to open" }])
    expect(needParts("n1:ai-agent-bus-dev:7")).toEqual([{ id: "n1:ai-agent-bus-dev:7" }])
  })

  it("leaves near-ids text: the wrong shape never becomes a link", () => {
    expect(needParts("task-123 and n1:home:0 and n1:Home:1")).toEqual([{ text: "task-123 and n1:home:0 and n1:Home:1" }])
  })
})

describe("the drawer shows the ids an ask's need names (#796)", () => {
  it("renders them as links to open, the bare id until the server names its author", () => {
    const html = drawer("Approve n1:ai-agent-bus-dev:42?")
    expect(html).toContain('class="detail__id-link mono"')
    expect(html).toContain("n1:ai-agent-bus-dev:42")
  })

  it("renders a need without ids as before, no link buttons", () => {
    expect(drawer("Approve the deploy?")).not.toContain("detail__id-link")
  })
})

describe("the latest posts' rows (#796)", () => {
  const post = (extra: Partial<Post> = {}): Post => ({
    id: "n1:ai-agent-bus-dev:5", rootId: null, author: "agent-a", at: 0, message: "", ...extra,
  })

  it("open the post's thread: its root's when it is a reply, its own when not", () => {
    expect(threadRootOf(post())).toBe("n1:ai-agent-bus-dev:5")
    expect(threadRootOf(post({ rootId: "n1:ai-agent-bus-dev:1" }))).toBe("n1:ai-agent-bus-dev:1")
  })

  it("headline: the bus word off, the first line with text", () => {
    expect(headlineOf("`TASK` · Fix the bug")).toBe("Fix the bug")
    expect(headlineOf("HELLO\nI am here")).toBe("I am here")
    expect(headlineOf("\n\nI am here")).toBe("I am here")
    expect(headlineOf("plain text, no word")).toBe("plain text, no word")
  })

  it("cuts a long first line, so a row stays a row", () => {
    const line = "x".repeat(150)
    const cut = headlineOf(line)
    expect(cut.startsWith("x".repeat(120))).toBe(true)
    expect(cut.endsWith("[…]")).toBe(true)
    expect(cut.length).toBeLessThanOrEqual(126)
  })
})

describe("the lock of a post the reader may not open (#796)", () => {
  it("is a closed padlock without a name", () => {
    const html = renderToStaticMarkup(<LockIcon />)
    expect(html).toContain("<svg")
    expect(html).not.toContain("aria-label")
  })
})
