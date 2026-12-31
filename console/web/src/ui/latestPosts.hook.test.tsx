// #796, the review's point 12: switching the agent resets the thread a click opened,
// or the old thread stands under the new agent. The hooks are the test rig's
// (hooksInTest), so the drawer is drawn again as a page would render it again.
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { ReactElement } from "react"
import { mockApi } from "../api/mock"
import { HttpError, Unavailable } from "../api/http"
import type { AgentCard, ConsoleApi, LatestAnswer, Post } from "../api/types"
import { draw, fresh } from "../hooksInTest"

vi.mock("react", async (load) => ({ ...await load<object>(), ...(await import("../hooksInTest")).hooks }))
const { Detail, LatestPosts } = await import("./Detail")

const card = (name: string): AgentCard => ({
  name, displayName: name, statedName: "", nameShared: false, home: "~bus-dev", guests: [],
  state: "online", crown: false, harness: "claude-code", model: "opus", task: "", role: "member",
  for: "dion", autonomous: false, trusts: [], capabilities: [], project: "ai-agent-bus",
  branch: "main", pr: null, ctx: null, limits: null, version: "0.103.0",
  openAsks: 0, asksForOperator: 0, helloAt: null, lastPostAt: null, background: null, helloPostId: "",
} as AgentCard)

type Props = Record<string, unknown>
/** The props of the first element in the drawn tree whose type carries `name`; the
 * tree is not drawn below it — the rig draws one component at a time. */
function propsOf(tree: unknown, name: string): Props | null {
  if (Array.isArray(tree)) return tree.reduce<Props | null>((got, one) => got ?? propsOf(one, name), null)
  if (tree === null || typeof tree !== "object" || !("props" in tree)) return null
  const el = tree as ReactElement<Props>
  const named = typeof el.type === "function" && (el.type as { name?: string }).name === name
  return named ? el.props : propsOf(el.props.children, name)
}

const drawer = (of: AgentCard) => draw(() => Detail({
  api: mockApi(), card: of, ask: null, asks: [], onClose: () => {}, onFail: () => {},
}))

beforeEach(() => { fresh() })

/** The props of every element of the drawn tree that carries `cls`. */
function allOf(tree: unknown, cls: string): Props[] {
  if (Array.isArray(tree)) return tree.flatMap((one) => allOf(one, cls))
  if (tree === null || typeof tree !== "object" || !("props" in tree)) return []
  const el = tree as { props: Props }
  const own = typeof el.props.className === "string" && el.props.className.split(" ").includes(cls)
    ? [el.props] : []
  return [...own, ...allOf(el.props.children, cls)]
}

/** Everything the microtasks have queued, flushed. */
const flushed = (): Promise<void> => new Promise((done) => setTimeout(done, 0))

describe("the drawer's opened thread (#796)", () => {
  it("stands the back arrow under the kicker's line, above the thread's box (#796 review)", () => {
    // an agent's id in the bus's form, none of the bus's own
    const a = card("avocetg3kil2h32zqhbbgo6qzqu")
    const words = (tree: unknown): string =>
      (Array.isArray(tree) ? tree : [tree]).map((c) =>
        typeof c === "string" ? c : c === null || typeof c !== "object" ? ""
          : words((c as { props?: Props }).props?.children)).join("")
    const list = propsOf(drawer(a), "LatestPosts")
    ;(list?.onOpen as (threadId: string) => void)("n1:dev:3")
    const opened = drawer(a) as { props: { children: { props: Props; type: unknown }[] } }
    const row = opened.props.children
    expect(words(row[0].props.children)).toContain(`Agent · for ${a.for}`)   // the line above
    expect(String(row[0].props.className)).toContain("detail__kicker")
    expect(String(row[1].props.className)).toContain("thread__back")      // the arrow under it
    expect(row[1].props.title).toBe(a.name)                               // the full name
    expect((row[2].type as { name?: string }).name).toBe("ThreadView")   // the box below
  })

  it("keeps the opened thread while the agent stays, and resets it on a switch", () => {
    const a = card("agent-a"), b = card("agent-b")
    const list = propsOf(drawer(a), "LatestPosts")
    expect(list).not.toBeNull()
    const open = list?.onOpen as (threadId: string) => void
    open("n1:dev:3")                              // a click on a row: the thread opens
    let view = propsOf(drawer(a), "ThreadView")
    expect(view?.threadId).toBe("n1:dev:3")        // same agent: the thread stays open
    drawer(b)                                     // another agent: the reset effect runs
    view = propsOf(drawer(b), "ThreadView")
    expect(view).toBeNull()                        // the old thread does not stand under it
    expect(propsOf(drawer(b), "LatestPosts")).not.toBeNull()
  })
})

