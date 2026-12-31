// #796: a post's thread drawer gives way when another agent's drawer or an ask
// is opened; the resets in App's openAgent and showAsk. The rig runs the app
// with just hooks, the browser's Back stands in for the place's change of view.
import { afterEach, expect, it, vi } from "vitest"
import type { ReactElement } from "react"
import type { AgentCard, ConnState, ConsoleApi, FleetEvent, Operator, Reading } from "./api/types"
import { mockApi } from "./api/mock"
import { draw, fresh, pass } from "./hooksInTest"

vi.mock("react", async (load) => ({ ...await load<object>(), ...(await import("./hooksInTest")).hooks }))
const { App } = await import("./App")
const { AgentList } = await import("./ui/AgentList")
const { Asks } = await import("./ui/Asks")
const { Detail } = await import("./ui/Detail")
const { ThreadDrawer } = await import("./ui/ThreadDrawer")

type Props = Record<string, unknown> & { children?: unknown }
function propsOf(tree: unknown, type: unknown): Props | null {
  if (Array.isArray(tree)) return tree.reduce<Props | null>((got, one) => got ?? propsOf(one, type), null)
  if (tree === null || typeof tree !== "object" || !("props" in tree)) return null
  const el = tree as ReactElement<Props>
  return el.type === type ? el.props : propsOf(el.props.children, type)
}

const me = { username: "dion", displayName: "Dion", groups: [], operator: true } as unknown as Operator

/** The app drawn at the place the mock flock's cards name, its Back wired. */
async function page(searchOf: (cards: AgentCard[]) => string) {
  fresh()
  vi.useFakeTimers()
  const base = mockApi()
  let cards: AgentCard[] = []
  base.watchFleet((e) => { if (e.type === "snapshot") cards = e.cards })()
  const bus = { says: "yes" as Reading, event: (_: FleetEvent) => {}, state: (_: ConnState) => {} }
  const api: ConsoleApi = { ...base, me: async () => me, prompts: async () => ({ prompts: [], reading: bus.says }),
    watchFleet: (event, state) => { bus.event = event; bus.state = state ?? bus.state; return () => {} } }
  let back: ((event: { state: unknown }) => void) | null = null
  vi.stubGlobal("window", {
    addEventListener: (name: string, fn: unknown) => { if (name === "popstate") back = fn as typeof back },
    removeEventListener: () => {}, location: { search: searchOf(cards), pathname: "/" },
    history: { pushState: () => {}, replaceState: () => {} }, matchMedia: () => ({ matches: false }),
    localStorage: { getItem: () => null, setItem: () => {} },
  })
  vi.stubGlobal("document", { documentElement: { dataset: {}, style: { setProperty: () => {}, removeProperty: () => {} } },
    visibilityState: "visible", addEventListener: () => {}, removeEventListener: () => {} })
  const drawn = () => App({ api, initialMe: me })
  await pass(drawn, 500)
  bus.state("live")
  bus.event({ type: "snapshot", cards })
  await pass(drawn, 1_000)
  const part = (type: unknown) => propsOf(draw(drawn), type)
  return { cards, part, back: (state: unknown) => { back!({ state }) } }
}
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

it("a post's thread closes when another agent's drawer opens (#796)", async () => {
  const { cards, part, back } = await page((all) => `?view=asks&agent=${all[0].name}`)
  expect(part(Detail)).not.toBe(null)
  const openThread = (part(Asks) as unknown as { onOpenThread: (id: string) => void }).onOpenThread
  openThread("n1:dev:3")
  expect((part(ThreadDrawer) as unknown as { postId?: string }).postId).toBe("n1:dev:3")

  // the browser's Back to the Agents view, then another agent's drawer
  back({ view: "agents" })
  const openAgent = (part(AgentList) as unknown as { onOpenAgent: (card: AgentCard) => void }).onOpenAgent
  openAgent(cards[1])
  expect(part(ThreadDrawer)).toBe(null)
  expect((part(Detail) as unknown as { card?: AgentCard }).card?.name).toBe(cards[1].name)
})

it("a post's thread closes when an ask is opened instead (#796)", async () => {
  const { part } = await page((all) => `?view=asks&agent=${all[0].name}`)
  const openThread = (part(Asks) as unknown as { onOpenThread: (id: string) => void }).onOpenThread
  const showAsk = (part(Detail) as unknown as { onShowAsk: (row: { id: string; by: string }) => void }).onShowAsk
  openThread("n1:dev:3")
  expect((part(ThreadDrawer) as unknown as { postId?: string }).postId).toBe("n1:dev:3")
  showAsk({ id: "abcde", by: "agent-mac-ai-agent-e41a07" })
  expect(part(ThreadDrawer)).toBe(null)
  expect(part(Detail)).toBe(null)   // the ask is the Asks page's focus, never a drawer
})
