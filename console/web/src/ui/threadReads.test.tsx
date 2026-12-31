// The reads' hooks without a page (#796): the ids an ask's texts name resolve in
// one read made on the row's unfold, and the thread view — one for the drawer
// and the detail alike — reads its thread once, tells a failure by its kind,
// keeps the pages that came and never loads a page twice. The hooks are the
// test rig's (hooksInTest), so the view is drawn again as a page would render
// it again, with the callbacks the app's stable ones.
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest"

vi.mock("react", async (load) => ({ ...await load<object>(), ...(await import("../hooksInTest")).hooks }))

import type { ReactElement } from "react"
import type { Ask, ConsoleApi, Operator, Post, PostInfo, ThreadPage } from "../api/types"
import { HttpError, Unavailable } from "../api/http"
import { draw, fresh } from "../hooksInTest"
import { usePostRefs } from "./postRefs"
const { Detail, ThreadView } = await import("./Detail")
const { useUnfoldedCounts } = await import("./Asks")
const { MarkdownInline } = await import("./markdown")

/** Everything the microtasks have queued, flushed. */
const flushed = (): Promise<void> => new Promise((done) => setTimeout(done, 0))

const post = (id: string, rootId: string | null = null): Post =>
  ({ id, rootId, author: "hu:robin", at: 1, message: "a post" })

type Props = Record<string, unknown> & { children?: unknown }

/** The props of every element of the drawn tree that carries `cls`. */
function allOf(tree: unknown, cls: string): Props[] {
  if (Array.isArray(tree)) return tree.flatMap((one) => allOf(one, cls))
  if (tree === null || typeof tree !== "object" || !("props" in tree)) return []
  const el = tree as ReactElement<Props>
  const own = typeof el.type === "string" && String(el.props.className ?? "").split(" ").includes(cls)
    ? [el.props] : []
  return [...own, ...allOf(el.props.children, cls)]
}

/** The words an element's children write, icons left out. */
const words = (children: unknown): string =>
  (Array.isArray(children) ? children : [children]).map((c) =>
    typeof c === "string" ? c : c === null || typeof c !== "object" ? "" : words((c as Props).children)).join("").trim()

/** The thread view drawn again: its notes, its buttons and its posts. */
const notes = (tree: unknown): string[] => allOf(tree, "thread__note").map((n) => words(n.children))
const buttons = (tree: unknown): string[] => allOf(tree, "thread__more").map((b) => words(b.children))
/** How many posts the drawn tree stands — the rows are elements still, not drawn. */
function postsOf(tree: unknown): number {
  if (Array.isArray(tree)) return tree.reduce((n: number, one: unknown) => n + postsOf(one), 0)
  if (tree === null || typeof tree !== "object" || !("props" in tree)) return 0
  const el = tree as ReactElement<Props>
  const own = typeof el.type === "function" && (el.type as { name?: string }).name === "PostRow" ? 1 : 0
  return own + postsOf(el.props.children)
}

beforeEach(() => { fresh() })

