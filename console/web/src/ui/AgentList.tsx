import type { AgentCard, AgentStatsRow, Ask, Group, GroupBy, GroupsAnswer, Scope } from "../api/types"
import { AddAgentButton } from "./AddAgent"
import { useContext, useEffect, useMemo, useRef, useState } from "react"
import { ChevronDown, ChevronRight } from "lucide-react"
import { since } from "../clock"
import { termHolds } from "./agentSearch"
import { DEFAULT_PREFS, isFolded, type Density, type Prefs } from "../prefs"
import {
  NO_LAST_POST, agentName, harnessAndModel, harnessLabel, isOpen, nameTitle, readableName,
  rowTokensToday, stateClass, stateLabel, stateText, todayText, tokenCount, tokensToday,
  type ShownName,
} from "./agents"
export { nameTitle }
import { CrownIcon, GuestIcon, SearchIcon } from "./icons"
import { RowRoles } from "./RoleMarks"
import { LiveContext, stopped, useReading } from "./BusReading"
import { Led } from "./Led"
import { PrChip } from "./PrChip"
import { PostCount, agentPosts, homePosts, type Posts } from "./PostCount"
import { agentLight, homeLights, type Light, type Lit } from "../live"
import "./AgentList.css"

/** An empty value in the list: a dash, quieter than "n/a" in a dense table. */
export const EMPTY = "–"

/** The list's two densities: the row as it was, or one line per agent. */
export const DENSITY_LABEL: Record<Density, string> = { condensed: "Condensed", detailed: "Detailed" }

export const BY_LABEL: Record<GroupBy, string> = {
  home: "Home", repo: "Repo", owner: "Owner", host: "Host", version: "Version",
  none: "None",
}
const BY_NOUN: Partial<Record<GroupBy, [string, string]>> = {
  home: ["home", "homes"], repo: ["repo", "repos"], owner: ["owner", "owners"],
}
/** What the server's groups depend on in the cards: when it changes, they are read again. */
export function groupsMark(cards: readonly AgentCard[]): string {
  return cards.map((c) => `${c.name}:${c.state}:${c.home}:${c.machine}:${c.machineOwner}`).join(",")
}
/** "1 quiet home", "2 quiet homes" (#367). */
export function quietLabel(n: number, by: GroupBy): string {
  const [one, many] = BY_NOUN[by] ?? ["group", "groups"]
  return `${n} quiet ${n === 1 ? one : many}`
}
// The repo grouping is by the agent's own word (#473): two owners' agents saying `bus` share a
// group, so a group is no proof of one repository; the list says so under itself.
export const REPO_NOTE = "A repo group is the exact string an agent states: bus and acme/bus are "
  + "two groups, and two agents that both say bus share one; a group proves no common repository."

/** The note under the list when grouping by repo (#473): the group is the exact string an
 * agent states, so two agents saying the same bare name share one and a group proves no
 * common repository. A component of its own, so `AgentList` stays at the complexity the
 * ratchet pins. */


/** The row's state: the pill, the background work (#664) and the last post. */
function StatusCell({ card, state, waits }: { card: AgentCard; state: string; waits: boolean }) {
  const bg = backgroundText(card)
  return (
    <div className="agents__status" title={[stateText(card.state), bg, waits ? "waits on you" : ""].filter(Boolean).join(" · ")}>
      <span className={`pill pill--${state}`}>{stateLabel(card)}</span>
      {bg && <span className="muted small">{bg}</span>}
      <span className="muted small">
        {card.lastPostAt ? <>Last post {since(card.lastPostAt)}</>
          : <span title={NO_LAST_POST}>Last post {EMPTY}</span>}
      </span>
    </div>
  )
}

/** "2 subagents, 1 background job" for the background work a card states (#664); "" for none. */
export function backgroundText(card: Pick<AgentCard, "background">): string {
  const b = card.background
  if (!b) return ""
  const parts: string[] = []
  if (b.subagents) parts.push(`${b.subagents} subagent${b.subagents === 1 ? "" : "s"}`)
  if (b.jobs) parts.push(`${b.jobs} background job${b.jobs === 1 ? "" : "s"}`)
  return parts.join(", ")
}

