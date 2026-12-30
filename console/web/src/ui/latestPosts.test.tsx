import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import type { AgentCard, Ask, Post, PostInfo } from "../api/types"
import { Detail, headlineOf, threadRootOf } from "./Detail"
import { LockIcon } from "./icons"
import { Markdown, MarkdownInline } from "./markdown"
import { authorName, homeOf, postIdsOf, type PostRefs } from "./postRefs"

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

/** The refs of an answer the server gave: the posts found, the homes locked, where a click goes. */
const refsOf = (posts: PostInfo[], locked: string[] = []): PostRefs => ({
  posts: new Map(posts.map((p) => [p.id, p])),
  locked: new Set(locked),
  onOpen: () => {},
})

describe("the pieces the ids resolve from (#1624)", () => {
  it("collect the ids of several texts in order, at most sixteen", () => {
    const make = (n: number) => Array.from({ length: n }, (_v, i) => `post ${i}: n1:ai-agent-bus-dev:${i + 1}`)
    expect(postIdsOf(["one n1:ai-agent-bus-dev:42 here", "n1:ai-agent-bus-dev:42 twice, n1:ai-agent-bus-dev:43"]))
      .toEqual(["n1:ai-agent-bus-dev:42", "n1:ai-agent-bus-dev:43"])
    expect(postIdsOf(make(20)).length).toBe(16)
    expect(postIdsOf(["no id at all"])).toEqual([])
  })

  it("name an id's home and show a person's name without the hu:", () => {
    expect(homeOf("n1:harbor:7")).toBe("harbor")
    expect(homeOf("not-an-id")).toBeNull()
    expect(authorName("hu:ann~k")).toBe("ann~k")
    expect(authorName("agent-a")).toBe("agent-a")
  })
})

describe("an id in rendered Markdown (#1624)", () => {
  const at = 1765000800000                     // 12:58 on the day the clock formats it

  it("becomes the speech bubble, name and time of a post the reader may open", () => {
    const refs = refsOf([{ id: "n1:dev:3", author: "hu:robin", at }])
    const html = renderToStaticMarkup(<MarkdownInline text="see n1:dev:3 please" refs={refs} />)
    expect(html).toContain('class="md__post"')
    expect(html).toContain("robin,")
  })

  it("keeps the text's shape around a linked id: bold stays bold, a code span's own id loses its backticks", () => {
    const refs = refsOf([{ id: "n1:dev:3", author: "agent-a", at }])
    const html = renderToStaticMarkup(
      <MarkdownInline text="see `n1:dev:3` and **n1:dev:3**" refs={refs} />)
    expect(html).toContain("<strong>")
    expect((html.match(/class="md__post"/g) ?? []).length).toBe(2)   // the backticked and the bold one
    const both = renderToStaticMarkup(<MarkdownInline text="x `see n1:dev:3` y" refs={refs} />)
    expect(both).toContain("<code>")
  })

  it("never links inside a code block or a link's label (#1624)", () => {
    const refs = refsOf([{ id: "n1:dev:3", author: "agent-a", at }])
    const html = renderToStaticMarkup(
      <Markdown text={"```sh\ngit log n1:dev:3\n```"} refs={refs} />)
    expect(html).not.toContain('class="md__post"')
    const link = renderToStaticMarkup(
      <MarkdownInline text="[n1:dev:3](https://example.com/x)" refs={refs} />)
    expect(link).toContain("https://example.com/x")
    expect(link).not.toContain('class="md__post"')
  })

  it("shows the lock and ~home of a home the reader may not read, and plain text for the rest", () => {
    const refs = refsOf([], ["harbor"])
    const html = renderToStaticMarkup(
      <MarkdownInline text="n1:harbor:5 gone, n1:dev:3 left" refs={refs} />)
    expect(html).toContain("md__post--locked")
    expect(html).toContain("~harbor")
    expect(html).toContain("n1:dev:3")            // missing, locked nowhere: the plain id
    expect(html).not.toContain('class="md__post"')
  })

  it("stays plain ids without refs: nothing resolved yet, nothing guessed", () => {
    const html = renderToStaticMarkup(<MarkdownInline text="see n1:dev:3" />)
    expect(html).toContain("see n1:dev:3")
    expect(html).not.toContain("md__post")
  })
})

describe("the drawer shows the need as written until the ids resolve (#1624)", () => {
  it("renders the ids as plain text before any answer", () => {
    const html = drawer("Approve n1:ai-agent-bus-dev:42?")
    expect(html).toContain("n1:ai-agent-bus-dev:42")
    expect(html).not.toContain("md__post")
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
