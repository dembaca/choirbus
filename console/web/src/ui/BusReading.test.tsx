// RT-6.43 step 15 (#1520): a login the bus refuses looks like no empty page.
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { App, readSoFar } from "../App"
import { httpApi } from "../api/http"
import { mockApi } from "../api/mock"
import { mockGoals } from "../api/mockGoals"
import type { AgentCard, ConnState, GoalsAnswer, GroupsAnswer, Operator, Reading } from "../api/types"
import { READINGS } from "../api/types"
import { DEFAULT_PREFS } from "../prefs"
import { AgentList } from "./AgentList"
import { Asks } from "./Asks"
import { NOT_READING, ReadingContext, answerShown } from "./BusReading"
import { Glance } from "./Glance"
import { NoNodes } from "./GraphView"
import { GONE } from "./promptSaid"
import { Progress } from "./Progress"
import { Stats } from "./Stats"
import { TopBar } from "./TopBar"
import { TrustPanel } from "./Trust"

// The server render runs no effect, so what the poll read is stood in for.
const read = vi.hoisted(() => ({ reading: "yes" as Reading }))
vi.mock("../usePrompts", async (load) => ({
  ...await load<typeof import("../usePrompts")>(),
  usePrompts: () => ({ prompts: [], reading: read.reading, load: async () => {} }),
}))

const me = { username: "ann", displayName: "Ann", groups: [], operator: true } as unknown as Operator
const DM_LINK = "?view=asks&agent=build-1&prompt=abcde"

function app(search: string, reading: Reading, who: Operator = me): string {
  vi.stubGlobal("window", { location: { search } })
  read.reading = reading
  return renderToStaticMarkup(<App api={mockApi()} initialMe={who} />)
}
const under = (reading: Reading, page: JSX.Element) =>
  renderToStaticMarkup(<ReadingContext.Provider value={reading}>{page}</ReadingContext.Provider>)
const times = (html: string, text: string) => html.split(text).length - 1

afterEach(() => { vi.unstubAllGlobals() })

describe("the notice that the bus is not read", () => {
  const VIEWS = ["", "?view=asks", "?view=progress", "?view=stats", "?view=homes", DM_LINK]

  it("stands once on every view while the bus is refused or keeps failing", () => {
    for (const reading of ["no", "ended"] as const) {
      for (const view of VIEWS) expect(times(app(view, reading), NOT_READING)).toBe(1)
    }
  })

  it("is not there while the bus is read, nor for a login or a short reconnect", () => {
    for (const reading of ["yes", "wait"] as const) {
      for (const view of VIEWS) expect(app(view, reading)).not.toContain(NOT_READING)
    }
  })

  it("offers a new login only where nothing else reads the bus again", () => {
    expect(READINGS.filter((r) => app("", r).includes("Sign in again"))).toEqual(["ended"])
  })

  it("is not for a person the console reads no bus for", () => {
    expect(app("", "ended", { ...me, operator: false, homes: true })).not.toContain(NOT_READING)
    expect(app("", "ended", { ...me, operator: false, memberView: true })).toContain(NOT_READING)
  })
})

describe("a permission prompt's link from the DM", () => {
  it("says that no such prompt is open only while the bus is read", () => {
    expect(READINGS.filter((r) => app(DM_LINK, r).includes(GONE))).toEqual(["yes"])
  })
})

describe("GET /v1/prompts", () => {
  it("hands over the server's word; one that is missing (a server before 0.133.0) or unknown is read as before", async () => {
    const got = async (body: object) => {
      vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ prompts: [], ...body }), { status: 200 })))
      return (await httpApi("https://console.example/").prompts()).reading
    }
    for (const reads of READINGS) expect(await got({ state: "refused: the reason", reads })).toBe(reads)
    expect(await got({ state: "refused: the reason" })).toBe("yes")
    expect(await got({ reads: "later" })).toBe("yes")
  })
})