function RepoNote({ by }: { by: GroupBy }) {
  if (by !== "repo") return null
  return (
    <p className="agents__note" title={REPO_NOTE}>
      A repo group is the exact string an agent states: <span className="mono">bus</span> and{" "}
      <span className="mono">acme/bus</span> are two groups, and two agents that both say{" "}
      <span className="mono">bus</span> share one — a group proves no common repository.
    </p>
  )
}

export const SCOPE_LABEL: Record<Scope, string> = {
  mine: "Mine", trusting: "Trusting me", everyone: "Everyone",
}

/** The words a search looks through: the agent's names, its home and guest
 * channels, the person it is for, the repo, branch, task, harness, model and PR. */
function haystack(card: AgentCard): string {
  return [
    card.name, card.displayName, card.statedName ?? "", readableName(card.alias), card.home, ...card.guests, card.for,
    card.project, card.branch ?? "", card.task, harnessLabel(card.harness), card.model,
    card.pr ? `#${card.pr.number}` : "",
  ].join(" ").toLowerCase()
}

/** Whether a card holds every word and term of the search (any order, any case): plain
 * words look through the haystack, `version<=0.119.0`, `harness:claude` and `model:sonnet*`
 * are terms of their own (agentSearch.ts). */
export function matches(card: AgentCard, query: string): boolean {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
  const text = haystack(card)
  return words.every((w) => termHolds(card, w, (plain) => text.includes(plain)))
}

/** The change a click on a group's header makes to the remembered folds, or null. A search
 * shows its hits unfolded and leaves the remembered folds alone: while it is active a
 * click writes nothing, and clearing the search brings the folds back. */
export function foldPatch(prefs: Prefs, key: string, folded: boolean, searching: boolean):
    Partial<Prefs> | null {
  return searching ? null : { folded: { ...prefs.folded, [`${prefs.by}:${key}`]: folded } }
}

/** What the list shows of one group: its agents' cards in the group's order
 * (those the search holds), or none when the search holds none of them. */
export interface Shown { group: Group; cards: AgentCard[]; guests: AgentCard[]; folded: boolean }

/** The cards of the names that the search holds, in the names' order. */
function cardsOf(names: string[] | undefined, byName: ReadonlyMap<string, AgentCard>, query: string): AgentCard[] {
  return (names ?? []).flatMap((n) => byName.get(n) ?? []).filter((c) => matches(c, query))
}

/** Nobody reachable, nobody in "no response", no open ask and no guest visiting (a channel
 * only visited has none of its own, but not a quiet home). */
function nothingGoingOn(group: Group): boolean {
  return group.reachable === 0 && !group.states.silent && group.asksOpen === 0
    && (group.guests ?? []).length === 0
}

/** A group that folds into the quiet row: in Everyone, nothing going on in it, and no
 * fold the operator set. */
function isAsleep(group: Group, prefs: Prefs, searching: boolean): boolean {
  return prefs.scope === "everyone" && !searching && nothingGoingOn(group)
    && (prefs.by === "home" || prefs.by === "repo" || prefs.by === "owner")
    && prefs.folded[`${prefs.by}:${group.key}`] === undefined
}

/** Where each group ("g:<key>") and agent ("a:<name>") stands in the list shown. */
export function rankOf(items: Shown[]): Map<string, number> {
  const rank = new Map<string, number>()
  for (const s of items) {
    rank.set(`g:${s.group.key}`, rank.size)
    for (const c of s.cards) rank.set(`a:${c.name}`, rank.size)
  }
  return rank
}

/** How long the order holds after the pointer last moved over the list: a pointer left
 * resting there must not keep a new group below the fold, or one that now waits on you down. */
export const HOLD_IDLE_MS = 3000

/** The hold on the list's order (#367): the pointer coming over the list or moving on it
 * holds the order it has (`last()`), and renews the hold; leaving the list, or
 * HOLD_IDLE_MS without a move, gives the order back to the server. */
