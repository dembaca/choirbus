// RT-6.43 step 15 (#1520): what was asked for while the bus was not read counts for nothing once it is.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ReactElement } from "react"
import { mockApi } from "./api/mock"
import { mockGoals } from "./api/mockGoals"
import type { ConsoleApi, GraphData, GroupsAnswer, Operator, Reading } from "./api/types"
import { draw, fresh, pass, provide } from "./hooksInTest"
import { DEFAULT_PREFS } from "./prefs"

vi.mock("react", async (load) => ({ ...await load<object>(), ...(await import("./hooksInTest")).hooks }))
const { App } = await import("./App")
const { AgentList } = await import("./ui/AgentList")
const { Glance } = await import("./ui/Glance")
const { Progress } = await import("./ui/Progress")
const { Stats } = await import("./ui/Stats")
const { default: GraphView } = await import("./ui/GraphView")

const nothing = () => {}

beforeEach(() => {
  fresh()
  vi.useFakeTimers()
  vi.stubGlobal("document", { documentElement: { dataset: {} } })
  vi.stubGlobal("window", { location: { search: "", pathname: "/" }, history: { replaceState: nothing, pushState: nothing },
    addEventListener: nothing, removeEventListener: nothing })
})
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals() })

type Props = Record<string, unknown>
/** The props of the first element in a drawn tree that `is` finds; nothing below it is drawn. */
function propsOf(tree: unknown, is: (el: ReactElement<Props>) => boolean): Props | null {
  if (Array.isArray(tree)) return tree.reduce<Props | null>((got, one) => got ?? propsOf(one, is), null)
  if (tree === null || typeof tree !== "object" || !("props" in tree)) return null
  const el = tree as ReactElement<Props>
  return is(el) ? el.props : propsOf(el.props.children, is)
}

const later = <T,>(value: T, ms: number) => new Promise<T>((done) => { setTimeout(() => { done(value) }, ms) })
const groupsOf = (total: number) => ({ by: "home", scope: "everyone", groups: [],
  glance: { mine: {}, flock: { total, reachable: total, states: {} }, asks: {} } }) as unknown as GroupsAnswer
const me = { username: "ann", displayName: "Ann", groups: [], operator: true } as unknown as Operator

describe("the return of the bus", () => {
  /** The app over a bus whose reading is `says` and whose groups take a second. */
  function app(groups: () => GroupsAnswer) {
    const bus = { says: "no" as Reading }
    const api: ConsoleApi = { ...mockApi(), me: async () => me, asks: async () => [], notices: async () => [],
      watchFleet: () => () => {}, prompts: async () => ({ prompts: [], reading: bus.says }),
      groups: () => later(groups(), 1_000) }
    const drawn = () => App({ api, initialMe: me })
    const shown = () => {
      const tree = draw(drawn)
      const [list, glance] = [AgentList, Glance].map((type) => propsOf(tree, (el) => el.type === type)?.answer)
      expect(list).toBe(glance)
      return { answer: glance as GroupsAnswer | null, reading: propsOf(tree, (el) => el.props.reading !== undefined)?.reading }
    }
    return { bus, drawn, shown }
  }

  it("shows no 0 and no empty list from before it, but the answer asked for after it", async () => {
    const { bus, drawn, shown } = app(() => groupsOf(0))
    await pass(drawn, 8_000)
    expect(shown()).toEqual({ answer: null, reading: "no" })
    bus.says = "yes"
    while (shown().reading !== "yes") await pass(drawn, 100)
    expect(shown().answer).toBeNull()
    await pass(drawn, 800)
    expect(shown().answer).toBeNull()
    await pass(drawn, 1_000)                       // 250 ms and the second it takes
    expect(shown().answer).toEqual(groupsOf(0))
  })

  it("shows agents that came with the last answer before it at once", async () => {
    const { bus, drawn, shown } = app(() => groupsOf(2))
    await pass(drawn, 8_000)
    bus.says = "yes"
    while (shown().reading !== "yes") await pass(drawn, 100)
    expect(shown().answer).toEqual(groupsOf(2))
  })

  it("has the graph read again, and takes no empty one from before it", async () => {
    let reads = 0
    const api = { ...mockApi(), graph: () => { reads++; return later<GraphData>({ nodes: [], edges: [] }, 1_000) } }
    const view = () => GraphView({ api, scope: "everyone", query: "", listed: "", cards: [], fleetSeen: true, selected: null,
      theme: "light", onOpenAgent: nothing, onFail: nothing })
    const graph = () => propsOf(draw(view), (el) => "graph" in el.props)?.graph
    provide("no")
    await pass(view, 3_000)
    expect(graph()).toBeNull()
    provide("yes")
    expect(graph()).toBeNull()
    await pass(view, 3_000)
    expect(graph()).toEqual({ nodes: [], edges: [] })
    expect(reads).toBe(2)
  })

  it("Progress takes no empty answer from before it", async () => {
    const none = { ...mockGoals("home", "mine", 0), groups: [] }
    const api = { ...mockApi(), goals: () => later(none, 1_000) }
    const page = () => Progress({ api, prefs: DEFAULT_PREFS, onPrefs: nothing, onFail: nothing })
    const answer = () => propsOf(draw(page), (el) => "shown" in el.props && "answer" in el.props)?.answer
    provide("no")
    await pass(page, 3_000)
    provide("yes")
    expect(answer()).toBeNull()
    await pass(page, 1_100)
    expect(answer()).toBe(none)
  })

  it("Stats reads nothing before it and at once after it", async () => {
    let reads = 0
    const api = { ...mockApi(), stats: async () => { reads++; return [] } }
    const page = (unread: boolean) => () => Stats({ api, onFail: nothing, range: "7d", onRange: nothing, unread })
    await pass(page(true), 40_000)
    expect(reads).toBe(0)
    draw(page(false))
    expect(reads).toBe(1)
  })
})
