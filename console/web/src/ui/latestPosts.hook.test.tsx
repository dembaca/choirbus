// #796, the review's point 12: switching the agent resets the thread a click opened,
// or the old thread stands under the new agent. The hooks are the test rig's
// (hooksInTest), so the drawer is drawn again as a page would render it again.
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { ReactElement } from "react"
import { mockApi } from "../api/mock"
import type { AgentCard, ConsoleApi, Post } from "../api/types"
import { draw, fresh } from "../hooksInTest"

vi.mock("react", async (load) => ({ ...await load<object>(), ...(await import("../hooksInTest")).hooks }))
const { Detail, LatestPosts } = await import("./Detail")

const card = (name: string): AgentCard => ({
  name, displayName: name, statedName: "", nameShared: false, home: "~bus-dev", guests: [],
  state: "online", crown: false, harness: "claude-code", model: "opus", task: "", role: "member",
  for: "dion", autonomous: false, trusts: [], capabilities: [], project: "ai-agent-bus",
  branch: "main", pr: null, ctx: null, limits: null, version: "0.103.0",
  openAsks: 0, asksForOperator: 0, helloAt: null, lastPostAt: null, background: null, helloPostId: "",
  tasks: [],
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
  it("keeps the kicker's line above the thread a click opened (#796 review)", () => {
    const a = card("agent-a")
    const texts = (tree: unknown): string[] => {
      if (Array.isArray(tree)) return tree.flatMap(texts)
      if (tree === null || typeof tree !== "object" || !("props" in tree)) return []
      const el = tree as { props: Props }
      return [...(typeof el.props.children === "string" ? [el.props.children] : []), ...texts(el.props.children)]
    }
    const list = propsOf(drawer(a), "LatestPosts")
    ;(list?.onOpen as (threadId: string) => void)("n1:dev:3")
    const opened = drawer(a)
    expect(texts(opened)).toContain("Agent · for dion")   // the line stays, not the back arrow alone
    const back = allOf(opened, "thread__back")[0]        // and the arrow names the agent in full
    expect(back.title).toBe("agent-a")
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
    const api = { latest: vi.fn(async () => posts(3)) } as unknown as ConsoleApi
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
})
