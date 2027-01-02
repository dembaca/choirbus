// The lights in the app (#1644, RT-6.43 step 16): what the list and the graph are handed over a page's life.
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import type { ReactElement } from "react"
import type { AgentCard, ConnState, ConsoleApi, FleetEvent, Operator, Reading } from "./api/types"
import { mockApi } from "./api/mock"
import { draw, fresh, pass } from "./hooksInTest"
import type { Lit } from "./live"
import type { Prefs } from "./prefs"

vi.mock("react", async (load) => ({ ...await load<object>(), ...(await import("./hooksInTest")).hooks }))
const { App } = await import("./App")
const { AgentList } = await import("./ui/AgentList")
const { GraphStrip } = await import("./ui/GraphStrip")
const { TopBar } = await import("./ui/TopBar")
const { LiveContext } = await import("./ui/BusReading")

type Props = Record<string, unknown> & { children?: unknown }
function propsOf(tree: unknown, type: unknown): Props | null {
  if (Array.isArray(tree)) return tree.reduce<Props | null>((got, one) => got ?? propsOf(one, type), null)
  if (tree === null || typeof tree !== "object" || !("props" in tree)) return null
  const el = tree as ReactElement<Props>
  return el.type === type ? el.props : propsOf(el.props.children, type)
}

beforeEach(() => {
  fresh()
  vi.useFakeTimers()
  vi.stubGlobal("window", {
    addEventListener: () => {}, removeEventListener: () => {}, location: { search: "", pathname: "/" },
    history: { pushState: () => {}, replaceState: () => {} }, matchMedia: () => ({ matches: false }),
    localStorage: { getItem: () => null, setItem: () => {} },
  })
  vi.stubGlobal("document", { documentElement: { dataset: {}, style: { setProperty: () => {}, removeProperty: () => {} } },
    visibilityState: "visible", addEventListener: () => {}, removeEventListener: () => {} })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

const me = { username: "dion", displayName: "Dion", groups: [], operator: true } as unknown as Operator

async function page() {
  const base = mockApi()
  let cards: AgentCard[] = []
  base.watchFleet((e) => { if (e.type === "snapshot") cards = e.cards })()
  const bus = { says: "yes" as Reading, event: (_: FleetEvent) => {}, state: (_: ConnState) => {} }
  const api: ConsoleApi = { ...base, me: async () => me, prompts: async () => ({ prompts: [], reading: bus.says }),
    watchFleet: (event, state) => { bus.event = event; bus.state = state ?? bus.state; return () => {} } }
  const drawn = () => App({ api, initialMe: me })
  const seen = new Set<string>()
  const part = (type: unknown) => propsOf(draw(drawn), type)
  /** The page over `ms`, every light it showed kept in `seen`. */
  const over = async (ms: number) => {
    for (let t = 0; t < ms; t += 500) {
      await pass(drawn, 500)
      for (const name of (part(AgentList)?.lit ?? []) as Lit) seen.add(name)
    }
  }
  await over(500)
  bus.state("live")
  bus.event({ type: "snapshot", cards })
  await over(6_000)
  const own = cards.find((c) => c.ownOrTrusted && c.state === "working")!
  return { bus, cards, own, seen, part, over }
}

it("lights the list and the graph by one event, and nothing by a page load, a filter, a grouping or another view", async () => {
  const { bus, own, seen, part, over } = await page()
  const list = () => part(AgentList) as unknown as { lit: Lit; onQuery: (q: string) => void; onPrefs: (p: Partial<Prefs>) => void }
  for (const by of ["owner", "host", "none", "home"] as const) { list().onPrefs({ by }); await over(1_000) }
  for (const scope of ["everyone", "mine"] as const) { list().onPrefs({ scope }); await over(1_000) }
  list().onQuery("helm"); await over(1_000)
  list().onQuery(""); await over(1_000)
  const view = (to: string) => { (part(TopBar) as unknown as { setView: (v: string) => void }).setView(to) }
  view("progress"); await over(1_000)
  view("agents"); await over(40_000)
  expect([...seen]).toEqual([])

  bus.event({ type: "card", card: { ...own, state: "idle" } })
  expect([...list().lit]).toEqual([own.name])
  expect(part(GraphStrip)?.lit).toBe(list().lit)
  await over(4_000)
  expect(list().lit.size).toBe(0)
})

it("frames the machines in the graph while the list is grouped by host, and only then (#1623)", async () => {
  const { part, over } = await page()
  const list = () => part(AgentList) as unknown as { onPrefs: (p: Partial<Prefs>) => void }
  for (const by of ["home", "repo", "owner", "version", "none", "host", "home"] as const) {
    list().onPrefs({ by }); await over(1_000)
    expect((part(GraphStrip) as { runsOn?: boolean } | undefined)?.runsOn, by).toBe(by === "host")
  }
})

it("lights nothing while the stream or the bus is away, nor for what it missed", async () => {
  const { bus, cards, own, seen, over } = await page()
  bus.state("reconnecting")
  await over(500)
  bus.event({ type: "card", card: { ...own, state: "idle" } })
  bus.state("live")
  bus.event({ type: "snapshot", cards: cards.map((c) => ({ ...c, state: "bus" as const, postMark: 9 })) })
  bus.event({ type: "card", card: { ...own, state: "listening" } })
  await over(6_000)
  bus.says = "no"
  await over(31_000)
  bus.event({ type: "card", card: { ...own, state: "working" } })
  await over(1_000)
  bus.says = "yes"
  await over(12_000)
  expect([...seen]).toEqual([])
})

it("hides the counters while the stream or the bus is away", async () => {
  const { bus, part, over } = await page()
  const live = () => part(LiveContext.Provider)?.value
  expect(live()).toBe(true)
  bus.state("reconnecting")
  await over(500)
  expect(live()).toBe(false)
  bus.state("live")
  await over(500)
  expect(live()).toBe(true)
  bus.says = "no"
  await over(31_000)
  expect(live()).toBe(false)
})