describe("the ids an ask's texts name (#796): one read, made when the row unfolds", () => {
  const texts = ["see n1:dev:3", "and n1:dev:4 once more"]
  const answer = { posts: [{ id: "n1:dev:3", rootId: null, author: "hu:robin", at: 1 } as PostInfo], locked: [] }

  it("reads nothing while the row is folded, once when it unfolds, and keeps what came", async () => {
    const postInfos = vi.fn(async (_ids: string[]) => answer)
    const api = { postInfos } as unknown as ConsoleApi
    const onOpen = vi.fn()
    // folded: no read at all
    expect(draw(() => usePostRefs(api, texts, onOpen, [], false))).toBeNull()
    await flushed()
    expect(postInfos).not.toHaveBeenCalled()
    // unfolded: one read for the whole ask, the row and the card read from it
    draw(() => usePostRefs(api, texts, onOpen, [], true))
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(1)
    expect(postInfos.mock.calls[0][0]).toEqual(["n1:dev:3", "n1:dev:4"])
    const refs = draw(() => usePostRefs(api, texts, onOpen, [], true))
    expect(refs?.posts.get("n1:dev:3")?.author).toBe("hu:robin")
    // folded again, unfolded again: the same result, no second read
    expect(draw(() => usePostRefs(api, texts, onOpen, [], false))?.posts.size).toBe(1)
    draw(() => usePostRefs(api, texts, onOpen, [], true))
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(1)
  })

  it("keeps asking nothing when a read failed: the ids stay plain text", async () => {
    const postInfos = vi.fn(async () => { throw new Error("the read did not finish") })
    const api = { postInfos } as unknown as ConsoleApi
    draw(() => usePostRefs(api, texts, vi.fn(), [], true))
    await flushed()
    expect(draw(() => usePostRefs(api, texts, vi.fn(), [], true))).toBeNull()
  })

  it("tries a failed read again when the row unfolds anew, never at a render in between", async () => {
    const postInfos = vi.fn(async () => { throw new Error("the read did not finish") })
    const api = { postInfos } as unknown as ConsoleApi
    const onOpen = vi.fn()
    draw(() => usePostRefs(api, texts, onOpen, [], true))
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(1)
    // the asks are read again: the failed read is not repeated
    draw(() => usePostRefs(api, texts, onOpen, [], true))
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(1)
    // the row folds and unfolds anew: one more try
    draw(() => usePostRefs(api, texts, onOpen, [], false))
    draw(() => usePostRefs(api, texts, onOpen, [], true))
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(2)
  })

  it("tries again when the row folded while the read was under way: nothing of it is kept", async () => {
    const settle: { answer?: (a: typeof answer) => void } = {}
    const postInfos = vi.fn(() => new Promise<typeof answer>((done) => { settle.answer = done }))
    const api = { postInfos } as unknown as ConsoleApi
    const onOpen = vi.fn()
    draw(() => usePostRefs(api, texts, onOpen, [], true))
    draw(() => usePostRefs(api, texts, onOpen, [], false))     // folded mid-read: the read was wasted
    settle.answer?.(answer)
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(1)
    expect(draw(() => usePostRefs(api, texts, onOpen, [], true))).toBeNull()   // nothing of it shows
    draw(() => usePostRefs(api, texts, onOpen, [], true))      // unfolded anew: the read is made again
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(2)
  })
})

