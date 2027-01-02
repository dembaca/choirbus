import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { mockApi } from "../api/mock"
import type { AgentCard, Ask, Post, PostInfo } from "../api/types"
import { HttpError } from "../api/http"
import { authorShown, authorTitle } from "./agents"
import { countOf } from "./Asks"
import { Decision } from "./Decision"
import { Detail, headlineOf, PostRow, threadFailureOf, threadRootOf } from "./Detail"
import { LockIcon } from "./icons"
import { Markdown, MarkdownInline, TextWithRefs } from "./markdown"
import { authorName, homeOf, postIdsOf, type PostRefs } from "./postRefs"
import { sourceText } from "../sourceText"

const css = sourceText("ui/Detail.css")

/** The padding a selector's own rule sets, wherever in the file that rule stands. */
function paddingOf(selector: string): string | undefined {
  const withoutComments = css.replace(/\/\*[\s\S]*?\*\//g, "")    // a rule's selector list may follow one
  for (const block of withoutComments.match(/[^{}]+\{[^}]*\}/g) ?? []) {
    const [selectors, body] = block.split("{")
    if (!selectors.split(",").map((one) => one.trim()).includes(selector)) continue
    const found = body.match(/padding:\s*([^;]+);/)
    if (found) return found[1].trim()
  }
  return undefined
}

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

function askWith(need: string): Ask {
  return {
    id: "a1", by: "agent-a", displayName: "agent-a", home: "dev", kind: "approval", human: "dion", need,
    at: 1, end: "open", forMe: true, mayAnswer: true, agentGone: false, threadId: "a1", answers: [], chosen: null,
  }
}

// the drawer with one ask: its need rendered by the ask block
const drawer = (need: string) => renderToStaticMarkup(
  <Detail api={mockApi()} card={null} ask={askWith(need)} asks={[]} onClose={() => {}} onFail={() => {}} />)

/** The refs of an answer the server gave: the posts found, the homes locked, where a
 * click goes, and the cards the authors' names come from. */