export function orderHold(set: (held: ReadonlyMap<string, number> | null) => void,
  last: () => ReadonlyMap<string, number>, idleMs = HOLD_IDLE_MS) {
  let timer: ReturnType<typeof setTimeout> | undefined
  let on = false
  const release = () => {
    clearTimeout(timer)
    timer = undefined
    if (on) { on = false; set(null) }
  }
  const hold = () => {
    if (!on) { on = true; set(last()) }
    clearTimeout(timer)
    timer = setTimeout(release, idleMs)
  }
  return { onPointerEnter: hold, onPointerMove: hold, onPointerLeave: release, stop: () => clearTimeout(timer) }
}

/** The list in the order it had when the pointer came over it (#367: rows moved
 * under the cursor as asks opened and closed, and a click hit the wrong agent).
 * What is new goes last, in the server's order; what left is gone. */
export function holdOrder(items: Shown[], held: ReadonlyMap<string, number>): Shown[] {
  const at = (key: string) => held.get(key) ?? Number.MAX_SAFE_INTEGER
  return [...items].sort((a, b) => at(`g:${a.group.key}`) - at(`g:${b.group.key}`))
    .map((s) => ({ ...s, cards: [...s.cards].sort((a, b) => at(`a:${a.name}`) - at(`a:${b.name}`)) }))
}

/** Why no group is shown; nothing while the bus is not read, since then nobody knows. */
function Empty({ searching, scope }: { searching: boolean; scope: Scope }) {
  if (useReading() !== "yes" && !searching) return null
  return (
    <p className="agents__empty">
      {searching ? "No agent matches this search."
        : scope === "everyone" ? "No agent on the bus yet."
        : `No agent in "${SCOPE_LABEL[scope]}": pick Everyone to see the whole flock.`}
    </p>
  )
}

/** The start page's list (#283, the owner's design in the thread of
 * 2026-11-27): one row per agent in three columns, the agents grouped as the
 * server grouped them (`GET /v1/groups`: the counts, the reachable agents, the
 * asks for the operator and the token sum come from there, the browser counts
 * nothing over the cards). A group has a header that folds it; in "Everyone"
 * the groups start folded except those that need the operator, and groups with
 * nobody reachable and no open ask fold into one row. A row opens the agent's
 * drawer. Read-only (ADR-015 stage 1). */
