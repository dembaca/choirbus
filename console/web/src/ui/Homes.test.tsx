import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { AgentCard, HomeAct, HomeRecord, HomesAnswer } from "../api/types"
import { NAV, VIEW_LABEL, TopBar } from "./TopBar"
import { asPlace, placeOfSearch } from "../nav"
import { AdminLater, ADMIN_TEXT, noAgentsText, adHocOf, agentCounts, agentsText, CoordinationSettings, DebugSection, countText, CreateForm, Homes,
  HomeActions, HomeRow, homeDirty, MembersSetting, Inbox, chatPeopleLine, mandateEnd, mandateLook, OwnedRows, retiredText, taskHomes, ago, OFF_TEXT, PurposeSetting, RETIRE_TEXT, personName, Tabs, YourHomes } from "./Homes"
import { OtherHomes } from "./TrustFollow"
import { hitOf, openAfterClick, type Hit } from "./homeClose"
import { mockApi } from "../api/mock"

type Props = { children?: ReactNode; [k: string]: unknown }

/** Every host element of a tree of hook-free components, the components called. */
function hostElements(node: ReactNode, out: ReactElement<Props>[] = []): ReactElement<Props>[] {
  if (Array.isArray(node)) { node.forEach((n) => hostElements(n as ReactNode, out)); return out }
  if (!isValidElement(node)) return out
  const el = node as ReactElement<Props>
  if (typeof el.type === "function") {
    return hostElements((el.type as (p: Props) => ReactNode)(el.props), out)
  }
  out.push(el)
  return hostElements(el.props.children, out)
}

function button(tree: ReactNode, label: string): ReactElement<Props> {
  const found = hostElements(tree).find((e) => e.type === "button" && e.props["aria-label"] === label)
  if (!found) throw new Error(`no button ${label}`)
  return found
}

const names = { "u-dion-0001": "dion", "u-ann-0002": "ann" }
const home = (over: Partial<HomeRecord> = {}): HomeRecord =>
  ({ name: "alpha", owner: "u-dion-0001", public: false, members: ["u-ann-0002"],
     bindings: { mattermost: "alpha" }, ...over })
const noop = () => {}