const refsOf = (posts: PostInfo[], locked: string[] = [], cards: AgentCard[] = []): PostRefs => ({
  posts: new Map(posts.map((p) => [p.id, p])),
  locked: new Set(locked),
  cards,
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
    const refs = refsOf([{ id: "n1:dev:3", rootId: null, author: "hu:robin", at }])
    const html = renderToStaticMarkup(<MarkdownInline text="see n1:dev:3 please" refs={refs} />)
    expect(html).toContain('class="md__post"')
    expect(html).toContain("robin,")
  })

  it("keeps the text's shape around a linked id: bold stays bold, a code span's own id loses its backticks", () => {
    const refs = refsOf([{ id: "n1:dev:3", rootId: null, author: "agent-a", at }])
    const html = renderToStaticMarkup(
      <MarkdownInline text="see `n1:dev:3` and **n1:dev:3**" refs={refs} />)
    expect(html).toContain("<strong>")
    expect((html.match(/class="md__post"/g) ?? []).length).toBe(2)   // the backticked and the bold one
    const both = renderToStaticMarkup(<MarkdownInline text="x `see n1:dev:3` y" refs={refs} />)
    expect(both).toContain("<code>")
  })

  it("never links inside a code block or a link's label (#1624)", () => {
    const refs = refsOf([{ id: "n1:dev:3", rootId: null, author: "agent-a", at }])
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

describe("the author's name of a post or a reference (#796)", () => {
  const at = 1765000800000                     // 12:58 on the day the clock formats it
  const cards: AgentCard[] = [card({ name: "avocetg3kil2h32zqhbbgo6qzqu", displayName: "avocet",
    alias: "avocet-7" })]
  const cardsOf = (extra: Partial<AgentCard>[]): AgentCard[] => extra.map((e) => card(e))

  it("shows the card's readable name, a person without the hu:, an unknown agent as the bus names it", () => {
    expect(authorShown("avocetg3kil2h32zqhbbgo6qzqu", cards)).toMatchObject({ text: "avocet-7" })
    expect(authorShown("hu:robin", cards)).toMatchObject({ text: "robin", id: "hu:robin" })
    expect(authorShown("dottrelg3kil2h32zqhbbgo6qzqu", cards)).toMatchObject(
      { text: "dottrelg3kil2h32zqhbbgo6qzqu", id: "dottrelg3kil2h32zqhbbgo6qzqu" })
    // a shared stated name is marked, and the tooltip carries the full name
    const shared = authorShown("stated", cardsOf([{ name: "stated", statedName: "impostor", nameShared: true }]))
    expect(shared).toMatchObject({ text: "impostor", shared: true, id: "stated" })
    expect(authorTitle("avocetg3kil2h32zqhbbgo6qzqu", cards)).toBe("avocetg3kil2h32zqhbbgo6qzqu")
    expect(authorTitle("stated", cardsOf([{ name: "stated", statedName: "impostor", nameShared: true }])))
      .toBe("stated · another agent states this name too: not confirmed")
    expect(authorTitle("hu:robin", cards)).toBe("hu:robin")
  })

  it("names the reference by its card, in the drawer's post row alike", () => {
    const refs = refsOf([{ id: "n1:dev:3", rootId: null, author: "avocetg3kil2h32zqhbbgo6qzqu", at }], [], cards)
    const link = renderToStaticMarkup(<MarkdownInline text="see n1:dev:3" refs={refs} />)
    expect(link).toContain("avocet-7,")
    expect(link).toContain('title="n1:dev:3 · avocetg3kil2h32zqhbbgo6qzqu"')   // the full id and the full name
    const row = renderToStaticMarkup(<PostRow post={{
      id: "n1:dev:3", rootId: null, author: "avocetg3kil2h32zqhbbgo6qzqu", at, message: "a post",
    }} cards={cards} />)
    expect(row).toContain("avocet-7")
    expect(row).toContain('title="avocetg3kil2h32zqhbbgo6qzqu"')
  })

  it("marks a person's word beside her name, never an agent's, in the row and the link alike (#796 review)", () => {
    // ADR-015 point 6: a person and an agent that calls itself the same must not look
    // alike — a small person icon, "person" for screen readers, no word shown
    const refs = refsOf([{ id: "n1:dev:3", rootId: null, author: "hu:robin", at }], [], cards)
    const link = renderToStaticMarkup(<MarkdownInline text="see n1:dev:3" refs={refs} />)
    expect(link).toContain('aria-label="person"')
    expect(link).toContain("robin,")
    const row = renderToStaticMarkup(<PostRow post={{
      id: "n1:dev:3", rootId: null, author: "hu:robin", at, message: "a post",
    }} cards={cards} />)
    expect(row).toContain('aria-label="person"')
    expect(row).toContain("robin")
    // an agent's word, even one that calls itself "robin", carries no person mark
    const agent = cardsOf([{ name: "stated", statedName: "robin" }])
    expect(renderToStaticMarkup(<PostRow post={{
      id: "n1:dev:3", rootId: null, author: "stated", at, message: "a post",
    }} cards={agent} />)).not.toContain('aria-label="person"')
  })
})

describe("what a failed read of a thread says (#796)", () => {
  it("is gone only for a 404, the lock for the member's 403, closed for a closed home, \"later\" for a 429, a retry's word for the rest", () => {
    expect(threadFailureOf(new HttpError(404, "the thread's root is not in the stream"))).toBe("gone")
    expect(threadFailureOf(new HttpError(403, "you are not a member of this home"))).toBe("locked")
    expect(threadFailureOf(new HttpError(403, "the home is closed"))).toBe("closed")
    expect(threadFailureOf(new HttpError(429, "too many reads"))).toBe("later")
    expect(threadFailureOf(new HttpError(403, "this home is halted"))).toBe("failed")
    expect(threadFailureOf(new HttpError(503, "the read did not finish"))).toBe("failed")
    expect(threadFailureOf(new Error("network gone"))).toBe("failed")
  })
})

describe("an ask's row keeps its text, only the ids become links (#1624, #796)", () => {
  const at = 1765000800000                     // 12:58 on the day the clock formats it
  const refs = refsOf([{ id: "n1:dev:3", rootId: null, author: "hu:robin", at }], ["harbor"])

  it("renders no markup of its own, and links the ids the refs hold", () => {
    const html = renderToStaticMarkup(
      <TextWithRefs text={"see *n1:dev:3* and n1:harbor:5 in `code`"} refs={refs} />)
    expect(html).toContain("*")                     // no Markdown: the row stays text
    expect(html).toContain("`code`")
    expect(html).toContain('class="md__post"')      // the id the refs hold is its link
    expect(html).toContain("robin,")
    expect(html).toContain("md__post--locked")      // the locked home's lock
  })

  it("stays plain ids without refs: nothing resolved yet, nothing guessed", () => {
    const html = renderToStaticMarkup(<TextWithRefs text={"see n1:dev:3, **as written**"} />)
    expect(html).toContain("see n1:dev:3, **as written**")
    expect(html).not.toContain("md__post")
  })

  it("names a long run of hidden spaces, so nothing pushes the row's text out of sight (#1692)", () => {
    const html = renderToStaticMarkup(
      <TextWithRefs text={"see n1:dev:3" + "\u200b".repeat(60) + "the end"} refs={refs} />)
    expect(html).toContain("60 spaces")            // the run is named, not drawn
    expect(html).toContain("the end")             // and what follows it stays in sight
    const plain = renderToStaticMarkup(<TextWithRefs text={"x" + "\u200b".repeat(60) + "y"} />)
    expect(plain).toContain("60 spaces")
  })
})

describe("the decision's wording links the ids it names, and stays plain text (#1624, #796)", () => {
  const at = 1765000800000                     // 12:58 on the day the clock formats it
  const refs = refsOf([{ id: "n1:dev:3", rootId: null, author: "hu:robin", at }])

  it("links the ids the refs hold, as the card's texts do", () => {
    const html = renderToStaticMarkup(<Decision text={"Approve n1:dev:3 now"} refs={refs} />)
    expect(html).toContain('class="md__post"')
    expect(html).toContain("robin,")
    expect(html).not.toContain("asks__rawtext")      // no fence: no "Raw" beside it
  })

  it("stays plain without refs, and a fenced block stays a box", () => {
    expect(renderToStaticMarkup(<Decision text={"Approve n1:dev:3 now"} />)).toContain("n1:dev:3")
    const boxed = renderToStaticMarkup(<Decision text={"Run:\n```sh\ngit log n1:dev:3\n```"} refs={refs} />)
    expect(boxed).not.toContain("md__post")           // never inside a code block
  })

  it("a locked id keeps its wording word for word: the lock's gap is style, not text (#1624)", () => {
    const locked = refsOf([], ["dev"])
    const html = renderToStaticMarkup(<Decision text={"Approve n1:dev:3 now"} refs={locked} />)
    expect(html).toContain("md__post--locked")        // the lock stands beside the id
    expect(html.replace(/<[^>]*>/g, "")).toBe("Approve n1:dev:3 now")
  })

  it("the link's tooltip tells a person from an agent, the wording stays the id (#1624)", () => {
    const person = renderToStaticMarkup(<Decision text={"Approve n1:dev:3 now"} refs={refs} />)
    expect(person).toContain('title="hu:robin,')      // the tooltip keeps the hu: form
    const agent = renderToStaticMarkup(<Decision text={"Approve n1:dev:3 now"}
      refs={refsOf([{ id: "n1:dev:3", rootId: null, author: "agent-a", at }], [], [card()])} />)
    expect(agent).toContain('title="agent-a,')        // the bus's own name for the agent
    expect(agent).not.toContain("hu:")                // and never a person's form
  })
})

describe("the thread button's count (#796)", () => {
  it("is no number before the unfold read one, the page's count, or what was read with a + while a page follows", () => {
    expect(countOf(undefined)).toBeUndefined()
    expect(countOf({ total: 12, others: 0, more: false })).toBe(12)
    expect(countOf({ total: 3, others: 0, more: true })).toBe("3+")     // a short page that a page follows
    expect(countOf({ total: 50, others: 0, more: true })).toBe("50+")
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

  it("gives the latest posts the same inside edge as the task, the facts and the thread", () => {
    // the panel's rows bring their own 7px between them, as the thread's posts do; what
    // was missing is the box's own edge, which the task, the facts and the thread all have
    for (const selector of [".detail__task", ".detail__facts", ".detail .thread", ".detail .latest"]) {
      expect(paddingOf(selector), selector).toBe("12px 14px")
    }
  })
})