export function AgentList({ answer, cards, asks, stats = null, prefs = DEFAULT_PREFS,
                            onPrefs, query, onQuery, selected = null, panelFolded = false,
                            lit, onOpenAgent, onVisible, onAddAgent }: {
  /** The groups of `GET /v1/groups`; null until the first answer. */
  answer: GroupsAnswer | null
  cards: AgentCard[]
  asks: Ask[]
  /** Opens the "Add an agent" drawer; no button without it. */
  onAddAgent?: () => void
  /** The per-agent rows of `GET /v1/agent-stats` (#201) by agent; null
   * while none was read. */
  stats?: ReadonlyMap<string, AgentStatsRow> | null
  prefs?: Prefs
  onPrefs?: (patch: Partial<Prefs>) => void
  query: string
  onQuery: (query: string) => void
  /** The agent whose drawer is open. */
  selected?: string | null
  /** The agents that are lit (#1644). */
  lit?: Lit
  /** The "At a glance" panel is folded: each row gains a fourth column. */
  panelFolded?: boolean
  onOpenAgent: (card: AgentCard) => void
  /** The names of the rows shown, in order: the arrow keys walk them. */
  onVisible?: (names: string[]) => void
}) {
  const byName = useMemo(() => new Map(cards.map((c) => [c.name, c])), [cards])
  const homes = useMemo(() => homeLights(cards, lit), [cards, lit])
  const posts = useMemo(() => homePosts(cards), [cards])
  const searching = query.trim() !== ""
  const reading = useReading()
  const [quietOpen, setQuietOpen] = useState(false)
  // the order holds while the pointer is over the list, and follows the server again when it leaves
  const [held, setHeld] = useState<ReadonlyMap<string, number> | null>(null)
  const lastRank = useRef<ReadonlyMap<string, number>>(new Map())
  const hold = useMemo(() => orderHold(setHeld, () => lastRank.current), [])
  useEffect(() => hold.stop, [hold])
  const waiting = useMemo(
    () => new Set(asks.filter((a) => a.forMe === true && isOpen(a)).map((a) => a.by)), [asks])

  let shown: Shown[] = []
  let quiet: Shown[] = []
  for (const group of answer?.groups ?? []) {
    const [members, visiting] = [group.agents, group.guests].map((names) => cardsOf(names, byName, query))
    if (searching && members.length + visiting.length === 0) continue
    const item: Shown = { group, cards: members, guests: visiting,
      // a search shows its hits: no group hides them
      folded: !searching && isFolded(prefs, group.key, group.asksForYou > 0) }
    ;(isAsleep(group, prefs, searching) ? quiet : shown).push(item)
  }
  if (held) {
    shown = holdOrder(shown, held)
    quiet = holdOrder(quiet, held)
  }
  const rank = rankOf([...shown, ...quiet])
  useEffect(() => { lastRank.current = rank })
  const rowsShown = [...shown, ...(quietOpen ? quiet : [])]
  const order = rowsShown.filter((s) => !s.folded).flatMap((s) => s.cards.map((c) => c.name))
  const orderKey = order.join("\n")
  useEffect(() => { onVisible?.(orderKey ? orderKey.split("\n") : []) }, [orderKey, onVisible])

  const fold = (g: Group, folded: boolean) => {
    const patch = foldPatch(prefs, g.key, folded, searching)
    if (patch) onPrefs?.(patch)
  }

  return (
    <>
      <div className="page-head">
        <div className="page-head__title">
          <h1>Agents</h1>
          <span className="page-head__sub">
            {answer
              ? <>{answer.glance.flock.total} in the flock · {answer.glance.flock.reachable} reachable</>
              : !stopped(reading) && "reading the flock…"}
          </span>
        </div>
        <div className="agents__controls">
          <AddAgentButton onClick={onAddAgent} className="homes-primary" />
          <label className="agents__search">
            <SearchIcon />
            <span className="sr-only">Search home, agent or person</span>
            <input type="search" value={query} placeholder="Search home, agent, person"
              title="Words filter; version<=0.119.0 (also < = >= >), harness:claude and model:sonnet* are terms of their own"
              onChange={(e) => onQuery(e.target.value)} />
          </label>
          <div className="seg" role="group" aria-label="Group by">
            <span className="seg__label">Group by</span>
            {(Object.keys(BY_LABEL) as GroupBy[]).map((id) => (
              <button key={id} type="button" aria-pressed={prefs.by === id}
                className={"seg__btn" + (prefs.by === id ? " seg__btn--on" : "")}
                onClick={() => onPrefs?.({ by: id })}>{BY_LABEL[id]}</button>
            ))}
          </div>
          <div className="seg" role="group" aria-label="List">
            {(Object.keys(DENSITY_LABEL) as Density[]).map((id) => (
              <button key={id} type="button" aria-pressed={prefs.density === id}
                className={"seg__btn" + (prefs.density === id ? " seg__btn--on" : "")}
                onClick={() => onPrefs?.({ density: id })}>{DENSITY_LABEL[id]}</button>
            ))}
          </div>
          <div className="seg" role="group" aria-label="Scope">
            {(Object.keys(SCOPE_LABEL) as Scope[]).map((id) => (
              <button key={id} type="button" aria-pressed={prefs.scope === id}
                className={"seg__btn" + (prefs.scope === id ? " seg__btn--on" : "")}
                onClick={() => onPrefs?.({ scope: id })}>{SCOPE_LABEL[id]}</button>
            ))}
          </div>
        </div>
      </div>

      <section className="agents" aria-label="Agents"
        onPointerEnter={hold.onPointerEnter} onPointerMove={hold.onPointerMove} onPointerLeave={hold.onPointerLeave}>
        {shown.map((s) => (
          <GroupBlock key={s.group.key} item={s} by={prefs.by} density={prefs.density} stats={stats} waiting={waiting} lit={lit}
            homes={homes} posts={posts} selected={selected} panelFolded={panelFolded}
            onFold={(f) => fold(s.group, f)} onOpenAgent={onOpenAgent} />
        ))}
        {quiet.length > 0 && (
          <button type="button" className="agents__quiet" aria-expanded={quietOpen}
            onClick={() => setQuietOpen(!quietOpen)}>
            {quietOpen ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
            {quietLabel(quiet.length, prefs.by)}
            <span className="muted"> · nobody reachable, no open ask</span>
          </button>
        )}
        {quietOpen && quiet.map((s) => (
          <GroupBlock key={s.group.key} item={s} by={prefs.by} density={prefs.density} stats={stats} waiting={waiting} lit={lit}
            homes={homes} posts={posts} selected={selected} panelFolded={panelFolded}
            onFold={(f) => fold(s.group, f)} onOpenAgent={onOpenAgent} />
        ))}
        {answer !== null && shown.length + quiet.length === 0 && (
          <Empty searching={searching} scope={prefs.scope} />
        )}
        <RepoNote by={prefs.by} />
      </section>
    </>
  )
}

/** The status groups in the server's order (groups.STATUS_ORDER): waiting on a human first. */
export const STATE_ORDER = ["waiting", "silent", "working", "listening", "idle", "offline", "other"] as const

/** The small stacked bar of a group's states, with its numbers in the title. */
export function StateBar({ states, total }: { states: Record<string, number>; total: number }) {
  if (total === 0) return null
  const title = STATE_ORDER.filter((k) => (states[k] ?? 0) > 0).map((k) => `${states[k]} ${stateText(k)}`).join(", ")
  return (
    <span className="statebar" role="img" aria-label={title} title={title}>
      {STATE_ORDER.map((k) => (states[k] ?? 0) > 0
        ? <i key={k} className={`statebar__seg statebar__seg--${k}`} style={{ flexGrow: states[k] }} />
        : null)}
    </span>
  )
}

/** "older than v0.131.0" on a version group behind the console's pinned release (#1409). */
function OlderNote({ than }: { than?: string }) {
  return than ? <span className="chip">older than {than}</span> : null
}

/** Whose machine it is, on a host group whose name another one has too (#1623). */
function HostOwner({ name }: { name?: string }) {
  return name ? <span className="group__owner muted">{name}</span> : null
}

/** A home's light in its group's header, whatever the search holds; no other grouping has one. */
function HomeLed({ by, home, homes }: { by: GroupBy; home: string; homes: ReadonlyMap<string, Light> }) {
  return by === "home" ? <Led light={homes.get(home) ?? "none"} /> : null
}

/** The title of a group's tokens of today: what they sum, over how many agents. */
function tokenTitleOf(g: Shown["group"], day: ReturnType<typeof tokensToday>, covered: number): string {
  if (day === null) return "No agent you may see numbers of (own or trusted) states tokens today"
  return g.tokensEq !== null
    ? `${day.title}, of the agents you may see numbers of (own or trusted): ${covered} of the ${g.tokensSeen} agents you may see numbers of state the split`
    : `${day.title}; summed over the agents you may see numbers of (own or trusted): ${covered} of the ${g.tokensSeen} state tokens`
}

/** An agent waits for the operator: an ask of it waits, or its card says so. */
function waitsOn(card: AgentCard, waiting: ReadonlySet<string>): boolean {
  return waiting.has(card.name) || (card.asksForOperator ?? 0) > 0
}

function GroupBlock({ item, by, density, stats, waiting, lit, homes, posts, selected, panelFolded, onFold, onOpenAgent }: {
  item: Shown
  by: GroupBy
  density: Density
  stats: ReadonlyMap<string, AgentStatsRow> | null
  waiting: ReadonlySet<string>
  lit: Lit | undefined
  homes: ReadonlyMap<string, Light>
  posts: ReadonlyMap<string, Posts>
  selected: string | null
  panelFolded: boolean
  onFold: (folded: boolean) => void
  onOpenAgent: (card: AgentCard) => void
}) {
  const { group: g, cards, guests, folded } = item
  const day = tokensToday(g.tokensEq, g.tokens, g.tokensEqRaw)
  const covered = g.tokensEq !== null ? g.tokensEqAgents : g.tokensAgents
  const tokenTitle = tokenTitleOf(g, day, covered)
  return (
    <div className="group">
      {by !== "none" ? (
        <button type="button" className="group__head" aria-expanded={!folded}
          onClick={() => onFold(!folded)}>
          <span className="group__chev" aria-hidden="true">
            {folded ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
          </span>
          <HomeLed by={by} home={g.key} homes={homes} />
          <span className="group__name mono" title={g.label}>{g.label}</span>
          <HostOwner name={g.owner} />
          <OlderNote than={g.olderThan} />
          <StateBar states={g.states} total={g.total} />
          {g.total > 0 && <span className="group__facts muted">{g.reachable} of {g.total} reachable</span>}
          {g.working > 0 && <span className="group__facts muted">{g.working} working</span>}
          {g.asksForYou > 0 && <span className="chip chip--for-me">{g.asksForYou} for you</span>}
          <span className="group__posts">{by === "home" && <PostCount of={posts.get(g.key)} />}</span>
          {day !== null && (
            <span className="group__tokens muted" title={tokenTitle}>
              {todayText(day)} tokens today
              {covered < g.total && (
                <span className="group__covers"> · {covered} of {g.total} agents</span>
              )}
            </span>
          )}
        </button>
      ) : null}
      {(!folded || by === "none") && (
        <ul className="rows">
          {cards.map((card) => (
            <AgentLine key={card.name} card={card} by={by} density={density} stats={stats}
              light={agentLight(card, lit)} waiting={waiting} selected={card.name === selected}
              panelFolded={panelFolded} onOpen={onOpenAgent} />
          ))}
          {guests.map((card) => (
            <AgentLine key={`guest:${card.name}`} card={card} by={by} density={density} stats={stats}
              light={agentLight(card, lit)} waiting={waiting} guestOf={g.label} selected={card.name === selected}
              panelFolded={panelFolded} onOpen={onOpenAgent} />
          ))}
        </ul>
      )}
    </div>
  )
}

/** The mark beside a name: a guest row its door, else the coordinator its crown (a guest
 * never holds the crown of the channel it visits, so never both). */
function RowMark({ card, guest }: { card: AgentCard; guest: boolean }) {
  if (guest) return <span className="guest"><GuestIcon label={`guest, home ${card.home || "none"}`} /></span>
  if (card.roles) return <RowRoles card={card} />
  return card.crown ? <span className="crown"><CrownIcon label="coordinator" /></span> : null
}

/** The statistics state the posts or the tool calls of the last 24 hours. */
function statsStated(row: AgentStatsRow | null): row is AgentStatsRow {
  return row !== null && (row.posts24h !== null || row.tools24h !== null)
}

/** The statistics' tool calls, and their posts where the presence states none. */
function StatsLine({ posts, row }: { posts: Posts | null; row: AgentStatsRow }) {
  return (
    <span title={`${posts ? "" : "posts and "}tool calls of the last 24 hours`}>
      {posts ? "" : `${row.posts24h ?? "n/a"} posts · `}{row.tools24h ?? "n/a"} tool calls</span>
  )
}

/** The last column: the posts, and with the panel folded the tool calls and the human. The posts of the
 * statistics stand in where the presence states none (an older MCP server). */
function TodayCell({ card, row, wide, owner }: { card: AgentCard; row: AgentStatsRow | null; wide: boolean; owner: boolean }) {
  // without the bus the presence's number is hidden (PostCount): then the statistics' one stands
  const posts = useContext(LiveContext) ? agentPosts(card) : null
  return (
    <div className="agents__today small muted">
      <PostCount of={posts} />
      {wide && statsStated(row) && <StatsLine posts={posts} row={row} />}
      {wide && owner && card.for && <span title="the responsible human">{card.for}</span>}
    </div>
  )
}

/** A repository as `owner/name` (#201): the owner yields with an ellipsis first and the
 * repository's name stays whole, so a long branch beside it does not cut the name away. */
function RepoClip({ repo }: { repo: string }) {
  const cut = repo.indexOf("/")
  const owner = cut > 0 ? repo.slice(0, cut + 1) : ""
  const name = cut > 0 ? repo.slice(cut + 1) : repo
  return (
    <span className="agents__clip agents__repo">
      {owner && <span className="agents__repo-owner">{owner}</span>}
      <span className="agents__repo-name">{name}</span>
    </span>
  )
}

/** One agent in one line ("Condensed"): the status light, the name with its marks, "shared
 * name" and "waits on you", the status, the context bar, the task and today's posts. Only the
 * task takes the free space and is cut; what stands beside a name never is (AgentList.css).
 * What "Detailed" alone shows — model, tokens, repo, branch, PR, the background work, the last
 * post, and with the panel folded the tool calls and the owner — is left out here. A click
 * opens the agent, as there. */
function CondensedRow({ card, light, waits, selected, onOpen, guestOf }: {
  card: AgentCard
  light: Light
  waits: boolean
  selected: boolean
  onOpen: (card: AgentCard) => void
  guestOf?: string
}) {
  const state = stateClass(card.state)
  const name = agentName(card)
  const label = stateLabel(card)
  const posts = useContext(LiveContext) ? agentPosts(card) : null
  // the id stands in no column of this line: the tooltip carries it
  const nameTip = name.text === name.id ? nameTitle(card) : `${name.text} · ${name.id}`
  return (
    <li className={"agents__row agents__row--condensed" + (state === "offline" ? " agents__row--offline" : "")
        + (selected ? " agents__row--selected" : "")}
      data-agent={card.name} onClick={() => onOpen(card)}>
      <span className="agents__name">
        <Led light={light} />
        <button type="button" className="linkish mono agents__clip" title={nameTip}
          aria-current={selected ? "true" : undefined}
          onClick={(e) => { e.stopPropagation(); onOpen(card) }}>
          {name.text}
        </button>
        {name.shared && <SharedMark />}
        <RowMark card={card} guest={guestOf !== undefined} />
        {waits && <span className="chip chip--for-me">waits on you</span>}
      </span>
      <span className={"pill pill--" + state} title={label}>{label}</span>
      <Context ctx={card.ctx} />
      <span className={"agents__task-text" + (card.task ? "" : " muted")} title={card.task ?? undefined}>
        {card.task || EMPTY}
      </span>
      <span className="agents__today small muted"><PostCount of={posts} bare /></span>
    </li>
  )
}

/** One row of a group, in the density the person chose: the detailed row, or one line. */
function AgentLine({ card, by, density, stats, light, waiting, selected, panelFolded, onOpen, guestOf }: {
  card: AgentCard
  by: GroupBy
  density: Density
  stats: ReadonlyMap<string, AgentStatsRow> | null
  light: Light
  waiting: ReadonlySet<string>
  selected: boolean
  panelFolded: boolean
  onOpen: (card: AgentCard) => void
  /** Set on a row shown as a guest under the channel of this label (home grouping). */
  guestOf?: string
}) {
  const waits = waitsOn(card, waiting)
  return density === "condensed"
    ? <CondensedRow card={card} light={light} waits={waits} selected={selected} onOpen={onOpen} guestOf={guestOf} />
    : <AgentRow card={card} by={by} stats={stats} light={light} waits={waits}
        panelFolded={panelFolded} selected={selected} onOpen={onOpen} guestOf={guestOf} />
}

/** One agent: four columns of up to three lines (more in the last with the panel folded).
 * What the list is grouped by is not repeated in the row. A field the API does
 * not carry is left out, never invented. */
function AgentRow({ card, by, stats, light, waits, panelFolded, selected, onOpen, guestOf }: {
  card: AgentCard
  by: GroupBy
  stats: ReadonlyMap<string, AgentStatsRow> | null
  light: Light
  waits: boolean
  panelFolded: boolean
  selected: boolean
  onOpen: (card: AgentCard) => void
  /** Set on a row shown as a guest under the channel of this label (home grouping). */
  guestOf?: string
}) {
  const state = stateClass(card.state)
  const name = agentName(card)
  const model = harnessAndModel(card)
  const row = stats?.get(card.name) ?? null
  const today = rowTokensToday(row)
  const repo = by === "repo" ? "" : card.project
  return (
    <li className={"agents__row" + (state === "offline" ? " agents__row--offline" : "")
        + (selected ? " agents__row--selected" : "") + (panelFolded ? " agents__row--wide" : "")}
      data-agent={card.name} onClick={() => onOpen(card)}>
      <div className="agents__who">
        <span className="agents__name">
          <Led light={light} />
          <button type="button" className="linkish mono agents__clip" title={nameTitle(card)}
            aria-current={selected ? "true" : undefined}
            onClick={(e) => { e.stopPropagation(); onOpen(card) }}>
            {name.text}
          </button>
          <NameSub name={name} />
          {name.shared && <SharedMark />}
          <RowMark card={card} guest={guestOf !== undefined} />
          {waits && <span className="chip chip--for-me">waits on you</span>}
        </span>
        <span className="agents__model agents__clip" title={model}>{model}</span>
        {(card.ctx !== null || today !== null) && (
          <span className="agents__ctxline">
            {card.ctx !== null && <Context ctx={card.ctx} />}
            {today !== null && <span className="muted" title={today.title}>
              {todayText(today)} today</span>}
          </span>
        )}
      </div>
      <StatusCell card={card} state={state} waits={waits} />
      <div className="agents__work">
        {(repo || card.branch || card.pr) && (
          <span className="agents__where mono small muted"
            title={[repo, card.branch, card.pr ? `#${card.pr.number}` : ""].filter(Boolean).join(" · ")}>
            {repo && <RepoClip repo={repo} />}
            {card.branch && <span className="agents__clip">{card.branch}</span>}
            {card.pr && <PrChip pr={card.pr} />}
          </span>
        )}
        {card.task
          ? <span className="agents__task-text" title={card.task}>{card.task}</span>
          : <span className="muted">{EMPTY}</span>}
      </div>
      <TodayCell card={card} row={row} wide={panelFolded} owner={by !== "owner"} />
    </li>
  )
}

/** An agent's name with its "shared name" mark, the bus id in the title:
 * every place that names an agent beside a decision (asks, the panel,
 * the detail's ask) uses it, so an impostor's ask never reads as another
 * agent's (#199). */
export function AgentLabel({ name, className = "mono" }: {
  name: ShownName
  className?: string
}) {
  return (
    <>
      <span className={className} title={name.shared
        ? `${name.id} · another agent states this name too: not confirmed`
        : name.id}>{name.text}</span>
      {name.sub && <> <NameSub name={name} /></>}
      {name.shared && <> <SharedMark /></>}
    </>
  )
}

/** The server's name beside a readable name (#522, RT-6.43 step 11), the bus id in
 * its title: the name on the bus is the identity, so it stays in sight. Nothing
 * without a readable name. */
export function NameSub({ name }: { name: ShownName | null }) {
  return name?.sub ? <span className="mono muted small" title={name.id}>{name.sub}</span> : null
}

/** The mark beside a name another agent states too (#199). */
export function SharedMark() {
  return (
    <span className="chip chip--shared" title="another agent states this name too: not confirmed">
      shared name
    </span>
  )
}

/** The context bar: the share used; unknown is n/a, never 0. */
export function Context({ ctx }: { ctx: number | null }) {
  if (ctx === null) return <span className="ctx__text" title="context not stated">{EMPTY}</span>
  const pct = Math.max(0, Math.min(100, ctx))
  return (
    <span className="ctx" title={`context ${ctx} %`}>
      <span className="ctx__track">
        <span className={"ctx__fill" + (pct >= 70 ? " ctx__fill--high" : "")} style={{ width: `${pct}%` }} />
      </span>
      <span className="ctx__text">{ctx} %</span>
    </span>
  )
}