describe("the latest posts of an agent's drawer (#796 review)", () => {
  const posts = (n: number, rootId: string | null = null): Post[] =>
    Array.from({ length: n }, (_v, i) => ({
      id: `n1:bus-dev:${i + 1}`, rootId, author: "agent-a", at: i + 1,
      message: `post ${i + 1} of ${n}`,
    }))                                       // the server sends them newest last
  const a = card("agent-a")

  it("shows the newest post first, whatever order the read ends in", async () => {
    const api = { latest: vi.fn(async () => ({ posts: posts(3), beginning: true })) } as unknown as ConsoleApi
    const onOpen = vi.fn(), onFail = vi.fn()
    const view = () => draw(() => LatestPosts({ api, card: a, onOpen, onFail }))
    view()
    await flushed()
    const rows = allOf(view(), "latest__row")
    expect(rows.length).toBe(3)
    for (const row of rows) (row.onClick as () => void)()
    expect(onOpen.mock.calls.map(([id]) => id)).toEqual(
      ["n1:bus-dev:3", "n1:bus-dev:2", "n1:bus-dev:1"])   // the newest stands above
  })

  it("says \"loading…\" while the list is on its way, as the thread does (#796 review)", async () => {
    const api = { latest: vi.fn(() => new Promise<LatestAnswer>(() => {})) } as unknown as ConsoleApi
    const view = () => draw(() => LatestPosts({ api, card: a, onOpen: vi.fn(), onFail: vi.fn() }))
    const pending = view()
    expect(allOf(pending, "latest__note").map((n) => String(n.children)).join(" "))
      .toContain("loading…")                     // the panel is not empty while it loads
  })

  it("says a short word with a Try again when the read failed, never an empty box", async () => {
    const failing = vi.fn(async () => { throw new Error("too many reads") })
    const api = { latest: failing } as unknown as ConsoleApi
    const onOpen = vi.fn(), onFail = vi.fn()
    const view = () => draw(() => LatestPosts({ api, card: a, onOpen, onFail }))
    view()
    await flushed()
    const failed = view()
    const note = allOf(failed, "latest__note").map((n) => String(n.children))
    expect(note.join(" ")).toContain("did not come")        // a word, not an empty box
    expect(onFail).toHaveBeenCalledWith("latest posts", expect.any(Error))
    const again = allOf(failed, "linkish").find((b) => b.children === "Try again")
    ;((again?.onClick ?? (() => {})) as () => void)()
    view()                                                  // the page renders: the read is made anew
    await flushed()
    expect(failing).toHaveBeenCalledTimes(2)               // the button reads the list anew
  })

  it("says \"This home is closed\" without a Try again, and a 503 stays the box's own word (#796 review)", async () => {
    // an agent's id in the bus's form, none of the bus's own
    const avocet = card("avocetg3kil2h32zqhbbgo6qzqu")
    const closed = vi.fn(async () => { throw new HttpError(403, "the home is closed") })
    const api = { latest: closed } as unknown as ConsoleApi
    const onOpen = vi.fn(), onFail = vi.fn()
    const view = () => draw(() => LatestPosts({ api, card: avocet, onOpen, onFail }))
    view()
    await flushed()
    const shut = view()
    expect(allOf(shut, "latest__note").map((n) => String(n.children)).join(" "))
      .toContain("This home is closed")
    expect(allOf(shut, "linkish")).toEqual([])          // no Try again: no read will work
    expect(onFail).not.toHaveBeenCalled()
    // a 503 keeps the box's own word: the page does not go to "syncing" for it
    const down = { latest: vi.fn(async () => { throw new Unavailable("/v1/latest/~bus-dev/x") }) } as unknown as ConsoleApi
    const seen = () => draw(() => LatestPosts({ api: down, card: avocet, onOpen, onFail }))
    seen()
    await flushed()
    const failed = seen()
    expect(allOf(failed, "latest__note").map((n) => String(n.children)).join(" "))
      .toContain("did not come")
    expect(allOf(failed, "linkish").find((b) => b.children === "Try again")).toBeTruthy()
    expect(onFail).not.toHaveBeenCalled()
  })

  it("says \"Too many reads, wait a moment\" and frees its Try again after five seconds", async () => {
    vi.useFakeTimers()
    try {
      const later = vi.fn(async () => { throw new HttpError(429, "too many requests") })
      const api = { latest: later } as unknown as ConsoleApi
      const view = () => draw(() => LatestPosts({ api, card: a, onOpen: vi.fn(), onFail: vi.fn() }))
      view()
      await vi.advanceTimersByTimeAsync(0)      // the read's refusal lands
      const held = view()
      expect(allOf(held, "latest__note").map((n) => String(n.children)).join(" "))
        .toContain("Too many reads, wait a moment")
      const again = allOf(held, "linkish").find((b) => b.children === "Try again")
      expect(again).toBeTruthy()                 // the button stays visible
      expect(again?.disabled).toBe(true)        // but held: the same budget is not spent again
      await vi.advanceTimersByTimeAsync(5000)   // the hold ends by itself
      expect(allOf(view(), "linkish").find((b) => b.children === "Try again")?.disabled)
        .toBeFalsy()
    } finally {
      vi.useRealTimers()
    }
  })

  it("says a short list may be missing older posts when the window began past the stream's start (#796 review)", async () => {
    // reactions share the agent's subject and are dropped after the read: a window
    // short of ten posts that began past the stream's first message may be missing
    // older ones, and the list says so instead of looking complete
    const a = card("agent-a")
    const posts = (n: number): Post[] =>
      Array.from({ length: n }, (_v, i) => ({ id: `n1:bus-dev:${i + 1}`, rootId: null, author: "agent-a", at: i + 1,
        message: `post ${i + 1} of ${n}` }))
    const notes = async (beginning: boolean): Promise<string> => {
      const api = { latest: vi.fn(async () => ({ posts: posts(3), beginning })) } as unknown as ConsoleApi
      const view = () => draw(() => LatestPosts({ api, card: a, onOpen: vi.fn(), onFail: vi.fn() }))
      view()
      await flushed()
      return allOf(view(), "latest__note").map((n) => String(n.children)).join(" ")
    }
    expect(await notes(false)).toContain("older posts were not read")   // short of ten, not at the start
    expect(await notes(true)).not.toContain("older posts were not read")
  })

  it("keys the latest list by agent and home, so a switch never shows the old agent's posts", () => {
    /** The LatestPosts element of the drawn drawer: the rig draws one component at a
     * time, so the element itself carries the key. */
    const keyed = (of: AgentCard): string | null => {
      const found: (string | null)[] = []
      const walk = (tree: unknown): void => {
        if (Array.isArray(tree)) { tree.forEach(walk); return }
        if (tree === null || typeof tree !== "object" || !("type" in tree)) return
        const el = tree as { type: unknown; key?: string | null; props?: Props }
        if (typeof el.type === "function" && (el.type as { name?: string }).name === "LatestPosts") {
          found.push(el.key ?? null)
          return
        }
        walk(el.props?.children)
      }
      walk(drawer(of))
      expect(found).toHaveLength(1)
      return found[0]
    }
    expect(keyed(card("agent-a"))).toBe("agent-a/~bus-dev")
    expect(keyed(card("agent-b"))).toBe("agent-b/~bus-dev")   // another agent: the list is remounted and read anew
  })
})