describe("a page while nothing is read", () => {
  const none = { groups: [], glance: { mine: {}, flock: { total: 0, reachable: 0, states: {} }, asks: {} } } as unknown as GroupsAnswer
  const list = (answer: GroupsAnswer | null, query = "") => (
    <AgentList answer={answer} cards={[]} asks={[]} prefs={{ ...DEFAULT_PREFS, scope: "everyone" }} query={query}
      onQuery={() => {}} onOpenAgent={() => {}} />)
  const glance = <Glance answer={null} asks={[]} cards={[]} folded={false} onFold={() => {}} onShowAsk={() => {}} />

  it("takes the server's zeros for nothing, but keeps what came before", () => {
    const card = { name: "build-1" } as unknown as AgentCard
    for (const r of READINGS) {
      const yes = r === "yes"
      const [zeros, late] = [{ answer: none, under: "yes" }, { answer: none, under: "no" }] as const
      const some = { answer: { ...none, glance: { ...none.glance, flock: { total: 1 } } } as GroupsAnswer, under: "no" } as const
      expect(readSoFar(r, [], zeros, true)).toEqual({ unread: !yes, answer: yes ? none : null, counts: yes })
      expect(readSoFar(r, [], late, true).answer).toBeNull()        // asked for while nothing was read
      expect(readSoFar(r, [card], late, true).answer).toBeNull()
      expect(readSoFar(r, [card], some, true)).toEqual({ unread: false, answer: some.answer, counts: true })
      expect(readSoFar(r, [card], some, false).counts).toBe(false)
    }
  })

  it("Agents calls no list empty, and waits for one only while it may come", () => {
    expect(READINGS.filter((r) => under(r, list(none)).includes("No agent on the bus yet."))).toEqual(["yes"])
    for (const r of READINGS) expect(under(r, list(null))).not.toContain("No agent on the bus yet.")
    expect(READINGS.filter((r) => under(r, list(null)).includes("reading the flock…"))).toEqual(["yes", "wait"])
    expect(under("no", list(none, "zz"))).toContain("No agent matches this search.")
    expect(READINGS.filter((r) => under(r, glance).includes("Nothing waits on you."))).toEqual(["yes"])
    expect(READINGS.filter((r) => under(r, glance).includes("reading the flock…"))).toEqual(["yes", "wait"])
  })

  it("the graph calls no scope empty", () => {
    const shown = READINGS.map((r) => under(r, <NoNodes searching={false} />).replace(/<[^>]*>/g, ""))
    expect(shown).toEqual(["No agent in this scope.", "reading the graph…", "–", "–"])
    expect(under("yes", <NoNodes searching={false} read={false} />)).toContain("reading the graph…")
  })

  it("Asks says neither 0 open nor that no ask is open", () => {
    const page = (loaded: boolean) => renderToStaticMarkup(<Asks api={mockApi()} asks={[]} onOpenThread={() => {}} onThread={() => {}} loaded={loaded} />)
    for (const said of ["No ask is open.", "0 open", 'aria-label="Asks"']) {
      expect(page(true)).toContain(said)
      expect(page(false)).not.toContain(said)
    }
  })

  it("Progress shows neither an empty list nor the server's reason", () => {
    const reason = "no goal record of a home in view has arrived"
    const page = (answer: GoalsAnswer) => (
      <Progress api={mockApi()} prefs={DEFAULT_PREFS} onPrefs={() => {}} onFail={() => {}} initial={answer} />)
    const empty = { ...mockGoals("home", "mine", 0), groups: [], reading: { records: 0, refused: 0, reason } }
    expect(READINGS.filter((r) => under(r, page(empty)).includes(reason))).toEqual(["yes"])
    expect(READINGS.filter((r) => under(r, page(empty)).includes("0 goals"))).toEqual(["yes"])
    expect(READINGS.filter((r) => under(r, page(empty)).includes("Reading the goals…"))).toEqual(["wait"])
    // what was read before stays
    expect(under("no", page(mockGoals("home", "everyone", 0)))).toContain("Security assessment of the login service")
  })

  it("Progress never shows why the bus was not read, not even until the first answer after it", () => {
    const reason = "the console is not reading the bus for this login (waiting: …)"
    const empty = { ...mockGoals("home", "mine", 0), groups: [], reading: { records: 0, refused: 0, reason } }
    for (const under of ["no", "wait", "ended"] as const) {
      for (const r of READINGS) expect(answerShown({ answer: empty, under }, false, r)).toBeNull()
      for (const r of READINGS) expect(answerShown({ answer: empty, under }, true, r)).toBe(empty)
    }
    expect(READINGS.filter((r) => answerShown({ answer: empty, under: "yes" }, false, r) !== null)).toEqual(["yes"])
  })

  it("Manage says nothing of the person's agents", () => {
    const who = { ...me, anchor: "ann" }
    const said = (cards?: AgentCard[]) => READINGS.filter((r) =>
      under(r, <TrustPanel api={mockApi()} me={who} cards={cards} homes={["a"]} />).includes("No agent of yours runs"))
    expect(said([])).toEqual(["yes"])
    expect(said(undefined)).toEqual(["yes"])
  })

  it("the asks of before the return count for nothing: neither 0 nor that nothing waits", () => {
    const page = app("", "yes")                    // the bus is read again, the asks not yet
    expect(page).toMatch(/topbar__badge"[^>]*>–</)
    expect(page).not.toContain("Nothing waits on you.")
    const badge = (asksLoaded: boolean, openAsks: number) => under("yes", (
      <TopBar view="asks" setView={() => {}} openAsks={openAsks} asksLoaded={asksLoaded} forMe={0} conn="live"
        operator="ann" theme="light" onToggleTheme={() => {}} />))
    expect(badge(true, 0)).toMatch(/topbar__badge"[^>]*>0</)
    expect(badge(false, 3)).toMatch(/topbar__badge"[^>]*>3</)
  })

  it("Stats draws no card of zeros", () => {
    const page = (unread: boolean) => renderToStaticMarkup(
      <Stats api={mockApi()} onFail={() => {}} range="7d" onRange={() => {}} unread={unread} />)
    expect(page(false)).toContain("stats-cards")
    expect(page(true)).not.toContain("stats-cards")
  })

  it("the top bar counts no asks and does not call the stream live", () => {
    const bar = (conn: ConnState, openAsks = 0) => (
      <TopBar view="asks" setView={() => {}} openAsks={openAsks} forMe={0} conn={conn} operator="ann" theme="light"
        onToggleTheme={() => {}} />)
    const badge = (html: string) => /topbar__badge"[^>]*>([^<]*)</.exec(html)?.[1]
    const conn = (html: string) => /flock stream: (\w+)/.exec(html)?.[1]
    expect(READINGS.map((r) => badge(under(r, bar("live"))))).toEqual(["0", "–", "–", "–"])
    expect(READINGS.map((r) => badge(under(r, bar("live", 3))))).toEqual(["3", "3", "3", "3"])
    expect(READINGS.map((r) => conn(under(r, bar("live"))))).toEqual(["live", "live", "reconnecting", "error"])
    expect(READINGS.map((r) => conn(under(r, bar("syncing"))))).toEqual(["syncing", "syncing", "syncing", "syncing"])
  })
})
