// #796, the review's point 12: switching the agent resets the thread a click opened,
// or the old thread stands under the new agent. The hooks are the test rig's
// (hooksInTest), so the drawer is drawn again as a page would render it again.
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { ReactElement } from "react"
import { mockApi } from "../api/mock"
import type { AgentCard } from "../api/types"
import { draw, fresh } from "../hooksInTest"

vi.mock("react", async (load) => ({ ...await load<object>(), ...(await import("../hooksInTest")).hooks }))
const { Detail } = await import("./Detail")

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

describe("the drawer's opened thread (#796)", () => {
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