describe("the top bar", () => {
  const bar = (homesOnly?: boolean) => renderToStaticMarkup(
    <TopBar view="homes" setView={noop} openAsks={3} forMe={1} conn="live" operator="ann"
      theme="light" onToggleTheme={noop} homesOnly={homesOnly} />)
  it("shows only Homes, no badge and no stream state for a person who is not an operator", () => {
    const html = bar(true)
    const menu = html.slice(html.indexOf('aria-label="Views"'), html.indexOf("</nav>"))
    expect(menu.match(/class="topbar__link/g)?.length).toBe(1)
    expect(menu).toContain(">Manage<")
    for (const gone of ["Agents", "Asks", "Progress", "Stats"]) expect(menu).not.toContain(`>${gone}<`)
    expect(html).not.toContain("topbar__badge")
    expect(html).not.toContain("topbar__conn")
    expect(html).toContain('aria-label="Choirbus, the homes"')
  })
  it("shows five tabs for an operator, Manage before Stats and Stats last", () => {
    const html = bar()
    const menu = html.slice(html.indexOf('aria-label="Views"'), html.indexOf("</nav>"))
    expect(menu.match(/class="topbar__link/g)?.length).toBe(5)
    expect(menu.indexOf(">Manage<")).toBeLessThan(menu.indexOf(">Stats<"))
    expect(NAV[NAV.length - 1]).toBe("stats")
    expect(NAV.map((v) => VIEW_LABEL[v])).toEqual(["Agents", "Asks", "Progress", "Manage", "Stats"])
    expect(html).toContain("topbar__badge")
    expect(VIEW_LABEL.homes).toBe("Manage")
  })
})

describe("nav", () => {
  it("accepts ?view=homes", () => {
    expect(placeOfSearch("?view=homes")).toEqual({ view: "homes" })
    expect(asPlace({ view: "homes" })).toEqual({ view: "homes" })
  })
})

describe("the Homes page", () => {
  it("says when it is off", () => {
    const html = renderToStaticMarkup(<Homes api={mockApi()} me={{
      username: "ann", displayName: "ann", groups: [], build: { version: null, revision: null }, homes: false }} />)
    expect(html).toContain(OFF_TEXT.replace(/'/g, "&#x27;"))
  })

  const row = (h: HomeRecord, over: { agents?: number; open?: boolean; onAct?: (b: HomeAct) => void; ok?: boolean } = {}) =>
    <HomeRow home={h} names={names} agents={over.agents} open={over.open ?? false} onEdit={noop}
      onAct={over.onAct ?? noop} confirm={() => over.ok ?? true}><span>the forms</span></HomeRow>

  it("lists an own home as a compact row: state chip, members, the four summary cells", () => {
    const html = renderToStaticMarkup(row(home({ halt: { by: "u-ann-0002", admin: true, at: 1, why: "audit" } }), { agents: 3 }))
    expect(html).toContain("homes-chip--wait")
    expect(html).toContain("halted: audit (by an administrator)")
    expect(html).toContain("1 member")
    expect(html).toContain("3 agents")
    expect(html).toMatch(/Chat mirror.*homes-dot--on.*Mattermost/)
    expect(html).toMatch(/Chat mirror.*Tasks from<\/span><span class="home-row__value">Coordinator</)
    for (const t of ["Edit", "Remove"]) expect(html).toContain(`title="${t}" aria-label="${t} alpha"`)
    expect(html).not.toContain("the forms")
    expect(personName({}, "0123456789abcdef")).toBe("01234567…")
  })

  it("says \"No coordinator\" under \"Tasks from\" where the switch stands so (RT-6.62 step 2)", () => {
    const html = renderToStaticMarkup(<HomeRow home={home()} names={names} noCoordinator open={false} onEdit={noop} onAct={noop} confirm={() => true} />)
    expect(html).toContain('<span class="home-row__label">Tasks from</span><span class="home-row__value">No coordinator</span>')
  })

  it("shows a mandate's home without a coordinator as just that: no coordinator of it, date, Renew or Remove", () => {
    for (const until of ["2026-12-01", "2999-01-01"]) {
      const h = home({ agents: { mandate: { home: "ops", until, by: "dion", at: "2026-11-25T00:00:00Z" } } })
      const html = renderToStaticMarkup(<HomeRow home={h} names={names} noCoordinator open={false} onEdit={noop} onAct={noop} confirm={() => true} />)
      expect(html).toContain('<span class="home-row__label">Tasks from</span><span class="home-row__value">No coordinator</span></div>')
      for (const gone of ["of ops", "the mandate of", "homes-mandate", "until "]) expect(html).not.toContain(gone)
    }
  })

  it("says when a home carries no agents (#855)", () => {
    expect(noAgentsText(home({ public: false, members: ["a"] }))).toBeNull()
    expect(noAgentsText(home({ public: true, members: [] }))).toBeNull()
    expect(noAgentsText(home({ public: false, members: [] }))).toContain("the owner's neither")
    expect(noAgentsText(home({ halt: { why: "x", by: "a", at: "t" } } as Partial<HomeRecord>))).toBe("carries no agents")
    expect(noAgentsText(home({ retired: { by: "a", at: "t" } } as Partial<HomeRecord>))).toBe("carries no agents")
    expect(noAgentsText(home({ public: false, members: [], bindings: {} }))).not.toBeNull()
    expect(renderToStaticMarkup(row(home({ public: false, members: [] })))).toContain("no members: no agent can join")
    expect(renderToStaticMarkup(row(home({ public: false, members: ["a"], bindings: {} })))).not.toContain("carries no agents")
  })

  it("shows the summary of the agent settings and no chat channel", () => {
    const html = renderToStaticMarkup(row(home({ bindings: {}, agents: {
      mandate: { home: "ops", until: "2026-12-20", by: "dion", at: "x" } } })))
    expect(html).toContain("no chat channel")
    expect(renderToStaticMarkup(row(home({ purpose: "the shop's checkout" })))).toContain("the shop&#x27;s checkout")
    expect(html).not.toContain("homes-dot--on")
    expect(html).not.toContain("Ask mode")
    expect(html).toMatch(/aria-label="Coordinator">👑<\/span> of ops<\/span>.*>until 2026-12-20</)
    expect(html).toContain("homes-chip--ok")
    expect(html).not.toContain("agent")
  })

  it("marks a mandate's end amber in its last 7 days (#1493)", () => {
    const at = new Date().toISOString()
    const inDays = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 10)
    const of = (until: string) => renderToStaticMarkup(row(home({ agents: { mandate: { home: "ops", until, by: "dion", at } } })))
    expect(of(inDays(3))).toMatch(/class="term-soon">.*until \d+ \w+</)
    expect(of(inDays(20))).not.toContain("term-soon")
    expect(of(inDays(20))).toContain(`>until ${inDays(20)}<`)
  })

  it("marks a mandate's end with one mark only: the clock on the days before, the hourglass in its last 24 h (#1493, #1264)", () => {
    const at = new Date().toISOString()
    const inDays = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 10)
    const of = (until: string) => renderToStaticMarkup(row(home({ agents: { mandate: { home: "ops", until, by: "dion", at } } })))
    const days = of(inDays(3))
    expect(days).toContain('class="term-soon"')
    expect(days).not.toContain("homes-mandate--soon")
    const last = of(inDays(1))
    expect(last).toContain("homes-mandate--soon")
    expect(last).not.toContain("term-soon")
    expect(last).toContain(`>until ${inDays(1)}<`)
  })

  it("opens the forms below the row on Edit", () => {
    const html = renderToStaticMarkup(row(home(), { open: true }))
    expect(html).toContain('aria-expanded="true"')
    expect(html).toContain("home-row__edit")
    expect(html).toContain("the forms")
  })

  it("removes (retires) a home only when confirmed", () => {
    const sent: HomeAct[] = []
    ;(button(row(home(), { onAct: (b) => sent.push(b) }), "Remove alpha").props.onClick as () => void)()
    ;(button(row(home(), { onAct: (b) => sent.push(b), ok: false }), "Remove alpha").props.onClick as () => void)()
    expect(sent).toEqual([{ act: "retire", home: "alpha" }])
    expect(RETIRE_TEXT).toContain("cannot be undone")
  })

  it("shows no actions and no forms for a retired home, and the offer out", () => {
    const retired = renderToStaticMarkup(row(home({ retired: { by: "u-dion-0001", admin: false, at: 1 } }), { open: true }))
    expect(retired).toContain("homes-chip--idle")
    expect(retired).toContain(">retired<")
    expect(retired).not.toContain("<button")
    expect(retired).not.toContain("the forms")
    const offered = renderToStaticMarkup(row(home({ offer: { to: "u-ann-0002", by: "u-dion-0001", at: 1 } })))
    expect(offered).toContain("offered to ann")
  })

  it("says how many homes count against the limit", () => {
    expect(countText(3, 5)).toBe("3 of 5 · you are the owner")
    expect(countText(5, 5)).toContain("5 of 5: the limit, a retired home counts until its term ends")
    expect(countText(0, 0)).toContain("creating homes is off")
    expect(countText(undefined, undefined)).toBe("you are the owner")
  })

  it("offers New home under the limit, holds it back at the limit, and drops it while creating is off", () => {
    const card = (limit: number | undefined, held: number | undefined, newOpen = true) => renderToStaticMarkup(
      <YourHomes data={{ owned: [], offered: [], names: {}, join: {}, limit, held }} newOpen={newOpen} onNew={noop}
        form={<span>the form</span>} />)
    const under = card(5, 3)
    expect(under).toMatch(/<button[^>]*aria-expanded="true"[^>]*>New home</)
    expect(under).not.toMatch(/<button[^>]*disabled[^>]*>New home</)
    expect(under).toContain("the form")
    expect(under).toContain("You own no home yet.")
    const full = card(5, 5)
    expect(full).toMatch(/<button[^>]*disabled[^>]*>New home</)
    expect(full).not.toContain("the form")
    const off = card(0, 0)
    expect(off).not.toContain("New home")
    expect(off).not.toContain("the form")
    const older = card(undefined, undefined, false)
    expect(older).toContain(">New home<")
    expect(older).toContain("you are the owner")
    expect(renderToStaticMarkup(<YourHomes data={null} newOpen={false} onNew={noop} form={null} />)).toContain("Loading…")
  })

  it("counts a home's live agents from the cards, offline ones left out; nothing without cards", () => {
    const card = (home: string, state: AgentCard["state"]) => ({ home, state }) as AgentCard
    // the server's cards carry the bare channel (fleet.home_of); the mock writes "~": both count
    const count = agentCounts([card("alpha", "working"), card("alpha", "offline"), card("~alpha", "idle"), card("beta", "waiting")])!
    expect([count("alpha"), count("beta"), count("gamma"), count("~beta")]).toEqual([2, 1, 0, 1])
    expect(agentCounts(undefined)).toBeUndefined()
    expect([agentsText(0), agentsText(1), agentsText(4), agentsText(undefined)]).toEqual(["no agent yet", "1 agent", "4 agents", null])
  })

  it("shows a home's ad-hoc from its cards and who still wears the crown there (RT-6.62 step 10)", () => {
    const card = (over: Partial<AgentCard>) => ({ home: "alpha", state: "idle", displayName: "x", ...over }) as AgentCard
    expect(adHocOf(undefined, "alpha")).toBeNull()
    expect(adHocOf([card({}), card({ home: "beta", pattern: "ad-hoc" }), card({ state: "offline", pattern: "ad-hoc" })], "alpha")).toBeNull()
    expect(adHocOf([card({ pattern: "ad-hoc" })], "~alpha")).toEqual({})
    const adHoc = adHocOf([card({ pattern: "ad-hoc" }), card({ displayName: "old-one", crownDespiteAdHoc: true })], "alpha")
    expect(adHoc).toEqual({ crowned: "old-one" })
    const row = (over: { adHoc?: { crowned?: string } | null }) => renderToStaticMarkup(
      <HomeRow home={home()} names={names} open={false} onEdit={noop} onAct={noop} confirm={() => false} {...over} />)
    expect(row({ adHoc })).toContain(">No coordinator<")
    expect(row({ adHoc })).toContain("still old-one")
    expect(row({ adHoc: {} })).not.toContain("still ")
    expect(row({})).not.toContain("No coordinator")
  })

  it("lists the homes she belongs to, read-only, with the owner's name and a closed state (#927)", () => {
    const html = renderToStaticMarkup(<OtherHomes names={{ "sub-carol": "carol" }}
      member={[{ name: "mine", owner: "sub-carol", state: "active" }, { name: "old", owner: "sub-x", state: "halted" }]} />)
    expect(html).toContain("Homes of other people")
    expect(html).toContain("mine")
    expect(html).toContain("Owner carol")
    expect(html).toContain("Owner unknown")
    expect(html).toContain(">halted<")
    expect(html).not.toContain("<button")
    // the owner's notes about a home that carries no agents are not the member's to see (#855, the read of #1041)
    expect(html).not.toContain("carries no agents")
    expect(html).not.toContain("no members")
    expect(renderToStaticMarkup(<OtherHomes names={{}} member={[]} />)).toBe("")
  })

  it("says how long ago in the unit that fits", () => {
    expect([ago(5_000), ago(90_000), ago(2 * 3600_000)]).toEqual(["5 s ago", "2 min ago", "2 h ago"])
  })

  it("shows the Administration tab to an operator only, and a member the Yours page alone (#927)", () => {
    const me = (operator: boolean) => ({ username: "ann", displayName: "ann", groups: [], operator,
      build: { version: null, revision: null } })
    expect(renderToStaticMarkup(<Homes api={mockApi()} me={me(true)} />)).toContain("Administration")
    const member = renderToStaticMarkup(<Homes api={mockApi()} me={me(false)} />)
    expect(member).not.toContain("Administration")
    expect(member).not.toContain('role="tablist"')
  })

  it("has the Yours and Administration tabs, Administration saying it comes later", () => {
    const picked: string[] = []
    const tabs = <Tabs tab="yours" onTab={(t) => picked.push(t)} />
    const html = renderToStaticMarkup(tabs)
    expect(html).toContain('role="tablist"')
    expect(html).toMatch(/aria-selected="true"[^>]*>Yours</)
    const admin = hostElements(tabs).find((e) => e.type === "button" && e.props.children === "Administration")!
    ;(admin.props.onClick as () => void)()
    expect(picked).toEqual(["administration"])
    const later = renderToStaticMarkup(<AdminLater />)
    expect(later).toContain(">later<")
    expect(later).toContain(ADMIN_TEXT.replace(/'/g, "&#x27;"))
  })

  it("shows the inbox with who offers and the owner", () => {
    const html = renderToStaticMarkup(
      <Inbox offered={[home({ name: "beta", offer: { to: "u-ann-0002", by: "u-dion-0001", at: 1 } })]}
        names={names} onAct={noop} />)
    expect(html).toContain("Offered to you")
    expect(html).toContain("Offered by dion")
    expect(html).toContain("Owner dion")
    expect(html).toContain(">Accept<")
    expect(html).toContain(">Decline<")
  })

})

describe("Add agent on the Homes page", () => {
  it("has no join URL cards, but the buttons call onAddAgent with the home", () => {
    const me = { username: "ann", displayName: "ann", groups: [], build: { version: null, revision: null },
      join: { url: "https://c.example/join?owner=ann", record: null, commands: ["x"], base: "b", owner: "ann" } }
    const calls: string[] = []
    const page = renderToStaticMarkup(<Homes api={mockApi()} me={me} onAddAgent={(h) => calls.push(h)} />)
    expect(page).not.toContain("Add agents to")
    expect(page).not.toContain("https://c.example/join")
    expect(page).toContain('aria-label="Add agent"')
    const tree = <HomeRow home={home()} names={names} open={false} onEdit={noop} onAct={noop} confirm={() => true}
      onAddAgent={(h) => calls.push(h)} />
    ;(button(tree, "Add agent to alpha").props.onClick as () => void)()
    expect(calls).toEqual(["alpha"])
  })
})

describe("what the buttons post", () => {
  it("adds members by username and removes one by id with its ×, none on the owner", () => {
    const sent: HomeAct[] = []
    const h = home({ members: ["u-dion-0001", "u-ann-0002", "u-gone-without-a-name"] })
    const tree = <MembersSetting home={h} names={names} draft={{ members: "ann, bob  cy", why: "", to: "" }} setDraft={noop}
      onAct={(b) => { sent.push(b) }} />
    const click = (label: string) => { (button(tree, label).props.onClick as () => void)() }
    click("Add members to alpha"); click("Remove ann from alpha"); click("Remove u-gone-w… from alpha")
    expect(sent).toEqual([
      { act: "members", home: "alpha", add_names: ["ann", "bob", "cy"] },
      { act: "members", home: "alpha", remove: ["u-ann-0002"] },
      { act: "members", home: "alpha", remove: ["u-gone-without-a-name"] },
    ])
    const html = renderToStaticMarkup(tree)
    expect(html).toContain(">dion</span></li>")              // the owner's chip has no ×
    expect(html).not.toContain("Remove dion from alpha")
  })
  it("shows only the member count in the row", () => {
    const row = (members: string[]) => renderToStaticMarkup(
      <HomeRow home={home({ members })} names={names} open={false} onEdit={noop} onAct={noop} confirm={() => true} />)
    expect(row(["u-ann-0002"])).toContain(">1 member<")
    expect(row(["u-dion-0001", "u-ann-0002"])).toContain(">2 members<")
    expect(row(["u-ann-0002"])).not.toContain(">ann<")
  })

  const run = (h: HomeRecord, draft = { members: "ann, bob  cy", why: " too loud ", to: " bob " }) => {
    const sent: HomeAct[] = []
    const tree = <HomeActions home={h} draft={draft} setDraft={noop} onAct={(b) => { sent.push(b) }} />
    return { sent, click: (label: string) => { (button(tree, label).props.onClick as () => void)() } }
  }

  it("halts with the reason and hands over; retiring is the row's Remove", () => {
    const r = run(home())
    r.click("Halt alpha"); r.click("Hand alpha over")
    expect(r.sent).toEqual([
      { act: "halt", home: "alpha", why: "too loud" },
      { act: "handover", home: "alpha", to: "bob" },
    ])
    expect(() => r.click("Retire alpha")).toThrow()
    const bare = run(home(), { members: "", why: "", to: "" })
    bare.click("Halt alpha")
    expect(bare.sent).toEqual([{ act: "halt", home: "alpha" }])
  })
  it("lifts a halt of the owner's own, not an administrator's, and withdraws an offer", () => {
    const own = run(home({ halt: { by: "u-dion-0001", admin: false, at: 1 } }))
    own.click("Lift the halt of alpha")
    expect(own.sent).toEqual([{ act: "lift", home: "alpha" }])
    const admin = run(home({ halt: { by: "u-ann-0002", admin: true, at: 1 } }))
    expect(() => admin.click("Lift the halt of alpha")).toThrow()
    const out = run(home({ offer: { to: "u-ann-0002", by: "u-dion-0001", at: 1 } }))
    out.click("Withdraw the offer of alpha")
    expect(out.sent).toEqual([{ act: "withdraw", home: "alpha" }])
  })
  it("accepts and declines an offered home", () => {
    const sent: HomeAct[] = []
    const tree = <Inbox offered={[home({ name: "beta" })]} names={names} onAct={(b) => { sent.push(b) }} />
    ;(button(tree, "Accept beta").props.onClick as () => void)()
    ;(button(tree, "Decline beta").props.onClick as () => void)()
    expect(sent).toEqual([{ act: "accept", home: "beta" }, { act: "decline", home: "beta" }])
  })
  it("creates a home with or without Mattermost and a purpose, only for a valid name and purpose", () => {
    const sent: HomeAct[] = []
    const submit = (name: string, mattermost: boolean, purpose = "") => {
      const tree = <CreateForm name={name} purpose={purpose} mattermost={mattermost} onName={noop} onMattermost={noop}
        onAct={(b) => { sent.push(b) }} />
      const form = hostElements(tree).find((e) => e.type === "form")!
      ;(form.props.onSubmit as (e: { preventDefault: () => void }) => void)({ preventDefault: noop })
    }
    submit("alpha", false); submit("alpha", true); submit("Bad Name", false)
    submit("alpha", true, "  the lab's notes "); submit("alpha", false, "   "); submit("alpha", false, "two\nlines")
    submit("alpha", false, "x".repeat(201))
    expect(sent).toEqual([
      { act: "create", name: "alpha" },
      { act: "create", name: "alpha", bridges: ["mattermost"] },
      { act: "create", name: "alpha", purpose: "the lab's notes", bridges: ["mattermost"] },
      { act: "create", name: "alpha" },
    ])
  })
  it("sets and clears a home's description, behind Edit", () => {
    const run = (h: HomeRecord, purpose?: string) => {
      const sent: HomeAct[] = []
      const tree = <PurposeSetting home={h} draft={{ members: "", why: "", to: "", purpose }} setDraft={noop}
        onAct={(b) => { sent.push(b) }} />
      const save = button(tree, "Save the description of alpha")
      return { sent, save, click: () => { (save.props.onClick as () => void)() } }
    }
    const typed = run(home(), "  checkout  ")
    typed.click()
    expect(typed.sent).toEqual([{ act: "purpose", home: "alpha", purpose: "checkout" }])
    const cleared = run(home({ purpose: "old" }), "")
    cleared.click()
    expect(cleared.sent).toEqual([{ act: "purpose", home: "alpha", purpose: "" }])
    expect(run(home({ purpose: "same" })).save.props.disabled).toBe(true)
    expect(run(home(), "a\tb").save.props.disabled).toBe(true)
    // the same rule as the login service and the console server: code points, Cc only
    expect(run(home(), "a\u00a0b\u200dc").save.props.disabled).toBe(false)
    expect(run(home(), "😀".repeat(200)).save.props.disabled).toBe(false)
    expect(run(home(), "😀".repeat(201)).save.props.disabled).toBe(true)
  })
})

describe("Coordination Settings and Debug", () => {
  const NOW = Date.parse("2026-12-08T09:30:00Z")
  const set: HomeRecord["agents"] = {
    mandate: { home: "ops", until: "2026-12-20", note: "ship it", by: "dion", at: "2026-12-08T09:05:00Z" },
    debug: { categories: ["wake", "asks"], until: "2026-12-08T10:00:00Z", by: "dion", at: "2026-12-08T09:00:00Z" },
  }
  const run = (h: HomeRecord, draft = {}) => {
    const sent: HomeAct[] = []
    const p = { home: h, draft, onAct: (b: HomeAct) => { sent.push(b) }, now: NOW }
    const tree = <><CoordinationSettings {...p} /><DebugSection {...p} /></>
    return { sent, tree, click: (label: string) => { (button(tree, label).props.onClick as () => void)() } }
  }

  const both = (h: HomeRecord, now = NOW) => renderToStaticMarkup(
    <><CoordinationSettings home={h} onAct={noop} now={now} /><DebugSection home={h} onAct={noop} now={now} /></>)

  it("shows the current settings, who set them and when", () => {
    const html = both(home({ agents: set }))
    expect(html).not.toContain("Ask mode")
    expect(html).toContain('<span class="homes-setting__now" title="set by dion">Accept tasks from')
    expect(html).toContain('Debug: wake, asks until 2026-12-08T10:00:00Z (<span title="2026-12-08T09:00:00Z">set by dion</span>)')
    expect(html).toContain("End mandate")
    expect(html).not.toContain("<details open")               // Debug is folded until asked for
  })
  it("shows no debug once it has run out, and nothing set for a bare home", () => {
    const late = both(home({ agents: set }), Date.parse("2026-12-08T11:00:00Z"))
    expect(late).toContain("Debug: none")
    const bare = both(home())
    expect(bare).toContain("Accept tasks from</span>")
    expect(bare).not.toContain("End mandate")
  })
  it("posts each save", () => {
    const r = run(home({ agents: set }), { mHome: " web ", until: "2027-01-01", note: " n ", cats: ["crown"], forSec: 14400 })
    r.click("Save the mandate of alpha"); r.click("Save the debug setting of alpha")
    expect(r.sent).toEqual([
      { act: "agents", home: "alpha", mandate: { home: "web", until: "2027-01-01", note: "n" } },
      { act: "agents", home: "alpha", debug: { categories: ["crown"], for_sec: 14400 } },
    ])
  })
  it("sends the current values when nothing was typed, and a bare mandate", () => {
    const r = run(home({ agents: set }))
    r.click("Save the debug setting of alpha")
    expect(r.sent).toEqual([
      { act: "agents", home: "alpha", debug: { categories: ["wake", "asks"], for_sec: 3600 } },
    ])
    const m = run(home(), { mHome: "ops" })
    m.click("Save the mandate of alpha")
    expect(m.sent).toEqual([{ act: "agents", home: "alpha", mandate: { home: "ops" } }])
  })
  it("ends the mandate and switches debug off with null", () => {
    const r = run(home({ agents: set }), { mHome: "" })
    r.click("Save the mandate of alpha"); r.click("Switch debug off in alpha")
    expect(r.sent).toEqual([
      { act: "agents", home: "alpha", mandate: null },
      { act: "agents", home: "alpha", debug: null },
    ])
    // nothing to end where no mandate stands: "Save" waits for a home
    expect(button(run(home(), { mHome: "" }).tree, "Save the mandate of alpha").props.disabled).toBe(true)
  })
  it("offers this home's coordinator, then the person's homes and those they belong to, never a retired one (\"Tasks from\")", () => {
    const data = { owned: [home(), home({ name: "beta" }), home({ name: "gone", retired: { by: "a", at: "t" } } as Partial<HomeRecord>)],
      member: [{ name: "acme", owner: "u", state: "active" }, { name: "old", owner: "u", state: "retired" }] } as unknown as HomesAnswer
    expect(taskHomes(data, "alpha")).toEqual({ own: ["beta"], member: ["acme"] })
    const html = renderToStaticMarkup(<CoordinationSettings home={home()} onAct={noop} homes={taskHomes(data, "alpha")} />)
    expect(html).toMatch(/This home&#x27;s coordinator.*label="Your homes".*Coordinator of beta.*label="Homes you belong to".*Coordinator of acme/)
    // a home the record names that neither list holds still shows as picked
    expect(renderToStaticMarkup(<CoordinationSettings home={home({ agents: set })} onAct={noop} />)).toContain('<option value="ops" selected="">Coordinator of ops</option>')
  })
  it("holds the mandate and debug saves back until they are valid", () => {
    const bad = run(home(), { mHome: "Bad Name" })
    expect(button(bad.tree, "Save the mandate of alpha").props.disabled).toBe(true)
    expect(button(bad.tree, "Save the debug setting of alpha").props.disabled).toBe(true)
  })
  it("shows no section for a retired home or an offered one", () => {
    const retired = renderToStaticMarkup(
      <HomeRow home={home({ agents: set, retired: { by: "u-dion-0001", admin: false, at: 1 } })} names={names} open
        onEdit={noop} onAct={noop} confirm={() => true}>
        <CoordinationSettings home={home({ agents: set })} onAct={noop} now={NOW} />
      </HomeRow>)
    expect(retired).not.toContain("Coordination Settings")
    expect(retired).not.toContain("data-row")
    const offered = renderToStaticMarkup(
      <Inbox offered={[home({ name: "beta", agents: set, offer: { to: "u-ann-0002", by: "u-dion-0001", at: 1 } })]}
        names={names} onAct={noop} />)
    expect(offered).not.toContain("Coordination Settings")
    expect(offered).not.toContain("Ask mode")
  })
})

describe("the home's Mattermost channel (#1192, RT-6.50 step 12, RT-6.42 step 3)", () => {
  const names = { "u-ann": "ann" }
  it("says nothing for a home without a row, and 'not known' before the bridge reports", () => {
    expect(chatPeopleLine(undefined, names)).toBeNull()
    expect(chatPeopleLine({ state: "unknown" }, names)?.text).toMatch(/not known yet/)
  })
  it("says the person is in, or why not and what to do", () => {
    expect(chatPeopleLine({ state: "in" }, names)).toEqual({ text: "You are in the Mattermost channel.", warn: false })
    const own = chatPeopleLine({ state: "not_in", why: "no_account" }, names)
    expect(own?.warn).toBe(true)
    expect(own?.text).toMatch(/You are not in the Mattermost channel yet: no Mattermost account is bound to you yet: log in to Mattermost once/)
  })
  it("names the others the owner sees: by name, else by the short label, never empty", () => {
    const line = chatPeopleLine({ state: "in", others: [{ sub: "u-ann", why: "not_in_team" }, { label: "sub-nobody-k…", why: "bot" }] }, names)
    expect(line?.warn).toBe(true)
    expect(line?.text).toMatch(/^Not in the channel: ann: their Mattermost account is not in the bridge's team/)
    expect(line?.text).toMatch(/sub-nobody-k…: the Mattermost account bound to them is a bot/)
  })
  it("shows the line in the home's row", () => {
    const tree = <HomeRow home={home({ bindings: { mattermost: "main" } })} names={names} open={false} onEdit={noop} onAct={noop}
      confirm={() => true} chat={{ state: "not_in", why: "not_in_team" }} />
    // below the row's cells, over its full width
    expect(renderToStaticMarkup(tree)).toMatch(/Tasks from.*<\/button><\/div><span class="home-row__note home-row__note--warn" role="status">You are not in the Mattermost channel yet/)
  })
})

describe("an ended mandate stays on the card, marked (#1264, RT-6.26 step 3)", () => {
  const DAY = 86_400_000
  const m = (over: { until?: string; at?: string } = {}) => ({ home: "ops", by: "dion", at: "2026-12-08T09:05:00Z", ...over })

  it("ends as the hosts count it: the start of until (UTC), else 7 days, never past 30", () => {
    expect(mandateEnd(m({ until: "2026-12-20" }))).toBe(Date.parse("2026-12-20T00:00:00Z"))
    expect(mandateEnd(m())).toBe(Date.parse("2026-12-08T09:05:00Z") + 7 * DAY)
    expect(mandateEnd(m({ until: "2027-03-01" }))).toBe(Date.parse("2026-12-08T09:05:00Z") + 30 * DAY)
    expect(mandateEnd(m({ at: "x" }))).toBeNull()
  })

  it("says expired with its date in red, expires in … within 24 h in yellow, nothing before", () => {
    const end = Date.parse("2026-12-20T00:00:00Z")
    expect(mandateLook(m({ until: "2026-12-20" }), end + 1)).toEqual({ text: "expired 2026-12-20", tone: "expired" })
    expect(mandateLook(m({ until: "2026-12-20" }), end - 5 * 3_600_000 - 1)).toEqual({ text: "expires in 5 h", tone: "soon" })
    expect(mandateLook(m({ until: "2026-12-20" }), end - 90_000)).toEqual({ text: "expires in 2 min", tone: "soon" })
    expect(mandateLook(m({ until: "2026-12-20" }), end - DAY)).toBeNull()
  })

  it("marks the row red with Renew and Remove, and Remove ends the mandate", () => {
    const sent: HomeAct[] = []
    const h = home({ agents: { mandate: m({ until: "2020-01-01", at: "2019-12-20T00:00:00Z" }) } })
    const tree = <HomeRow home={h} names={names} open={false} onEdit={noop} onAct={(b) => { sent.push(b) }} confirm={() => true} />
    const html = renderToStaticMarkup(tree)
    expect(html).toContain("homes-mandate--expired")
    expect(html).toContain("expired 2020-01-01")
    expect(html).toContain("👑</span> of ops</span>")
    expect(html).not.toContain(">until 2020-01-01<")             // the record stays as it is
    ;(button(tree, `Remove the mandate of ${h.name}`).props.onClick as () => void)()
    expect(sent).toEqual([{ act: "agents", home: h.name, mandate: null }])
    let edits = 0
    const opened = <HomeRow home={h} names={names} open={true} onEdit={() => { edits++ }} onAct={noop} confirm={() => true} />
    ;(button(opened, `Renew the mandate of ${h.name}`).props.onClick as () => void)()
    expect(edits).toBe(0)                                         // open already: Renew keeps it open
    const closed = <HomeRow home={h} names={names} open={false} onEdit={() => { edits++ }} onAct={noop} confirm={() => true} />
    ;(button(closed, `Renew the mandate of ${h.name}`).props.onClick as () => void)()
    expect(edits).toBe(1)                                         // closed: Renew opens it
  })

  it("turns the mark with the page's clock", () => {
    const h = home({ agents: { mandate: m({ until: "2026-12-20", at: "2026-12-10T00:00:00Z" }) } })
    const at = (now: number) => renderToStaticMarkup(
      <HomeRow home={h} names={names} open={false} onEdit={noop} onAct={noop} confirm={() => true} now={now} />)
    const end = Date.parse("2026-12-20T00:00:00Z")
    expect(at(end - 2 * DAY)).not.toContain("homes-mandate")
    expect(at(end - 3_600_000 - 1)).toContain("expires in 1 h")
    expect(at(end + 1)).toContain("expired 2026-12-20")
  })

  it("marks the last 24 h with an hourglass on the date's line, its text only as label and tooltip", () => {
    const h = home({ agents: { mandate: m({ until: "2026-12-20", at: "2026-12-10T00:00:00Z" }) } })
    const now = Date.parse("2026-12-20T00:00:00Z") - 13 * 3_600_000 - 1
    const mark = '<span class="homes-mandate homes-mandate--soon" role="img" aria-label="expires in 13 h" title="expires in 13 h"><svg'
    const row = renderToStaticMarkup(<HomeRow home={h} names={names} open={false} onEdit={noop} onAct={noop} confirm={() => true} now={now} />)
    expect(row).toMatch(new RegExp(`<span class="home-row__value"><span>.*of ops</span><span class="home-row__note">until 2026-12-20</span>${mark.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`))
    expect(row).not.toContain(">expires in")                      // no line of its own
    const settings = renderToStaticMarkup(<CoordinationSettings home={h} onAct={noop} now={now} />)
    expect(settings).toMatch(/class="homes-setting__now" title="set by [^"]*">Accept tasks from <span class="homes-mandate homes-mandate--soon"[^>]*><svg[^]*?<\/svg><\/span><\/span>/)
  })

  it("shows no mark and no buttons for a mandate that holds", () => {
    const later = new Date(Date.now() + 10 * DAY).toISOString().slice(0, 10)
    const tree = <HomeRow home={home({ agents: { mandate: m({ until: later, at: new Date().toISOString() }) } })}
      names={names} open={false} onEdit={noop} onAct={noop} confirm={() => true} />
    const html = renderToStaticMarkup(tree)
    expect(html).not.toContain("homes-mandate")
    expect(html).not.toContain("Renew")
  })
})

describe("retired homes fold under Retired without the empty summary (#1264)", () => {
  const answer = (owned: HomeRecord[]): HomesAnswer => ({ owned, offered: [], names, join: {} })

  it("lists the live homes, then the retired ones in a closed fold with their count", () => {
    const owned = [home({ name: "alpha" }), home({ name: "beta", retired: { by: "a", admin: false, at: 1797811200 } }),
      home({ name: "gamma" })]
    const html = renderToStaticMarkup(<ul><OwnedRows data={answer(owned)} row={(h) => <li key={h.name}>{h.name}</li>} /></ul>)
    expect(html.indexOf("alpha")).toBeLessThan(html.indexOf("gamma"))
    expect(html.indexOf("gamma")).toBeLessThan(html.indexOf("Retired (1)"))
    expect(html.indexOf("Retired (1)")).toBeLessThan(html.indexOf("beta"))
    expect(html).not.toContain("<details open")
    expect(renderToStaticMarkup(<ul><OwnedRows data={answer([home()])} row={(h) => <li key={h.name}>{h.name}</li>} /></ul>))
      .not.toContain("Retired")
  })

  it("shows a retired home with when it was retired, and no chat mirror or mandate", () => {
    const h = home({ retired: { by: "a", admin: false, at: "2026-12-20T08:00:00Z" }, agents: {} })
    const html = renderToStaticMarkup(<HomeRow home={h} names={names} open={false} onEdit={noop} onAct={noop} confirm={() => true} />)
    expect(html).toContain("since 2026-12-20")
    for (const gone of ["Chat mirror", "Ask mode", "Tasks from"]) expect(html).not.toContain(gone)
  })

  it("says until when a retired home counts against the limit, from the login service's term", () => {
    const h = home({ retired: { by: "a", admin: false, at: "2026-12-20T08:00:00Z" } })
    expect(retiredText(h, 48 * 3600)).toBe("counts against your limit until 2026-12-22 08:00 UTC")
    expect(retiredText(h)).toBe("since 2026-12-20")                    // a login service before 0.131.0
    expect(retiredText(home({ retired: { by: "a", admin: false, at: "x" } }), 3600)).toBe("yes")
    const html = renderToStaticMarkup(<HomeRow home={h} names={names} open={false} onEdit={noop} onAct={noop}
      confirm={() => true} retiredTermSec={48 * 3600} />)
    expect(html).toContain("counts against your limit until 2026-12-22 08:00 UTC")
  })
})

describe("closing and switching the open home", () => {
  const hit = (over: Partial<Hit> = {}): Hit => ({ overlay: false, home: null, row: false, control: false, ...over })
  const row = (h: string, control = false) => hit({ home: h, row: true, control })
  const after = (open: string | null, h: Hit, selected = false, from: string | null = null) => openAfterClick(open, h, selected, from)

  it("toggles on the row and switches to another in one click", () => {
    expect(after(null, row("a"))).toBe("a")
    expect(after("a", row("a"))).toBeNull()
    expect(after("a", row("b"))).toBe("b")
  })
  it("closes on a click outside, not on one inside the open home or in a drawer", () => {
    expect(after("a", hit())).toBeNull()
    expect(after("a", hit({ control: true }))).toBeNull()
    expect(after("a", hit({ home: "a" }))).toBe("a")
    expect(after("a", hit({ home: "a", control: true }))).toBe("a")
    expect(after("a", hit({ overlay: true }))).toBe("a")
  })
  it("leaves a row's own buttons to themselves", () => {
    for (const h of ["a", "b"]) expect(after("a", row(h, true))).toBe("a")
    expect(after(null, row("a", true))).toBeNull()
  })
  it("does not close on a text selection or a drag that began inside", () => {
    expect(after("a", row("a"), true)).toBe("a")
    expect(after("a", hit(), true)).toBe("a")
    expect(after("a", hit(), false, "a")).toBe("a")
    expect(after("a", row("b"), false, "a")).toBe("a")
    expect(after("a", hit({ control: true }), true)).toBeNull()   // a button clears no selection
  })
  it("reads the target", () => {
    const target = (found: Record<string, string>) => ({
      closest: (sel: string) => Object.keys(found).some((k) => sel.includes(k))
        ? { getAttribute: () => found["[data-home]"] ?? null } : null,
    }) as unknown as Element
    expect(hitOf(target({ "[data-home]": "a", "[data-row]": "", button: "" }))).toEqual(row("a", true))
    expect(hitOf(target({ ".drawer": "" }))).toEqual(hit({ overlay: true }))
  })
  it("counts as unsaved only what differs from what stands", () => {
    const h = home({ purpose: "shop", agents: { mandate: { home: "ops", by: "d", at: "x" } } })
    const d = { members: "", why: "", to: "" }
    expect(homeDirty(h)).toBe(false)
    expect(homeDirty(h, { ...d, purpose: "shop " }, { mHome: "ops", until: "", note: "", cats: [], forSec: 3600 })).toBe(false)
    for (const draft of [{ ...d, members: "bob" }, { ...d, why: "x" }, { ...d, to: "bob" }, { ...d, purpose: "" }]) {
      expect(homeDirty(h, draft)).toBe(true)
    }
    for (const agents of [{ mHome: "" }, { until: "2027-01-01" }, { note: "n" }, { cats: ["wake"] }, { forSec: 900 }]) {
      expect(homeDirty(h, d, agents)).toBe(true)
    }
  })
})