describe("the one thread view (#285, #796): read once, failures named, pages kept", () => {
  const page = (posts: Post[], next: string | null = null): ThreadPage =>
    ({ rootId: "n1:dev:3", posts, next })
  const me = { username: "dion", displayName: "Dion" } as unknown as Operator
  let onRead = vi.fn(), onFail = vi.fn()
  beforeEach(() => { fresh(); onRead = vi.fn(); onFail = vi.fn() })

  /** The thread view drawn with the same stable callbacks the app passes;
   * `again` draws it once more with the same props. */
  const drawn = (api: ConsoleApi, threadId = "n1:dev:3", askId: string | null = null,
                 operator: Operator | null = null) => {
    const view = () => draw(() => ThreadView(
      { api, threadId, cards: [], askId, operator, onRead, onFail }))
    return { tree: view(), again: view }
  }

  it("reads its thread once, marks the ask's replies by others read, and re-reads nothing", async () => {
    const thread = vi.fn(async () => page([post("n1:dev:3"), post("n1:dev:7", "n1:dev:3")]))
    const api = { thread, chatLink: vi.fn(async () => "https://chat.example/x") } as unknown as ConsoleApi
    const first = drawn(api, "n1:dev:3", "a1", me)
    await flushed()
    expect(thread).toHaveBeenCalledTimes(1)
    expect(onRead).toHaveBeenCalledWith("a1", 1)   // one reply by another person, hers does not count
    expect(onFail).not.toHaveBeenCalled()
    expect(notes(first.again())).toEqual([])       // the thread stands, no note
    // /v1/me is read again: a new operator object with the same name re-reads nothing
    drawn(api, "n1:dev:3", "a1", { ...me } as unknown as Operator).again()
    await flushed()
    expect(thread).toHaveBeenCalledTimes(1)
    expect(onRead).toHaveBeenCalledTimes(1)
  })

  it("ends a failed read in its own word, never in an endless \"loading…\", and a 503 is no page's syncing", async () => {
    const thread = vi.fn(async () => { throw new Unavailable("/v1/threads/n1:dev:3") })
    const api = { thread, chatLink: vi.fn(async () => null) } as unknown as ConsoleApi
    const view = drawn(api, "n1:dev:3", "a1", me)
    await flushed()
    expect(notes(view.again())).toEqual(["Could not read the thread now."])
    expect(buttons(view.again())).toEqual(["Try again"])  // a read that may work again
    expect(onFail).not.toHaveBeenCalled()         // a 503 of the thread: the page stays as it was
    expect(onRead).not.toHaveBeenCalled()         // no ask's count of an unread thread
  })

  it("stands the chat's link below the box, its symbol for other sites after its words", async () => {
    const api = { thread: vi.fn(async () => page([post("n1:dev:3")])),
                   chatLink: vi.fn(async () => "https://chat.example/x") } as unknown as ConsoleApi
    const view = drawn(api)
    await flushed()
    const children = (view.again() as { props: { children: unknown[] } }).props.children
    const [box, link] = children as { type: unknown; props: Props }[]
    expect(String(box.type)).toContain("section")          // the box first
    expect(String(link.type)).toContain("a")               // the chat's link below it
    expect(String(link.props.className)).toContain("thread__chat-btn")
    const words = link.props.children as unknown[]
    expect(words[0]).toContain("Open in chat")              // its words first
    expect(typeof words[1]).toBe("object")                  // and the symbol after them
  })

  it("says \"No posts\" once the thread's first page came empty, never an endless \"loading…\"", async () => {
    const api = { thread: vi.fn(async () => page([])),
                   chatLink: vi.fn(async () => null) } as unknown as ConsoleApi
    const view = drawn(api)
    await flushed()
    expect(notes(view.again())).toEqual(["No posts"])
  })

  it("asks the chat's link only once the thread's first page came (#796 review)", async () => {
    const chatLink = vi.fn(async () => "https://chat.example/x")
    const shut = { thread: vi.fn(async () => { throw new HttpError(403, "the home is closed") }),
                   chatLink } as unknown as ConsoleApi
    drawn(shut)
    await flushed()
    expect(chatLink).not.toHaveBeenCalled()      // no page came: no link asked
    const open = { thread: vi.fn(async () => page([post("n1:dev:3")])), chatLink } as unknown as ConsoleApi
    drawn(open)
    await flushed()
    expect(chatLink).toHaveBeenCalledTimes(1)
    expect(chatLink).toHaveBeenCalledWith("n1:dev:3")
  })

  it("marks the ask's replies read over all its pages when a retry behind them ends (#796 review)", async () => {
    let fail = true
    const thread = vi.fn(async (_root: string, next?: string | null) => {
      const n = next === undefined || next === null ? 1 : Number(next)
      if (n === 3 && fail) throw new Error("the read did not finish")
      return page([post(`n1:dev:${n}`, n === 1 ? null : "n1:dev:1")], n === 5 ? null : String(n + 1))
    })
    const api = { thread, chatLink: async () => null } as unknown as ConsoleApi
    const view = drawn(api, "n1:dev:1", "a1", me)
    await flushed()
    const failed = view.again()
    expect(postsOf(failed)).toBe(2)                       // the first two pages came
    expect(onRead).not.toHaveBeenCalled()                 // the batch broke before the mark
    fail = false
    const retry = allOf(failed, "thread__more").find((b) => b.children === "Try again")
    ;((retry?.onClick ?? (() => {})) as () => void)()
    await flushed()
    expect(onRead).toHaveBeenCalledWith("a1", 4)          // every reply by others, over all pages
  })

  it("says \"This home is closed\" for a closed home, and offers no Try again (#796 review)", async () => {
    const shut = { thread: vi.fn(async () => { throw new HttpError(403, "the home is closed") }),
                   chatLink: vi.fn(async () => null) } as unknown as ConsoleApi
    const view = drawn(shut, "n1:dev:3")
    await flushed()
    expect(notes(view.again())).toEqual(["This home is closed"])
    expect(buttons(view.again())).toEqual([])      // no read will work until the home opens
  })

  it("says \"Too many reads, wait a moment\" and frees its Try again after five seconds (#796 review)", async () => {
    vi.useFakeTimers()
    try {
      const thread = vi.fn(async () => { throw new HttpError(429, "too many reads") })
      const api = { thread, chatLink: async () => null } as unknown as ConsoleApi
      const view = drawn(api)
      await vi.advanceTimersByTimeAsync(0)        // the read's refusal lands
      const held = view.again()
      expect(notes(held)).toEqual(["Too many reads, wait a moment"])
      const retry = allOf(held, "thread__more").find((b) => b.children === "Try again")
      expect(retry).toBeTruthy()                  // the button stays visible
      expect(retry?.disabled).toBe(true)         // but held: the same budget is not spent again
      await vi.advanceTimersByTimeAsync(5000)     // the hold ends by itself
      expect(allOf(view.again(), "thread__more").find((b) => b.children === "Try again")?.disabled)
        .toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it("holds the More button too while a 429's seconds stand (#796 review)", async () => {
    vi.useFakeTimers()
    try {
      const thread = vi.fn(async (_root: string, next?: string | null) => {
        const n = next === undefined || next === null ? 1 : Number(next)
        if (n >= 6) throw new HttpError(429, "too many reads")  // the batch behind the first is refused
        return page([post(`n1:dev:${n}`)], String(n + 1))
      })
      const api = { thread, chatLink: async () => null } as unknown as ConsoleApi
      const view = drawn(api)
      await vi.advanceTimersByTimeAsync(0)
      const standing = view.again()
      expect(postsOf(standing)).toBe(5)                 // the first batch came
      const more = allOf(standing, "thread__more").find((b) => b.children === "More")
      ;((more?.onClick ?? (() => {})) as () => void)()   // the batch behind it: a 429
      await vi.advanceTimersByTimeAsync(0)
      const held = view.again()
      expect(notes(held)).toEqual(["Too many reads, wait a moment"])
      const both = allOf(held, "thread__more")
      expect(both.find((b) => b.children === "Try again")?.disabled).toBe(true)
      expect(both.find((b) => b.children === "More")?.disabled).toBe(true)   // held alike
      await vi.advanceTimersByTimeAsync(5000)            // the hold ends by itself
      expect(allOf(view.again(), "thread__more").find((b) => b.children === "More")?.disabled)
        .toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it("says \"In the chat\" for a Mattermost id, reading nothing and asking no link (#796 review)", async () => {
    const thread = vi.fn(async () => { throw new Error("a Mattermost id was read") })
    const chatLink = vi.fn(async () => { throw new Error("a link was asked of a Mattermost id") })
    const api = { thread, chatLink } as unknown as ConsoleApi
    const view = drawn(api, "zabc123def")           // no bus post id: the thread lives in the chat
    await flushed()
    expect(notes(view.again())).toEqual(["In the chat"])
    expect(thread).not.toHaveBeenCalled()           // the form alone says it: no read
    expect(chatLink).not.toHaveBeenCalled()         // and no link is to have
    expect(buttons(view.again())).toEqual([])       // no retry: nothing to read
    expect(onFail).not.toHaveBeenCalled()
  })

  it("tells a lock, a closed home and a gone thread in the box alone, no page notice (#796 review)", async () => {
    for (const error of [new HttpError(403, "you are not a member of this home"),
                         new HttpError(403, "the home is closed"),
                         new HttpError(404, "the thread's root is not in the stream")]) {
      const api = { thread: vi.fn(async () => { throw error }),
                   chatLink: async () => null } as unknown as ConsoleApi
      const view = drawn(api, "n1:dev:3")
      await flushed()
      expect(notes(view.again()).length).toBe(1)   // the box says it
      expect(onFail).not.toHaveBeenCalled()        // the page's notice stays empty
      expect(buttons(view.again())).toEqual([])    // and no retry is offered
    }
  })

  it("names the lock and the gone thread as the page knows them", async () => {
    const lock = { thread: vi.fn(async () => { throw new HttpError(403, "you are not a member of this home") }),
                   chatLink: async () => null } as unknown as ConsoleApi
    const locked = drawn(lock, "n1:dev:3")
    await flushed()
    expect(notes(locked.again())).toEqual(["Members of ~dev"])
    expect(buttons(locked.again())).toEqual([])      // the lock asks for no retry
    const gone = { thread: vi.fn(async () => { throw new HttpError(404, "the thread's root is not in the stream") }),
                   chatLink: async () => null } as unknown as ConsoleApi
    const vanished = drawn(gone, "n1:dev:3")
    await flushed()
    expect(notes(vanished.again())).toEqual(["No longer available"])
    expect(buttons(vanished.again())).toEqual([])    // what the stream no longer holds does not come back
  })

  it("keeps the pages that came when a later one fails, and goes on behind them", async () => {
    let fail = false
    const thread = vi.fn(async (_root: string, next?: string | null) => {
      const n = next === undefined || next === null ? 1 : Number(next)
      if (fail && n >= 6) throw new Error("the read did not finish")   // the page behind the first batch fails
      return page([post(`n1:dev:${n}`)], String(n + 1))
    })
    const api = { thread, chatLink: async () => null } as unknown as ConsoleApi
    const view = drawn(api)
    await flushed()
    const standing = view.again()
    expect(notes(standing)).toEqual([])
    expect(postsOf(standing)).toBe(5)   // the first batch: five pages
    fail = true
    const more = allOf(standing, "thread__more").find((b) => b.children === "More")
    ;((more?.onClick ?? (() => {})) as () => void)()              // the page behind the batch fails
    await flushed()
    const failed = drawn(api).again()
    expect(notes(failed)).toEqual(["Could not read the thread now."])   // the pages that came stay
    expect(postsOf(failed)).toBe(5)
    expect(onFail).toHaveBeenCalledWith("thread", expect.any(Error))
    // Try again goes on behind the pages that came
    fail = false
    const retry = allOf(failed, "thread__more").find((b) => b.children === "Try again")
    ;((retry?.onClick ?? (() => {})) as () => void)()
    await flushed()
    const done = drawn(api).again()
    expect(notes(done)).toEqual([])
    expect(postsOf(done)).toBe(10)  // the batch behind them, nothing twice
  })

  it("waits for the page it reads: a double click loads once, a late page of another thread lands nowhere", async () => {
    const give: { settle?: (page: ThreadPage) => void } = {}
    const thread = vi.fn(async (_root: string, next?: string | null) => {
      const n = next === undefined || next === null ? 1 : Number(next)
      if (n >= 6) return new Promise<ThreadPage>((done) => { give.settle = done })   // the page behind the batch waits
      return page([post(`n1:dev:${n}`)], String(n + 1))
    })
    const api = { thread, chatLink: async () => null } as unknown as ConsoleApi
    drawn(api)
    await flushed()
    expect(thread).toHaveBeenCalledTimes(5)       // the first batch: five pages
    // a double click on More: the second waits for the first
    const clickMore = () => {
      const found = allOf(drawn(api).again(), "thread__more").find((b) => b.children === "More")
      ;((found?.onClick ?? (() => {})) as () => void)()
    }
    clickMore()
    clickMore()
    expect(thread).toHaveBeenCalledTimes(6)       // the second click loaded nothing
    give.settle?.(page([post("n1:dev:6")], "7"))
    await flushed()
    expect(postsOf(drawn(api).again())).toBe(6)
    // another thread opens while its page is still being read: the late page lands nowhere
    const late: { settle?: (page: ThreadPage) => void } = {}
    const slow = { thread: vi.fn(async () => new Promise<ThreadPage>((done) => { late.settle = done })),
                   chatLink: async () => null } as unknown as ConsoleApi
    drawn(slow, "n1:dev:3")                       // its read is under way
    const quick = { thread: vi.fn(async () => page([post("n1:dev:9")], null)),
                    chatLink: async () => null } as unknown as ConsoleApi
    drawn(quick, "n1:dev:9")                     // another thread takes the page's place
    await flushed()
    late.settle?.(page([post("n1:dev:3")], null))        // the first thread's page arrives late
    await flushed()
    const now = drawn(quick, "n1:dev:9").again()
    expect(postsOf(now)).toBe(1)   // the other thread's page alone
  })
})

/** The one element in the tree whose function is named `name`, or null. */
function elementOf(tree: unknown, name: string): ReactElement<Props> | null {
  const found: ReactElement<Props>[] = allNamed(tree, name)
  return found[0] ?? null
}
function allNamed(tree: unknown, name: string): ReactElement<Props>[] {
  if (Array.isArray(tree)) return tree.flatMap((one) => allNamed(one, name))
  if (tree === null || typeof tree !== "object" || !("props" in tree)) return []
  const el = tree as ReactElement<Props>
  const own = typeof el.type === "function" && (el.type as { name?: string }).name === name
    ? [el] : []
  return [...own, ...allNamed(el.props.children, name)]
}

describe("the drawer's ask block (#796 review)", () => {
  it("looks the post numbers of its ask's need up while the ask's row stays folded on the Asks page", async () => {
    const postInfos = vi.fn(async (_ids: string[]) =>
      ({ posts: [{ id: "n1:dev:3", rootId: null, author: "hu:robin", at: 1 }], locked: [] }))
    const api = { postInfos } as unknown as ConsoleApi
    const ask: Ask = {
      id: "a1", by: "agent-a", displayName: "agent-a", home: "dev", kind: "approval", human: null,
      need: "Approve n1:dev:3 now", at: 1, end: "open", forMe: true, mayAnswer: true, agentGone: false,
      threadId: "a1", answers: [], chosen: null,
    }
    const view = () => draw(() => Detail(
      { api, card: null, ask, asks: [ask], cards: [], onClose: () => {}, onFail: () => {} }))
    const block = elementOf(view(), "AskBlock")
    expect(block).toBeTruthy()                 // the drawer shows the ask on its own
    fresh()                                    // the block's hooks start on cells of their own
    const drawn = () => draw(() => (block!.type as (p: Props) => unknown)(block!.props as Props))
    drawn()                                    // opened from the Asks page: no unfold of anything
    expect(postInfos).toHaveBeenCalledTimes(1) // the drawer asks the ids' posts anyway
    expect(postInfos.mock.calls[0][0]).toEqual(["n1:dev:3"])
    await flushed()
    const need = elementOf(drawn(), "MarkdownInline")   // and the need's id carries what came
    expect((need!.props.refs as { posts: Map<string, PostInfo> }).posts.get("n1:dev:3")?.author)
      .toBe("hu:robin")
  })
})

describe("the asks' counts of a thread (#796): read once at a row's unfold, a failed one only at the next", () => {
  const page = (posts: Post[]): ThreadPage => ({ rootId: "n1:dev:3", posts, next: null })
  const ask = (threadId: string): Ask => ({
    id: "a1", by: "agent-a", displayName: "a", home: "dev", kind: "approval", human: "dion",
    need: "Ship it?", at: 1, end: "open", forMe: true, mayAnswer: true, agentGone: false,
    threadId, answers: [], chosen: null,
  })
  const KEY = "agent-a/a1"                      // the count's key: the asking agent and the ask's id
  beforeEach(() => { fresh() })

  it("reads a row's thread once when it unfolds, never while folded", async () => {
    const thread = vi.fn(async () => page([post("n1:dev:3")]))
    const api = { thread } as unknown as ConsoleApi
    const a = ask("n1:dev:3")
    // folded: no read of the thread at all
    draw(() => useUnfoldedCounts(api, null, [a], new Set()))
    await flushed()
    expect(thread).not.toHaveBeenCalled()
    // unfolded: one read, the count kept
    const open = new Set([KEY])
    draw(() => useUnfoldedCounts(api, null, [a], open))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(1)
    expect(draw(() => useUnfoldedCounts(api, null, [a], open))).toEqual(
      { [KEY]: { total: 1, others: 0, more: false } })
    // the asks are read again and again: no second read of the thread
    draw(() => useUnfoldedCounts(api, null, [{ ...a }], open))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(1)
  })

  it("spends no read of the minute on a thread that will not come: only the next unfold tries again", async () => {
    const thread: Mock = vi.fn(async () => { throw new Error("the read did not finish") })
    const api = { thread } as unknown as ConsoleApi
    const a = ask("n1:dev:3")
    draw(() => useUnfoldedCounts(api, null, [a], new Set([KEY])))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(1)
    // the asks are read again and again: the failed read is not repeated
    draw(() => useUnfoldedCounts(api, null, [{ ...a }], new Set([KEY])))
    draw(() => useUnfoldedCounts(api, null, [{ ...a }], new Set([KEY])))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(1)
    // the row folds and unfolds anew: one more try
    draw(() => useUnfoldedCounts(api, null, [a], new Set()))
    draw(() => useUnfoldedCounts(api, null, [a], new Set([KEY])))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(2)
    // a count that came stays: folding and unfolding reads nothing again
    thread.mockImplementation(async () => page([post("n1:dev:3")]))
    draw(() => useUnfoldedCounts(api, null, [a], new Set()))
    draw(() => useUnfoldedCounts(api, null, [a], new Set([KEY])))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(3)
    draw(() => useUnfoldedCounts(api, null, [a], new Set()))
    draw(() => useUnfoldedCounts(api, null, [a], new Set([KEY])))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(3)
  })
})

describe("a reference the page resolved (#796 review)", () => {
  beforeEach(() => { fresh() })

  it("opens the thread of the post's root when it is a reply, and a click stops the row's fold", () => {
    const onOpen = vi.fn()
    const stop = vi.fn()
    const refs = {
      posts: new Map([["n1:dev:7", { id: "n1:dev:7", rootId: "n1:dev:3", author: "hu:robin", at: 1 }]]),
      locked: new Set<string>(), cards: [], onOpen,
    }
    const tree = draw(() => MarkdownInline({ text: "see n1:dev:7 please", refs }))
    const link = allOf(tree, "md__post")[0]
    ;(link.onClick as (event: { stopPropagation: () => void }) => void)({ stopPropagation: stop })
    expect(onOpen).toHaveBeenCalledWith("n1:dev:3")   // the reply opens its root's thread, not its own
    expect(stop).toHaveBeenCalled()                  // and the click does not unfold the ask's row
    // a post that heads a thread opens its own
    const own = {
      posts: new Map([["n1:dev:7", { id: "n1:dev:7", rootId: null, author: "hu:robin", at: 1 }]]),
      locked: new Set<string>(), cards: [], onOpen,
    }
    const head = draw(() => MarkdownInline({ text: "see n1:dev:7", refs: own }))
    ;(allOf(head, "md__post")[0].onClick as (event: { stopPropagation: () => void }) => void)({ stopPropagation: stop })
    expect(onOpen).toHaveBeenCalledWith("n1:dev:7")
  })
})
