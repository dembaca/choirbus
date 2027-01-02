import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import type { AgentCard, AgentStatsRow, Ask, GraphNode, GroupBy, GroupsAnswer, Scope } from "../api/types"
import { mockApi, mockGroups } from "../api/mock"
import { DEFAULT_PREFS, type Prefs } from "../prefs"
import { AgentList, BY_LABEL, EMPTY, STATE_ORDER, StateBar, foldPatch, groupsMark, HOLD_IDLE_MS, holdOrder, matches, orderHold, quietLabel, rankOf, type Shown } from "./AgentList"
import { LiveContext } from "./BusReading"
import { NO_LAST_POST, NO_STATS_ROW, statsByAgent } from "./agents"
import { Detail } from "./Detail"
import { toFlow, type FlowData } from "./graph/model"
import { sourceText } from "../sourceText"

// The pages render from the API's own shapes: the mock's first snapshot, its
// asks and its groups, nothing else.
async function fleet(): Promise<{ cards: AgentCard[]; asks: Ask[] }> {
  const api = mockApi()
  let cards: AgentCard[] = []
  const stop = api.watchFleet((e) => { if (e.type === "snapshot") cards = e.cards })
  await new Promise((r) => setTimeout(r, 0))
  stop()
  return { cards, asks: await api.asks() }
}

const noop = () => {}

async function list(opts: {
  cards?: AgentCard[]; asks?: Ask[]; by?: GroupBy; scope?: Scope; prefs?: Partial<Prefs>
  lit?: string[]; stats?: boolean; query?: string; panelFolded?: boolean; selected?: string; live?: boolean
  patch?: (answer: GroupsAnswer) => GroupsAnswer
  rows?: (rows: AgentStatsRow[]) => AgentStatsRow[]
} = {}): Promise<string> {
  const base = await fleet()
  const cards = opts.cards ?? base.cards
  const asks = opts.asks ?? base.asks
  const by = opts.by ?? "home"
  const scope = opts.scope ?? "everyone"
  const rows = (opts.rows ?? ((r) => r))(await mockApi().agentStats())
  const answer = (opts.patch ?? ((a) => a))(mockGroups(cards, asks, rows, by, scope))
  return renderToStaticMarkup(
    <LiveContext.Provider value={opts.live ?? true}><AgentList answer={answer} cards={cards} asks={asks}
      stats={opts.stats === false ? null : statsByAgent(rows)}
      prefs={{ ...DEFAULT_PREFS, by, scope, ...opts.prefs }} query={opts.query ?? ""}
      onQuery={noop} panelFolded={opts.panelFolded} selected={opts.selected} lit={new Set(opts.lit)}
      onOpenAgent={noop} /></LiveContext.Provider>)
}

describe("the agents list (#283)", () => {
  it("shows the stated name, a shared one with its mark, the bus id in the title (#199)", async () => {
    const { cards } = await fleet()
    const shared: AgentCard = { ...cards[0], name: "lt4o2y33mef6cbqsc5gf6qgcc",
      displayName: "lt4o2y33mef6cbqsc5gf6qgcc", statedName: "agent-same", nameShared: true }
    const html = await list({ cards: [shared], asks: [], prefs: { folded: { [`home:${shared.home}`]: false } } })
    expect(html).toContain(">agent-same</button>")
    expect(html).toContain("shared name")
    expect(html).toContain('title="lt4o2y33mef6cbqsc5gf6qgcc · another agent states this name too: not confirmed"')
  })

  it("shows the readable name with the server's name beside it, none without one (#522, RT-6.43 step 11)", async () => {
    const { cards } = await fleet()
    const named = cards.find((c) => c.alias)!
    const plain = cards.find((c) => !c.alias)!
    const prefs = { folded: { [`home:${named.home}`]: false, [`home:${plain.home}`]: false } }
    const html = await list({ cards: [named, plain], asks: [], prefs })
    expect(html).toContain(`>${named.alias}</button><span class="mono muted small" title="${named.name}">${named.displayName}</span>`)
    expect(html).toContain(`>${plain.statedName}</button>`)
    expect(html).not.toContain(`>${plain.statedName}</button><span class="mono muted small"`)
    expect(matches(named, named.alias!)).toBe(true)
    // a malformed one never shows, as markup or as text
    const bad = await list({ cards: [{ ...named, alias: "<b>x-y</b>" }], asks: [], prefs })
    expect(bad).not.toContain("x-y")
    expect(bad).toContain(`>${named.statedName}</button>`)
    // the ask detail names the agent the same way
    const asks = (await fleet()).asks
    const ask = asks.find((a) => a.alias)!
    const detail = renderToStaticMarkup(
      <Detail api={mockApi()} card={null} ask={ask} asks={asks} onClose={noop} onFail={noop} />)
    expect(detail).toContain(`>${ask.alias}</h1><span class="mono muted small" title="${ask.by}">${ask.displayName}</span>`)
  })

  it("searches the home, the agent and the person", async () => {
    const { cards } = await fleet()
    const home = cards.find((c) => c.guests.length > 0)!
    expect(matches(home, home.home.toLowerCase())).toBe(true)
    expect(matches(home, home.displayName)).toBe(true)
    expect(matches(home, home.for.toUpperCase())).toBe(true)   // the person, any case
    expect(matches(home, `${home.for} nothing-like-this`)).toBe(false)  // every word must hit
    const html = await list({ query: "carol" })
    expect(html).toContain("agent-mac-ai-agent-831e38")   // carol's agent stays
    expect(html.match(/class="agents__row/g)?.length).toBe(cards.filter((c) => matches(c, "carol")).length)
  })

  it("lists a guest under its guest channel with the guest mark, counted only at home", async () => {
    const { cards } = await fleet()
    const visitor = cards.find((c) => c.guests.length > 0)!
    const channel = visitor.guests[0]
    const open = Object.fromEntries([...new Set(cards.flatMap((c) => [c.home, ...c.guests]))]
      .map((h) => [`home:${h}`, false]))
    const html = await list({ scope: "everyone", prefs: { folded: open } })
    const label = `guest, home ${visitor.home}`
    // one guest mark per guest row, none on a row at home
    const guestRows = cards.reduce((n, c) => n + c.guests.length, 0)
    expect(html.split(`aria-label="${label}"`).length - 1).toBe(
      cards.filter((c) => c.home === visitor.home).reduce((n, c) => n + c.guests.length, 0))
    expect(html.match(/class="guest"/g)?.length).toBe(guestRows)
    // the visited channel's own count does not take the visitor in
    const own = cards.filter((c) => c.home === channel)
    expect(html).toContain(`${own.filter((c) => c.state !== "offline").length} of ${own.length} reachable`)
    // a row at home carries no guest mark
    const home = await list({ cards: cards.filter((c) => c.guests.length === 0), scope: "everyone" })
    expect(home).not.toContain('class="guest"')
  })

  it("never folds a channel with a visiting guest into the quiet row, and a search finds the guest there", async () => {
    const { cards } = await fleet()
    const guestOnly = cards.flatMap((c) => c.guests).find((ch) => !cards.some((c) => c.home === ch))
    const visitor = cards.find((c) => guestOnly !== undefined && c.guests.includes(guestOnly))
    if (guestOnly === undefined || visitor === undefined) throw new Error("the fixture has no visited-only channel")
    const html = await list({ scope: "everyone" })
    expect(html).toContain(guestOnly)                 // a group of its own, not in "quiet homes"
    const found = await list({ query: visitor.displayName, scope: "everyone" })
    expect(found).toContain('class="guest"')
  })

  it("draws one row per agent in three columns, a group per home with the server's numbers", async () => {
    const { cards, asks } = await fleet()
    const html = await list({ scope: "everyone", prefs: { folded: Object.fromEntries(
      [...new Set(cards.flatMap((c) => [c.home, ...c.guests]).map((h) => `home:${h}`))].map((k) => [k, false])) } })
    const guestRows = cards.reduce((n, c) => n + c.guests.length, 0)   // a guest has a row under each guest channel
    expect(html.match(/class="agents__row/g)?.length).toBe(cards.length + guestRows)
    expect(html.match(/class="group__head"/g)?.length)
      .toBe(new Set(cards.flatMap((c) => [c.home, ...c.guests])).size)
    const dev = cards.filter((c) => c.home === "~web-app")
    expect(html).toContain(`${dev.filter((c) => c.state !== "offline").length} of ${dev.length} reachable`)
    expect(html).toContain("for you")  // the group with the operator's ask
    // the row's four columns
    expect((html.match(/class="agents__who"/g) ?? []).length).toBe(cards.length + guestRows)
    expect((html.match(/class="agents__status"/g) ?? []).length).toBe(cards.length + guestRows)
    expect((html.match(/class="agents__work"/g) ?? []).length).toBe(cards.length + guestRows)
    expect((html.match(/class="agents__today/g) ?? []).length).toBe(cards.length + guestRows)
    expect(html).not.toContain("tool calls")  // only with the panel folded
    expect(asks.length).toBeGreaterThan(0)
  })

  it("leaves the reachable count out of a group that holds only guests (#311)", async () => {
    const { cards } = await fleet()
    const channel = cards.flatMap((c) => c.guests).find((ch) => !cards.some((c) => c.home === ch))
    const visitor = cards.find((c) => channel !== undefined && c.guests.includes(channel))
    if (channel === undefined || visitor === undefined) throw new Error("the fixture has no visited-only channel")
    const html = await list({ scope: "everyone", prefs: { folded: { [`home:${channel}`]: false } } })
    // the channel's own count is 0 of 0: nothing says it above the guest that visits it
    expect(html).not.toContain("0 of 0 reachable")
    expect(html).toContain(`title="${channel}">${channel}</span>`)          // its header stays
    expect(html).toContain(`guest, home ${visitor.home}`)                   // with the visiting row
  })

  it("orders the groups with an ask for the operator first", async () => {
    const { cards, asks } = await fleet()
    const moved = cards.map((c, i) => (i === 0 ? c : { ...c, home: "~aaa-other" }))
    const asked = asks.map((a) => ({ ...a, by: moved[0].name }))
    const html = await list({ cards: moved, asks: asked, scope: "everyone",
      prefs: { folded: { "home:~aaa-other": false, [`home:${moved[0].home}`]: false } } })
    expect(html.indexOf(moved[0].home)).toBeLessThan(html.indexOf("~aaa-other"))
  })

  it("does not repeat what the list is grouped by in the row", async () => {
    const { cards } = await fleet()
    const open = (by: GroupBy) => Object.fromEntries(
      cards.flatMap((c) => [[`${by}:${c.home}`, false], [`${by}:${c.project}`, false],
        [`${by}:${c.for}`, false]]))
    const byHome = await list({ by: "home", prefs: { folded: open("home") } })
    expect(byHome).toContain('class="pill pill--working"')
    const byRepo = await list({ by: "repo", prefs: { folded: open("repo") } })
    const rowsOfRepo = byRepo.slice(byRepo.indexOf('class="rows"'))
    expect(rowsOfRepo).not.toContain('<span class="agents__repo-name">shop-api</span>')
    expect(byHome).toContain('<span class="agents__repo-owner">dion/</span>')
    expect(byHome).toContain('<span class="agents__repo-name">shop-api</span>')
  })

  it("offers Home, Repo, Owner, Host, Version and None (#1623)", () => {
    expect(Object.values(BY_LABEL)).toEqual(["Home", "Repo", "Owner", "Host", "Version", "None"])
  })

  it("groups by host as the graph frames the same agents, those of no known machine last (#1623)", async () => {
    const { cards, asks } = await fleet()
    const two = [...cards, { ...cards[0], name: "agent-other", machineOwner: "person:other" },
      { ...cards[0], name: "agent-unproven", machineOwner: null },
      { ...cards[0], name: "agent-older", machine: null, machineOwner: null },
      { ...cards[0], name: "agent-hidden", machine: undefined, machineOwner: undefined }]
    const nodes: GraphNode[] = two.map((c) => ({ id: `agent:${c.name}`, kind: "agent", label: c.name }))
    const frames = toFlow({ graph: { nodes, edges: [] }, cards: two, fleetSeen: true, runsOn: true }).nodes
      .filter((n) => n.type === "machine").map((n) => [n.id, [...(n.data as FlowData).members!].sort()])
    const groups = mockGroups(two, asks, [], "host", "everyone").groups
    expect(groups.at(-1)).toMatchObject({ key: "", label: "Host unknown", agents: ["agent-hidden", "agent-older"] })
    expect(new Map(groups.slice(0, -1).map((g) => [g.key, g.agents.map((a) => `agent:${a}`)])))
      .toEqual(new Map(frames as [string, string[]][]))
    expect(groups.filter((g) => g.label === cards[0].machine)).toHaveLength(3)
  })

  it("names the owner in the heading of a machine whose name stands twice, and in no other (#1623)", async () => {
    const { cards } = await fleet()
    const heads = async (all: AgentCard[]) => [...(await list({ cards: all, by: "host", scope: "everyone" }))
      .matchAll(/class="group__name mono"[^>]*>([^<]*)<\/span>(?:<span class="group__owner muted">([^<]*)<)?/g)]
      .map((m) => [m[1], m[2]])
    expect((await heads(cards)).filter(([, owner]) => owner)).toEqual([])
    const other = { ...cards[0], name: "agent-other", for: "carol", machineOwner: "person:other" }
    expect((await heads([...cards, other])).filter(([, owner]) => owner).sort())
      .toEqual([[cards[0].machine, "carol"], [cards[0].machine, "dion"]])
  })

  it("reads the groups again when an agent's machine or its proven owner changes (#1623)", async () => {
    const { cards } = await fleet()
    const now = groupsMark(cards)
    expect(groupsMark([{ ...cards[0], machine: "elsewhere" }, ...cards.slice(1)])).not.toBe(now)
    expect(groupsMark([{ ...cards[0], machineOwner: null }, ...cards.slice(1)])).not.toBe(now)
    expect(groupsMark([{ ...cards[0], task: "another" }, ...cards.slice(1)])).toBe(now)
  })

  it("says that a repo group is the exact string an agent states", async () => {
    const byRepo = await list({ by: "repo" })
    expect(byRepo).toContain("A repo group is the exact string an agent states")
    expect(byRepo).toContain("a group proves no common repository")
    const byHome = await list({ by: "home" })
    expect(byHome).not.toContain("A repo group is the exact string")
  })

  it("starts the groups folded in Everyone, except those that need the operator", async () => {
    const html = await list({ scope: "everyone" })
    expect(html).toContain('aria-expanded="true"')            // the operator's ask is in one group
    expect(html).toContain('aria-expanded="false"')           // the others stay folded
    const mine = await list({ scope: "mine" })
    expect(mine).not.toContain('aria-expanded="false"')       // Mine starts open
    // what the operator picked wins over the default
    const picked = await list({ scope: "everyone", prefs: { folded: { "home:~web-app": true } } })
    expect(picked).not.toContain('aria-expanded="true"')
  })

  it("folds groups with nobody reachable and no open ask into one row in Everyone", async () => {
    const { cards } = await fleet()
    const gone = cards.map((c, i) => (i < 2 ? c : { ...c, state: "offline" as const, home: `~quiet-${i}` }))
    const html = await list({ cards: gone, asks: [], scope: "everyone" })
    expect(html).toMatch(/\d+ quiet homes/)
    expect(html).not.toContain("~quiet-2")
    expect(html).toContain('class="agents__quiet" aria-expanded="false"')
  })

  it("never folds a home whose agents do not respond into the quiet row (#201)", async () => {
    const { cards } = await fleet()
    const unanswering = cards.map((c, i) => (i < 2 ? c : { ...c, state: "silent" as const, home: `~quiet-${i}`, guests: [] }))
    const html = await list({ cards: unanswering, asks: [], scope: "everyone" })
    expect(html).not.toMatch(/\d+ quiet /)
    expect(html).toContain("~quiet-2")
  })

  it("names the quiet row by the grouping, only in Everyone and only by home, repo or owner", async () => {
    const { cards } = await fleet()
    const gone = cards.map((c, i) => (i < 2 ? c : { ...c, state: "offline" as const,
      home: `~quiet-${i}`, project: `quiet/repo-${i}`, for: `quiet-owner-${i}` }))
    for (const [by, noun] of [["home", "homes"], ["repo", "repos"], ["owner", "owners"]] as const) {
      const html = await list({ cards: gone, asks: [], by, scope: "everyone" })
      expect(html).toMatch(new RegExp(`\\d+ quiet ${noun}`))
    }
    for (const scope of ["mine", "trusting"] as const) {
      expect(await list({ cards: gone, asks: [], by: "home", scope })).not.toContain("quiet homes")
    }
    for (const by of ["host", "none"] as const) {
      expect(await list({ cards: gone, asks: [], by, scope: "everyone" })).not.toMatch(/\d+ quiet /)
    }
    // a group the person unfolded or folded herself is no quiet one
    const picked = await list({ cards: gone, asks: [], by: "home", scope: "everyone",
      prefs: { folded: { "home:~quiet-2": false } } })
    expect(picked).toContain("~quiet-2")
  })

  it("shows the group's tokens, and 'n of m agents' only when the sum leaves agents out", async () => {
    const whole = await list({ scope: "everyone", by: "home", patch: (a) => ({ ...a,
      groups: a.groups.map((g) => ({ ...g, tokens: 92_100, tokensAgents: g.total, tokensEq: null, tokensEqAgents: 0, tokensEqRaw: null })) }) })
    expect(whole).toContain("92.1k raw tokens today")  // no equivalents stated: the raw sum, marked raw
    expect(whole).toContain("equivalents are n/a")
    expect(whole).not.toContain("group__covers")
    const partial = await list({ scope: "everyone", by: "home", patch: (a) => ({ ...a,
      groups: a.groups.map((g) => ({ ...g, tokens: 92_100, tokensAgents: g.total - 1, tokensEq: null, tokensEqAgents: 0, tokensEqRaw: null })) }) })
    expect(partial).toContain("92.1k raw tokens today")
    expect(partial).toMatch(/ · \d+ of \d+ agents/)
    expect(partial).toContain("summed over the agents you may see numbers of (own or trusted)")
    const eq = await list({ scope: "everyone", by: "home", patch: (a) => ({ ...a,
      groups: a.groups.map((g) => ({ ...g, tokens: 92_100, tokensAgents: g.total,
        tokensEq: 14_700, tokensEqAgents: 2, tokensEqRaw: 80_000, tokensSeen: 3 })) }) })
    expect(eq).toContain("14.7k tokens today")
    expect(eq).not.toContain("92.1k raw tokens today")
    expect(eq).toContain("in the last 24 hours (raw: 80k tokens), of the agents you may see")
    expect(eq).toContain(": 2 of the 3 agents you may see numbers of state the split")
    expect(eq).toMatch(/ · \d+ of \d+ agents/)  // covers the agents that state equivalents
    const none = await list({ scope: "everyone", by: "home", patch: (a) => ({ ...a,
      groups: a.groups.map((g) => ({ ...g, tokens: null, tokensAgents: 0, tokensEq: null, tokensEqAgents: 0, tokensEqRaw: null })) }) })
    expect(none).not.toMatch(/\d\S* (raw )?tokens today</)
    // nothing at all at the header's right: no lone dash, and no title to explain it (#311 point 11)
    expect(none).not.toContain("group__tokens")
    expect(none).not.toContain("No agent you may see numbers of (own or trusted) states tokens today")
    expect(none).not.toContain("raw tokens")
  })

  it("shows a search's hits unfolded and writes nothing to the remembered folds", async () => {
    const { cards } = await fleet()
    const target = cards.find((c) => c.for === "carol")!
    // Everyone folds every group without an ask for the operator
    const quietly = await list({ scope: "everyone", prefs: { folded: { [`home:${target.home}`]: true } } })
    expect(quietly).not.toContain(target.name)
    const searched = await list({ scope: "everyone", query: "carol",
      prefs: { folded: { [`home:${target.home}`]: true } } })
    expect(searched).toContain(target.name)
    expect(searched).not.toContain('aria-expanded="false"')
    // a click on a header while searching changes nothing; without a search it folds
    const prefs = { ...DEFAULT_PREFS, scope: "everyone" as const, folded: { "home:~a": true } }
    expect(foldPatch(prefs, "~a", false, true)).toBeNull()
    expect(foldPatch(prefs, "~a", false, false)).toEqual({ folded: { "home:~a": false } })
  })

  it("adds the tool calls and the owner to the last column with the panel folded", async () => {
    const html = await list({ scope: "mine", panelFolded: true })
    expect(html).toContain("agents__row--wide")
    expect(html).toContain('<span title="tool calls of the last 24 hours">61 tool calls</span>')
    expect(html).toContain('title="the responsible human">dion<')
    // an agent whose presence states no posts (an older MCP server): those of the statistics
    const cards = (await fleet()).cards.map((c) => ({ ...c, posts24h: null, postCurve: null }))
    expect(await list({ cards, scope: "mine", panelFolded: true })).toContain("12 posts · 61 tool calls")
    // and without the bus, which hides the presence's number
    expect(await list({ scope: "mine", panelFolded: true, live: false })).toContain("12 posts · 61 tool calls")
  })

  it("shows the posts of own and trusted agents and of their home, whatever is searched (#1644)", async () => {
    const own = { ...(await fleet()).cards.find((c) => c.ownOrTrusted && c.state !== "offline")!, guests: [] }
    const curve = Array<number>(12).fill(1)
    const cards: AgentCard[] = [{ ...own, name: "one", posts24h: 5, postCurve: curve },
      { ...own, name: "two", posts24h: 7, postCurve: curve }, { ...own, name: "off", state: "offline", posts24h: null },
      { ...own, name: "strange", ownOrTrusted: false, posts24h: null, postCurve: null }]
    const numbers = (html: string) => [...html.matchAll(/<b>(\d+)<\/b> today/g)].map((m) => Number(m[1]))
    const at = { cards, asks: [], prefs: { folded: { [`home:${own.home}`]: false } } }
    expect(numbers(await list(at))).toEqual([12, 5, 7])
    expect(numbers(await list({ ...at, query: "two" }))).toEqual([12, 7])
    expect(numbers(await list({ ...at, by: "none" }))).toEqual([5, 7])  // no header, no home's number
    expect(numbers(await list({ ...at, by: "owner", prefs: { folded: { [`owner:${own.for}`]: false } } }))).toEqual([5, 7])
  })

  it("marks the open agent and shows 'waits on you' from the asks", async () => {
    const { cards, asks } = await fleet()
    const asker = asks.find((a) => a.forMe)!.by
    const html = await list({ scope: "everyone", selected: asker })
    expect(html.match(/agents__row--selected/g)?.length).toBe(1)
    expect(html).toContain('aria-current="true"')
    expect(html).toContain(">waits on you</span>")
    expect(cards.some((c) => c.name === asker)).toBe(true)
  })

  it("shows no 'waits on you' for an expired ask, and leaves the agent's state to the server (#1820)", async () => {
    const { cards, asks } = await fleet()
    const agent: AgentCard = { ...cards[0], state: "waiting", asksForOperator: 0 }
    const row = (end: Ask["end"]) => list({ cards: [agent], asks: [{ ...asks[0], by: agent.name, forMe: true, end }],
      prefs: { folded: { [`home:${agent.home}`]: false } } })
    expect(await row("open")).toContain(">waits on you</span>")
    const late = await row("expired")
    expect(late).not.toContain("waits on you")
    expect(late).not.toContain("for you")
    expect(late).toContain("pill--waiting")
  })

  it("leaves out what the API does not carry: no context, repo, branch or PR, no invented value", async () => {
    const { cards } = await fleet()
    const bare: AgentCard = { ...cards[0], ctx: null, project: "", branch: null, pr: null,
      lastPostAt: null, task: "a long task that the row cuts to one line" }
    const html = await list({ cards: [bare], asks: [], stats: false, scope: "everyone",
      prefs: { folded: { [`home:${bare.home}`]: false } } })
    expect(html).not.toContain("ctx__track")
    expect(html).not.toContain("agents__where")
    expect(html).not.toContain("chip--pr")
    expect(html).not.toContain("n/a")
    expect(html).toContain('title="a long task that the row cuts to one line"')
    expect(html).toContain(`<span title="${NO_LAST_POST}">Last post ${EMPTY}</span>`)
  })

  it("shows the context bar, the tokens of today and the PR when present", async () => {
    const html = await list({ scope: "mine" })
    expect(html).toContain("ctx__track")
    expect(html).toContain("14.7k today")
    expect(html).toContain('title="14.7k input-token equivalents in the last 24 hours (raw: 92.1k tokens)"')
    expect(html).toContain('<a class="chip chip--pr" href="https://github.com/dion/shop-api/pull/84"')
  })

  it("keeps the repository's name whole beside a branch, the owner yielding first (#201)", async () => {
    const { cards } = await fleet()
    const repo = "dion/shop-api"
    const branch = "feat/1768-remove-passkey-dialog-and-its-settings"
    const card: AgentCard = { ...cards[0], project: repo, branch, pr: null }
    const prefs = { folded: { [`home:${card.home}`]: false } }
    const html = await list({ cards: [card], asks: [], prefs })
    expect(html).toContain('<span class="agents__clip agents__repo">')
    expect(html).toContain('<span class="agents__repo-owner">dion/</span>')
    expect(html).toContain('<span class="agents__repo-name">shop-api</span>')
    expect(html).toContain(`<span class="agents__clip">${branch}</span>`)
    expect(html).toContain(`title="${repo} · ${branch}"`)   // the row's title still names both
    // a repository without an owner part has nothing to yield
    const bare = await list({ cards: [{ ...card, project: "shop-api" }], asks: [], prefs })
    expect(bare).toContain('<span class="agents__repo-name">shop-api</span>')
    expect(bare).not.toContain("agents__repo-owner")
  })

  it("carries no explaining text block under the list", async () => {
    const html = await list({})
    expect(html).not.toContain("Live from the agents")
    expect(html).not.toContain(NO_STATS_ROW)
  })
})

describe("the detail", () => {
  it("renders an agent's detail with its close button from the same data", async () => {
    const { cards, asks } = await fleet()
    const card = cards[0]
    const detail = renderToStaticMarkup(
      <Detail api={mockApi()} card={card} ask={null} asks={asks} onClose={noop} onFail={noop} />)
    expect(detail).toContain(card.name)
    expect(detail).toContain("Current task")
    expect(detail).toContain('aria-label="Close the detail"')
  })

  it("marks an agent's raw tokens as raw when its version states no split, in the row and the drawer", async () => {
    const noSplit = (rows: AgentStatsRow[]) => rows.map((r) => r.tok24hEq === null ? r : { ...r, tok24hEq: null })
    const html = await list({ scope: "mine", rows: noSplit })
    expect(html).toContain("92.1k raw today")
    expect(html).toContain("the version states no token split, so input-token equivalents are n/a")
    const { cards, asks } = await fleet()
    const stats = statsByAgent(noSplit(await mockApi().agentStats()))
    const drawer = renderToStaticMarkup(
      <Detail api={mockApi()} card={cards.find((c) => c.name === "agent-mac-ai-agent-bb8f09")!} ask={null}
        asks={asks} stats={stats} onClose={noop} onFail={noop} />)
    expect(drawer).toContain("<dt>Tokens (input-token equivalents)</dt>")
    expect(drawer).toMatch(/<dt>Tokens \(input-token equivalents\)<\/dt><dd[^>]*>n\/a<\/dd>/)
    expect(drawer).toContain("<dt>Tokens (raw)</dt><dd>92.1k</dd>")
  })

  it("shows the detail's Today block, or says plainly why there is none (#201)", async () => {
    const { cards, asks } = await fleet()
    const stats = statsByAgent(await mockApi().agentStats())
    const detail = (card: AgentCard, s: typeof stats) => renderToStaticMarkup(
      <Detail api={mockApi()} card={card} ask={null} asks={asks} stats={s} onClose={noop} onFail={noop} />)
    const own = cards.find((c) => c.name === "agent-mac-ai-agent-bb8f09")!
    const today = detail(own, stats)
    for (const fact of ["<dt>Tokens (raw)</dt><dd>92.1k</dd>",
      '<dt>Tokens (input-token equivalents)</dt><dd title="14.7k input-token equivalents in the last 24 hours (raw: 92.1k tokens)">14.7k</dd>', "<dt>Cache read</dt><dd>90k</dd>",
      "<dt>Cache write 5 m</dt><dd>n/a</dd>", "<dt>Posts</dt><dd>12</dd>",
      "<dt>Wakes</dt><dd>9</dd>", "<dt>Tool calls</dt><dd>61</dd>"]) {
      expect(today).toContain(fact)
    }
    const quiet = detail(cards.find((c) => c.name === "agent-mac-ai-agent-164534")!, stats)
    expect(quiet).toContain("<dt>Tokens (raw)</dt><dd>n/a</dd>")
    expect(quiet).toContain("<dt>Tokens (input-token equivalents)</dt><dd>n/a</dd>")
    expect(quiet).toContain("<dt>Posts</dt><dd>21</dd>")
    const other = cards.find((c) => !stats!.has(c.name))!
    expect(detail(other, null)).toContain("Not read yet.")
  })

  it("says only what is missing for an agent without a row, nothing for an offline one (#311 point 10)", async () => {
    const { cards, asks } = await fleet()
    const detail = (card: AgentCard) => renderToStaticMarkup(
      <Detail api={mockApi()} card={card} ask={null} asks={asks} stats={new Map()} onClose={noop} onFail={noop} />)
    const card: AgentCard = { ...cards[0], state: "working", ctx: null, lastPostAt: null }
    // #367: it could be an own agent before its first STATS part or another owner's: it says both
    expect(detail(card)).toContain('<p class="muted small">No numbers yet, or not yours to see</p>')
    expect(detail(card)).not.toContain(NO_STATS_ROW)
    // ctx and the last post go only on own or trusted agents' cards: the numbers are still to come
    for (const own of [{ ...card, ctx: 12 }, { ...card, lastPostAt: Date.now() }]) {
      expect(detail(own)).toContain('<p class="muted small">No numbers yet</p>')
    }
    const offline = detail({ ...card, state: "offline", ctx: 12 })
    expect(offline).toContain("pill--offline")
    expect(offline).not.toContain('aria-label="Today"')
    expect(offline).not.toContain("No numbers")
  })

  it("says plainly why a card shows no last post, never as silence (#201)", async () => {
    const { cards, asks } = await fleet()
    const carols = cards.find((c) => c.for === "carol")!  // the mock's agent of another owner
    expect(carols.lastPostAt).toBeNull()
    const detail = renderToStaticMarkup(
      <Detail api={mockApi()} card={carols} ask={null} asks={asks} onClose={noop} onFail={noop} />)
    expect(detail).toContain(`<dt>Last post</dt><dd><span class="muted small">${NO_LAST_POST}</span></dd>`)
    expect(detail).not.toContain("silent")
  })
})

describe("the state bar and the waiting pill (ADR-015 point 5)", () => {
  it("draws waiting first, in the server's order of the status groups", () => {
    expect(STATE_ORDER).toEqual(["waiting", "silent", "working", "listening", "idle", "offline", "other"])
    const html = renderToStaticMarkup(
      <StateBar states={{ offline: 1, working: 2, waiting: 1, idle: 1 }} total={5} />)
    const at = (k: string) => html.indexOf(`statebar__seg--${k}`)
    expect(at("waiting")).toBeGreaterThan(-1)
    expect(at("waiting")).toBeLessThan(at("working"))
    expect(at("working")).toBeLessThan(at("idle"))
    expect(at("idle")).toBeLessThan(at("offline"))
    expect(html).toContain('title="1 waiting, 2 working, 1 idle, 1 offline"')
  })

  it("shows a waiting agent's row with the waiting pill", async () => {
    const { cards } = await fleet()
    const waiting = cards.find((c) => c.state === "waiting")!
    expect(waiting).toBeDefined()
    const html = await list({ by: "home", scope: "everyone",
      prefs: { folded: { [`home:${waiting.home}`]: false } } })
    expect(html).toContain('class="pill pill--waiting"')
  })
})

describe("the list under the pointer (#367)", () => {
  const group = (key: string) => ({ key }) as Shown["group"]
  const card = (name: string) => ({ name }) as AgentCard
  const items = (order: [string, string[]][]): Shown[] =>
    order.map(([key, names]) => ({ group: group(key), cards: names.map(card), guests: [], folded: false }))
  const names = (shown: Shown[]) => shown.map((s) => `${s.group.key}:${s.cards.map((c) => c.name).join(",")}`)

  it("keeps the order it had when the pointer came, new rows last, gone rows gone", () => {
    const held = rankOf(items([["h1", ["a", "b"]], ["h2", ["c"]]]))
    // an ask opened: the server now puts h2 first and b before a; d is new, c left
    const now = items([["h2", ["d"]], ["h1", ["b", "a"]], ["h3", ["e"]]])
    expect(names(holdOrder(now, held))).toEqual(["h1:a,b", "h2:d", "h3:e"])
  })

  it("says one quiet home, two quiet homes", () => {
    expect(quietLabel(1, "home")).toBe("1 quiet home")
    expect(quietLabel(2, "owner")).toBe("2 quiet owners")
    expect(quietLabel(1, "repo")).toBe("1 quiet repo")
    expect(quietLabel(3, "none")).toBe("3 quiet groups")
  })

  it("holds while the pointer moves over the list, and lets go when it leaves or rests", () => {
    vi.useFakeTimers()
    try {
      const seen: Array<ReadonlyMap<string, number> | null> = []
      const rank = new Map([["g:h1", 0]])
      const h = orderHold((held) => seen.push(held), () => rank)
      h.onPointerEnter()
      expect(seen).toEqual([rank])
      vi.advanceTimersByTime(HOLD_IDLE_MS - 1)
      h.onPointerMove()  // a move renews the hold, sets nothing new
      vi.advanceTimersByTime(HOLD_IDLE_MS - 1)
      expect(seen).toEqual([rank])
      vi.advanceTimersByTime(1)  // resting: the server's order again
      expect(seen).toEqual([rank, null])
      h.onPointerMove()  // moving again holds the order it has now
      h.onPointerLeave()
      expect(seen).toEqual([rank, null, rank, null])
      h.onPointerLeave()  // nothing held: no change
      expect(seen).toHaveLength(4)
    } finally {
      vi.useRealTimers()
    }
  })

  it("is wired to the list's pointer events", () => {
    const src = sourceText("ui/AgentList.tsx")
    expect(src).toContain("onPointerEnter={hold.onPointerEnter} onPointerMove={hold.onPointerMove} onPointerLeave={hold.onPointerLeave}")
    expect(src).toContain("useEffect(() => hold.stop, [hold])")
  })
})

describe("grouped by version (#1409)", () => {
  const versions = ["0.131.0", "0.99.0", ""]

  it("goes oldest first, the unknown ones on top", async () => {
    const { cards } = await fleet()
    const three = versions.map((version, i) => ({ ...cards[i], version }))
    const html = await list({ cards: three, asks: [], by: "version", scope: "everyone" })
    const at = ["Version unknown", "v0.99.0", "v0.131.0"].map((label) => html.indexOf(`title="${label}"`))
    expect(at[0]).toBeGreaterThan(-1)
    expect(at).toEqual([...at].sort((a, b) => a - b))
    expect(html).not.toContain("older than")
    expect(html).toContain(">Version</button>")
  })

  it("notes a group older than the pinned release, as the server says", async () => {
    const html = await list({ by: "version", patch: (answer) => ({ ...answer,
      groups: answer.groups.map((g) => ({ ...g, olderThan: "v0.131.0" })) }) })
    expect(html).toContain("older than v0.131.0")
  })
})

describe("the lights in the list (#1644)", () => {
  const count = (html: string, what: string) => html.split(what).length - 1
  const LIT = 'class="led led--lit"'

  it("shows a lit agent and its home, and a home's light only when grouped by home", async () => {
    const { cards } = await fleet()
    const own = cards.find((c) => c.ownOrTrusted)!
    const folded = { [`home:${own.home}`]: false, "none:": false }
    const byHome = await list({ cards, lit: [own.name], prefs: { folded } })
    expect(count(byHome, LIT)).toBe(2)
    const head = byHome.slice(byHome.lastIndexOf('class="group__head"', byHome.indexOf(LIT)), byHome.indexOf(LIT))
    expect(byHome.slice(byHome.indexOf(LIT)).indexOf(`>${own.home}<`)).toBeLessThan(200)
    expect(head).not.toContain("</button>")
    expect(count(await list({ cards, lit: [own.name], by: "none" }), LIT)).toBe(1)
  })

  it("shows no light in any grouping without an event, and none at all for others' agents", async () => {
    const { cards } = await fleet()
    for (const by of ["home", "repo", "owner", "host", "version", "none"] as const) {
      expect(await list({ cards, by })).not.toContain(LIT)
    }
    const theirs = cards.map((c) => ({ ...c, ownOrTrusted: false }))
    const html = await list({ cards: theirs, lit: cards.map((c) => c.name), by: "none" })
    expect(html).not.toContain(LIT)
    expect(count(html, 'class="led led--none"')).toBe(theirs.length)
  })

  it("stands before the name in the detail, and is absent for others' agents", async () => {
    const { cards } = await fleet()
    const detail = (light: "lit" | "none") => renderToStaticMarkup(
      <Detail api={mockApi()} card={cards[0]} ask={null} asks={[]} light={light} onClose={noop} onFail={noop} />)
    expect(detail("lit")).toMatch(/class="detail__title"><span class="led led--lit" role="img" aria-label="activity just now"/)
    expect(detail("none")).not.toContain('class="led')
  })
})

describe("the list's density: Condensed and Detailed", () => {
  /** One card with everything the row can hold, so that both densities are pinned on it. */
  async function full(): Promise<AgentCard> {
    const { cards } = await fleet()
    return { ...cards[0], name: "agent-full", alias: "agent-full-alias", displayName: "agent-full-alias",
      statedName: "agent-full", nameShared: true, crown: false, roles: undefined, ctx: 62,
      task: "write the condensed row and its test", project: "acme/bus", branch: "fix/0134-list-density",
      pr: { number: 1930, url: "https://example.invalid/pr" },
      for: "dembaca", harness: "claude-code", model: "opus", background: { subagents: 2, jobs: 1 } }
  }

  it("offers the two densities beside Group by, and says which one is chosen", async () => {
    const one = await full()
    const detailed = await list({ cards: [one], asks: [], prefs: { density: "detailed" } })
    // no visible label (the draft has none); the group says what it is all the same
    expect(detailed).toContain('aria-label="List"')
    expect(detailed).not.toContain('seg__label">List<')
    expect(detailed).toContain('>Condensed</button>')
    expect(detailed).toContain('aria-pressed="true" class="seg__btn seg__btn--on">Detailed</button>')
    expect(detailed).toContain('aria-pressed="false" class="seg__btn">Condensed</button>')
    const condensed = await list({ cards: [one], asks: [], prefs: { density: "condensed" } })
    expect(condensed).toContain('aria-pressed="false" class="seg__btn">Detailed</button>')
    expect(condensed).toContain('aria-pressed="true" class="seg__btn seg__btn--on">Condensed</button>')
    // no stored choice is the list as it was
    expect(await list({ cards: [one], asks: [] }))
      .toContain('aria-pressed="true" class="seg__btn seg__btn--on">Detailed</button>')
  })

  it("draws one line in Condensed: light, name with its marks, status, context, the task cut, today's posts", async () => {
    // no alias, so that the shared mark stands as the server states it (#199)
    const one = { ...(await full()), alias: "" }
    const html = await list({ cards: [one], asks: [], prefs: { density: "condensed", folded: { [`home:${one.home}`]: false } } })
    const at = html.indexOf('<li class="agents__row agents__row--condensed')
    expect(at).toBeGreaterThan(-1)
    const row = html.slice(at, html.indexOf("</li>", at) + 5)
    expect(row).toContain('class="led')
    expect(row).toContain('>agent-full</button>')
    expect(row).toContain("shared name")
    expect(row).toContain('class="pill pill--')
    expect(row).toContain('class="ctx"')
    expect(row).toContain('title="write the condensed row and its test"')
    expect(row).toContain('>write the condensed row and its test</span>')
    // the id beside the name stands in no column: the name's tooltip carries it
    expect(row).not.toContain("agent-full-alias</span>")
    expect(row).toContain('title="agent-full · another agent states this name too: not confirmed"')
    // today's posts are the number alone, without the curve of the last hour
    expect(row).toContain("</b> today")
    expect(row).not.toContain("class=\"spark\"")
    // and nothing of what "Detailed" alone shows
    expect(row).not.toContain("agents__model")
    expect(row).not.toContain("agents__where")
    expect(row).not.toContain("tool calls")
    expect(row).not.toContain("acme/bus")
    expect(row).not.toContain("2 subagents")
  })

  it("says in the status word's tooltip what the column may cut: the whole text with its duration", async () => {
    const one: AgentCard = { ...(await full()), state: "silent", untakenSince: Date.now() - 20 * 60_000 }
    const html = await list({ cards: [one], asks: [], prefs: { density: "condensed", folded: { [`home:${one.home}`]: false } } })
    const at = html.indexOf('<li class="agents__row agents__row--condensed')
    const row = html.slice(at, html.indexOf("</li>", at) + 5)
    expect(row).toContain('title="no response · 20 min">no response · 20 min</span>')
    // the readable name with the bus id, since the id stands in no column here
    expect(row).toContain('title="agent-full-alias · agent-full"')
  })

  it('keeps "Detailed" exactly as it was: the same markup and classes for a card with everything on it', async () => {
    const one = await full()
    const html = await list({ cards: [one], asks: [], prefs: { density: "detailed", folded: { [`home:${one.home}`]: false } } })
    const row = html.slice(html.indexOf("<li"), html.indexOf("</li>") + 5)
    expect(row).toBe(DETAILED_ROW)
  })
})

// The detailed row of a card with everything on it, as the list drew it before the density
// switch: pinned byte for byte, so that "Detailed" cannot drift while "Condensed" grows. The card
// carries no role, so that a role's wording — its own tests' matter — leaves this pin alone.
// The repository's span is the one of #201 (owner and name apart), which this chain brings.
const DETAILED_ROW =
  '<li class="agents__row" data-agent="agent-full"><div class="agents__who"><span class="agen' +
  'ts__name"><span class="led" aria-hidden="true"></span><button type="button" class="linkish' +
  ' mono agents__clip" title="agent-full">agent-full-alias</button><span class="mono muted sm' +
  'all" title="agent-full">agent-full-alias</span><span class="chip chip--for-me">waits on yo' +
  'u</span></span><span class="agents__model agents__clip" title="Claude Code · opus">Claude ' +
  'Code · opus</span><span class="agents__ctxline"><span class="ctx" title="context 62 %"><sp' +
  'an class="ctx__track"><span class="ctx__fill" style="width:62%"></span></span><span class=' +
  '"ctx__text">62 %</span></span></span></div><div class="agents__status" title="waiting · 2 ' +
  'subagents, 1 background job · waits on you"><span class="pill pill--waiting">waiting</span' +
  '><span class="muted small">2 subagents, 1 background job</span><span class="muted small">L' +
  'ast post 2 min</span></div><div class="agents__work"><span class="agents__where mono small' +
  ' muted" title="acme/bus · fix/0134-list-density · #1930"><span class="agents__clip agents__repo"><span class="agents__repo-owner">acme/</span>' +
  '<span class="agents__repo-name">bus</span></span><span class="agents__clip">fix/0134-list-density</span><span class="chip chip--pr' +
  '">#1930</span></span><span class="agents__task-text" title="write the condensed row and it' +
  's test">write the condensed row and its test</span></div><div class="agents__today small m' +
  'uted"><span class="count" title="posts today · last hour"><svg class="spark" width="62" he' +
  'ight="18" role="img" aria-label="posts in the last hour"><polygon points="2,17 2.0,12.8 7.' +
  '3,3.0 12.5,6.3 17.8,6.3 23.1,9.5 28.4,3.0 33.6,9.5 38.9,12.8 44.2,3.0 49.5,12.8 54.7,12.8 ' +
  '60.0,12.8 60,17" fill="currentColor" opacity=".13"></polygon><polyline points="2.0,12.8 7.' +
  '3,3.0 12.5,6.3 17.8,6.3 23.1,9.5 28.4,3.0 33.6,9.5 38.9,12.8 44.2,3.0 49.5,12.8 54.7,12.8 ' +
  '60.0,12.8" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"></' +
  'polyline><circle cx="60.0" cy="12.8" r="2" fill="currentColor"></circle></svg><span><svg x' +
  'mlns="http://www.w3.org/2000/svg" width="13" height="13" viewBox="0 0 24 24" fill="none" s' +
  'troke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class' +
  '="lucide lucide-message-square" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a' +
  '2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path></svg> <b>46</b> today</span></span></div></li>'
