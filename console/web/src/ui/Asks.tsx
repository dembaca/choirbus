import { useCallback, useEffect, useReducer, useRef, useState, type KeyboardEvent, type MouseEvent, type MutableRefObject, type ReactNode } from "react"
import { ChevronRight } from "lucide-react"
import { AnswerRefused, isNatsPostId, type AgentCard, type AnswerChoice, type Ask, type ConsoleApi, type GoalBy,
  type MemberAnswers, type Operator } from "../api/types"
import { loginHref, SignedOutError } from "../api/http"
import { askerName, isOpen } from "./agents"
import { AgentLabel } from "./AgentList"
import { threadPart } from "./threadPosts"
import { answerDisabled, overNats } from "./ThreadDrawer"
import { since } from "../clock"
import { repliesByOthers, unread, type Reads } from "../reads"
import { SpeechBubbleIcon, ClockIcon } from "./icons"
import { running } from "./gaps"
import { Markdown, TextWithRefs } from "./markdown"
import { usePostRefs, type PostRefs } from "./postRefs"
import { Decision } from "./Decision"
import { DEFAULT_PREFS, type AskState, type Prefs } from "../prefs"
import { GOAL_BY_LABEL } from "./Progress"
import { FollowOffersContext, useFollowOffer, useFollowOffers, type FollowOffer } from "./AskFollow"
import { AskSigns, SignerContext, useAnswerSign, useSigner, type Sign } from "./AskSign"
import { awaitsClass } from "../trust/approve"
import { rememberSent, sentBefore, useClassWaitedLong, type Sent } from "./askMemory"
import { useWaived, WAIVED_MARK, type Waived } from "./waived"
import { shortDay } from "./term"
import { searchOf } from "../nav"
import { ForeignBox, foreignTitle, foreignWho, useForeignData, type ForeignData } from "./ForeignAsk"
import { RemarkBox } from "./RemarkBox"
import "./Asks.css"
import "./Sending.css"

export type { Sign } from "./AskSign"

/** An ask's group (#800), as the Progress page's (Home / Repo / Owner / None): (key, label). */
export function askGroup(ask: Pick<Ask, "home" | "repo" | "owner">, by: GoalBy): [string, string] {
  if (by === "home") return [ask.home, ask.home || "no home"]
  if (by === "repo") return [ask.repo ?? "", ask.repo ?? "no repo"]
  if (by === "owner") return [ask.owner ?? "", ask.owner ?? "no owner"]
  return ["all", "All asks"]
}

/** An ask's new posts by others since the operator last read its thread; 0 before its count. */
const freshOf = (count: Counts | undefined, reads: Reads, id: string): number =>
  count === undefined ? 0 : unread(count.others, reads, id)

/** Whether an ask is in the filter's state (the Asks page's open / answered / all). An expired
 * one is not open: it stands in a section of its own below the open ones (ExpiredAsks). */
export function inState(ask: Pick<Ask, "end">, state: AskState): boolean {
  return state === "all" || ask.end === state
}

/** The asks on the page: the rows of the groups, and the expired ones, newest first (#1820),
 * under every filter but "answered". The ask a link points at is always among them. */
export function shownAsks(all: readonly Ask[], state: AskState, focusKey: string | null): { rows: Ask[]; expired: Ask[] } {
  const linked = (a: Ask) => askKey(a) === focusKey
  return {
    rows: all.filter((a) => a.end !== "expired" && (inState(a, state) || linked(a))),
    expired: all.filter((a) => a.end === "expired" && (state !== "answered" || linked(a))).sort((a, b) => b.at - a.at),
  }
}

/** Whether an ask waits on the operator now: open and asked of them. */
const waitsOnYou = (a: Ask): boolean => a.forMe === true && isOpen(a)

export interface AskGroup { key: string; label: string; asks: Ask[] }

/** The rows in groups of `by`, each keeping the rows' order; the groups with an ask that waits
 * on the operator first, then by label (#800). */
export function groupAsks(rows: readonly Ask[], by: GoalBy): AskGroup[] {
  const keyed = new Map<string, AskGroup>()
  for (const ask of rows) {
    const [key, label] = askGroup(ask, by)
    const group = keyed.get(key) ?? { key, label, asks: [] }
    group.asks.push(ask)
    keyed.set(key, group)
  }
  const label = (g: AskGroup) => g.label.toLowerCase()
  return [...keyed.values()].sort((a, b) => Number(!a.asks.some(waitsOnYou)) - Number(!b.asks.some(waitsOnYou))
    || (label(a) < label(b) ? -1 : label(a) > label(b) ? 1 : 0))
}

/** The key of a group's fold, by grouping (U+001F: no home, repo or owner holds it). */
export const askFoldKey = (by: GoalBy, key: string): string => `${by}\u001f${key}`

/** Whether a group is held open (#800): an ask in it waits on the operator, or a link points at one. */
export function askGroupHeld(group: AskGroup, focusKey: string | null): boolean {
  return group.asks.some(waitsOnYou) || (focusKey !== null && group.asks.some((a) => askKey(a) === focusKey))
}

/** A group's fold: open unless the operator folded it; a held group always open (#800). */
export function askGroupFolded(prefs: Prefs, group: AskGroup, focusKey: string | null): boolean {
  if (askGroupHeld(group, focusKey)) return false
  return prefs.asksFolded[askFoldKey(prefs.asksBy, group.key)] ?? false
}

/** A row's key and the key of its state (counts, unfolded): the asking agent and the
 * ask's id, since two agents' records may list the same id. Agent names hold no `/`. */
export function askKey(ask: Pick<Ask, "by" | "id">): string {
  return `${ask.by}/${ask.id}`
}

/** The unfolded rows after a click on the row with `key`: only that row flips. */
export function toggled(was: ReadonlySet<string>, key: string): ReadonlySet<string> {
  const next = new Set(was)
  if (!next.delete(key)) next.add(key)
  return next
}

/** What the console counts of an ask's thread: the posts of its first page (the
 * small button's number, what was read with a "+" when a page follows) and the
 * replies by others (the red number's base). */
interface Counts { total: number; others: number; more: boolean }

/** The count of an ask's thread as the thread button shows it: no number before
 * one was read, what was read with a "+" while a page follows ("50+" once the
 * page is full), else the posts the page holds. */
export function countOf(row: Counts | undefined): number | string | undefined {
  return row === undefined ? undefined : row.more ? `${row.total}+` : row.total
}

/** The posts of an ask's thread, its first page alone: read once when its row
 * unfolds, and kept afterwards — never again at every read of the asks (#796).
 * A read that fails is tried again only when the row unfolds anew: the asks
 * are read again and again, and an unfolded row whose thread will not come
 * must not spend the login service's thirty reads of a minute on every render.
 * An ask whose thread cannot be read has no count: no number, never a guessed 0. */
export function useUnfoldedCounts(api: ConsoleApi, operator: Operator | null,
                                  all: readonly Ask[], unfolded: ReadonlySet<string>): Record<string, Counts> {
  const [counts, setCounts] = useState<Record<string, Counts>>({})
  const asked = useRef(new Set<string>())   // what a read was made for, so once is once
  const failed = useRef(new Set<string>())   // reads that came to nothing: a row's next unfold tries again
  const open = useRef<ReadonlySet<string>>(new Set())
  useEffect(() => {
    // a row that unfolds anew may try a failed read again; one that stays open reads nothing further
    const newly = [...unfolded].filter((key) => !open.current.has(key))
    open.current = unfolded
    for (const key of newly) {
      if (!failed.current.delete(key)) continue
      asked.current.delete(key)
    }
    for (const ask of all) {
      const key = askKey(ask)
      if (!unfolded.has(key) || asked.current.has(key)) continue
      asked.current.add(key)
      threadPart(api, ask.threadId, null, 1).then(({ posts, next }) => {
        setCounts((was) => ({ ...was, [key]: { total: posts.length, more: next !== null,
          others: repliesByOthers(posts, ask.threadId, operator) } }))
      }).catch(() => { failed.current.add(key) })   // no count; the row's next unfold tries again
    }
  }, [api, operator, all, unfolded])
  return counts
}

/** Whether the operator's credential can no longer answer an ask from here, and the way to a
 * fresh login. No fresh-login window since 0.127.0 (#1167, RT-6.43 step 14): only the
 * server's refusal `login_stale` (the credential's answer right ended) closes the gate. */
export interface LoginGate { stale: boolean; href: string }

/** The server's path of a fresh login, where the realm asks for the password again. */
const FRESH_LOGIN = "/login?fresh=1"
const FRESH_GATE: LoginGate = { stale: false, href: FRESH_LOGIN }

/** The gate for this page: open until the server refused an answer as `login_stale` (then
 * the refusal's own path). `/v1/me`'s fresh-login window is for the box "Your Passkeys" alone. A
 * fresh login loads the page again, which reads `/v1/me`. */
function useLoginGate(operator: Operator | null): [LoginGate, (href: string | null) => void] {
  const [refused, setRefused] = useState<string | null>(null)
  const href = operator?.freshLogin ?? FRESH_LOGIN
  const gate = { stale: refused !== null, href: refused ?? href }
  return [gate, (login) => setRefused(login ?? href)]
}

/** The red circle with a white number: the posts new since the operator last
 * opened the thread; nothing for none. */
export function NewBadge({ n }: { n: number }) {
  return n > 0 ? <span className="asks__new" aria-label={`${n} new`}>{n}</span> : null
}

/** An approval that was posted with no answers of its own reads go / no-go
 * (RT-6.11); a question with none has no fixed answer, so none is drawn. The
 * console never makes up answers. */
const APPROVAL_ANSWERS = ["go", "no-go"]
const KEYS = ["A", "B", "C", "D"]

export function answersOf(ask: Ask): string[] {
  if (ask.answers && ask.answers.length > 0) return ask.answers
  return ask.kind === "approval" ? APPROVAL_ANSWERS : []
}

/** The state column after an answer: "answered: go" for two answers (the word),
 * "answered: A" for more (the key cap), "answered" when the answer was a reply or
 * the bus did not say which one. */
export function answeredText(ask: Ask): string {
  const list = answersOf(ask)
  const at = ask.chosen == null ? -1 : list.indexOf(ask.chosen)
  if (at < 0) return "answered"
  return list.length > 2 ? `answered: ${KEYS[at]}` : `answered: ${list[at]}`
}

/** The asks (#285): one row each with "for you" while the ask waits on you (the strongest
 * mark, in every view) or "may answer" (weaker), the need with agent, home, asked human and kind
 * below it, the age, the state ("answered: go" replaces it once answered), and the
 * thread button with its post count and the red count of replies by others since
 * the operator last opened the thread. A click on the
 * row unfolds it: the need's decision, the answer box and "Chat with agent". Asks
 * the server calls expired (24 h without an answer) stand in a folded section below
 * (ExpiredAsks); those of an agent without fresh presence are "away" (RT-6.43 step 6). The answer buttons send (RT-6.43 step 14) only where the server
 * says the console may answer (`consoleAnswer`: an ask over NATS, whole, open, of a
 * reachable agent on 0.111.0 or later); elsewhere they are disabled and say where to
 * answer (whyNotHere). */
export function Asks({ api, asks, cards = [], reads = {}, operator = null, onThread, onOpenThread,
  notices = null, onAnswered = () => {}, focus = null, loaded = true, onClearFocus = () => {},
  prefs = DEFAULT_PREFS, onPrefs = () => {}, onFollow, onManage, waitingPrompts }: {
  api: ConsoleApi
  /** Open a home's follow form on the Manage page (RT-6.54 step 9); without it no ask offers
   * "Yes, and accept tasks from <owner> here". */
  onFollow?: (home: string) => void
  /** Show the Manage page: where the marker of a setting that ends soon leads (#1493). */
  onManage?: () => void
  /** The open permission prompts among the `notices`, counted as open asks here as in the tab. */
  waitingPrompts?: number
  /** The grouping and the folded groups, remembered per person (#800). */
  prefs?: Prefs
  onPrefs?: (patch: Partial<Prefs>) => void
  asks: Ask[]
  /** The ask a link pointed at (#669, nav.focusOf): unfolded, marked and scrolled to
   * once; the operator may fold it again. */
  focus?: { id: string; by?: string } | null
  /** The asks were read from the bus: only then is an empty list empty, and a focus that matches
   * none "not in your view" rather than "not read yet". */
  loaded?: boolean
  /** "Show all asks" under the note for a focus that matches none. */
  onClearFocus?: () => void
  /** An answer went out from here: the asks are read again (RT-6.43 step 14). */
  onAnswered?: () => void
  /** The warnings about the operator's own login key (Notices, RT-6.34): under the heading,
   * above the asks. */
  notices?: ReactNode
  /** The flock: an ask shows its agent's name as the list does (#199). */
  cards?: readonly AgentCard[]
  /** Per ask, the posts the operator had seen when the thread was last open. */
  reads?: Reads
  /** Who is looking: their own posts in a thread never count as new. */
  operator?: Operator | null
  onThread: (ask: Ask) => void
  /** A click on a post id an ask's texts name: open that post's thread (#1624). */
  onOpenThread: (postId: string) => void
}) {
  const all = [...asks].sort((a, b) =>
    Number(b.forMe) - Number(a.forMe) || a.at - b.at)
  const offers = useFollowOffers(api, operator, onFollow)
  const signer = useSigner(api, operator, asks)
  const waived = useWaived(api, asks)
  const foreign = useForeignData(api, asks, operator)
  const [login, loginStale] = useLoginGate(operator)
  const focused = focusedAsk(all, focus)
  const focusKey = focused ? askKey(focused) : null
  // the filter hides what it does not name, but never the ask a link points at
  const { rows, expired } = shownAsks(all, prefs.asksState, focusKey)
  const [unfolded, setUnfolded] = useState<ReadonlySet<string>>(
    () => (focusKey ? new Set([focusKey]) : new Set()))
  const toggle = (key: string) => setUnfolded((was) => toggled(was, key))
  // a link's ask unfolds and comes into view once, when it is first found: a later
  // read of the asks leaves the operator's folding alone
  const focusRow = useRef<HTMLLIElement | null>(null)
  const shown = useRef<string | null>(null)
  useEffect(() => {
    if (focusKey === null || shown.current === focusKey) return
    shown.current = focusKey
    setUnfolded((was) => (was.has(focusKey) ? was : new Set([...was, focusKey])))
    const row = focusRow.current
    const frame = window.requestAnimationFrame(() => { row?.scrollIntoView?.({ block: "start", behavior: "smooth" }) })
    // a cancelled scroll is not shown yet: the next run (React runs an effect twice in
    // development) scrolls again
    return () => { window.cancelAnimationFrame(frame); shown.current = null }
  }, [focusKey])
  const missing = focus !== null && loaded && focused === null
  // a row that unfolds reads its thread's first page once, and keeps its count (#796)
  const counts = useUnfoldedCounts(api, operator, all, unfolded)
  const row = (ask: Ask) => {
    const key = askKey(ask)
    const fresh = freshOf(counts[key], reads, ask.id)
    return (
      <AskItem key={key} api={api} ask={ask} cards={cards} open={unfolded.has(key)} onToggle={() => toggle(key)}
        waived={waived(ask)} onManage={onManage} onThread={onThread} onOpenThread={onOpenThread}
        total={countOf(counts[key])} fresh={fresh} item={itemProps(key === focusKey, focusRow)}
        {...foreignRow({ ask, api, cards, me: operator, data: foreign, threads: true,
          onAnswered, onLoginStale: loginStale })}
        unfolded={{ onAnswered, who: operator?.username ?? null, memberAnswers: memberRight(operator),
          login, onLoginStale: loginStale }} />
    )
  }
  return (
    <FollowOffersContext.Provider value={offers}><SignerContext.Provider value={signer}>
      <AsksHead rows={all} prompts={waitingPrompts} loaded={loaded} prefs={prefs} onPrefs={onPrefs} />
      {notices}
      {missing && (
        <div className="asks__missing" role="status">
          <span>The ask you followed is not in your view: it was answered and ended, it is outside
            your scope, or it is not yours to see.</span>
          <button type="button" className="linkish asks__missing-all" onClick={onClearFocus}>Show all asks</button>
        </div>
      )}
      <AskGroups groups={groupAsks(rows, prefs.asksBy)} prefs={prefs} onPrefs={onPrefs} focusKey={focusKey}
        empty={rows.length === 0} expired={expired.length} prompts={waitingPrompts} loaded={loaded} state={prefs.asksState}
        row={row} />
      <ExpiredAsks asks={expired} focusKey={focusKey} row={row} />
    </SignerContext.Provider></FollowOffersContext.Provider>
  )
}

/** The answer right `/v1/me` states, as far as an ask's box counts it (#1341): a member's
 * (her `memberView`) alone — the server names `memberAnswers` for an operator too, and hers
 * may still say "none" while her answer right builds up; her view answers where it has the
 * thread, which since #796 every view has, so a "none" must not take her box away. */
const memberRight = (me: Operator | null): MemberAnswers | undefined =>
  me?.memberView === true ? me.memberAnswers : undefined

/** A marked ask's row (ADR-045): its title, only with a looked-up name, and the box that stands open on it
 * where the person can answer here. Nothing for any other ask. */
function foreignRow({ ask, api, cards, me, data, threads, onAnswered, onLoginStale }: {
  ask: Ask; api: ConsoleApi; cards: readonly AgentCard[]; me: Operator | null; data: ForeignData | null
  threads: boolean; onAnswered: () => void; onLoginStale: (href: string | null) => void
}): { title?: string; box?: ReactNode } {
  const info = ask.foreign
  if (!info) return {}
  const title = foreignTitle(info, foreignWho(info, me, data), askerName(ask, cards).text,
    askerName({ by: info.who, displayName: "" }, cards))
  if (me === null || !canAnswer(ask) || !mayType(ask, threads, memberRight(me))) return { title }
  return { title, box: <ForeignBox key={`${askKey(ask)} ${info.iat} ${me.anchor ?? ""}`} api={api} ask={{ ...ask, foreign: info }}
    me={me} data={data} onAnswered={onAnswered} answer={(at) => sendForeign(api, ask, at, onLoginStale)} /> }
}

/** A marked ask's answer at a position, sent as any answer is: "Yes, and here", "Once" or "No". */
async function sendForeign(api: ConsoleApi, ask: Ask, at: number, onLoginStale: (href: string | null) => void) {
  const got = await sendAnswer(api, ask, answersOf(ask), at, ask.cardSha256 ?? null)
  if (got.kind === "refused" && got.login) onLoginStale(got.login)
  return got
}

/** The page's head: how many asks are open, and Group by (#800). */
function AsksHead({ rows, prompts = 0, loaded, prefs, onPrefs }: {
  rows: readonly Ask[]
  /** The open permission prompts, counted here as in the tab (RT-6.13). */
  prompts?: number
  loaded: boolean
  prefs: Prefs
  onPrefs: (patch: Partial<Prefs>) => void
}) {
  // No operator anchor yet (RT-6.43 step 6): "for you" is n/a, never guessed from a name.
  const unmarked = rows.some((a) => a.forMe === null)
  const open = rows.filter(isOpen).length + prompts
  return (
    <div className="page-head">
      <div className="page-head__title">
        <h1>Asks</h1>
        {(loaded || open > 0) && <span className="page-head__sub">
          {open} open
          {unmarked && <> "For you" is n/a without your anchor.</>}
        </span>}
      </div>
      <div className="asks__controls">
        <AskStateFilter prefs={prefs} onPrefs={onPrefs} />
        <AskGroupBy prefs={prefs} onPrefs={onPrefs} />
      </div>
    </div>
  )
}

const STATE_LABEL: Record<AskState, string> = { open: "Open", answered: "Answered", all: "All" }

/** Show: the open asks (default), the answered ones, or all; remembered per person like Group by. The
 * count in the tab and in the head stays the open ones. */
function AskStateFilter({ prefs, onPrefs }: { prefs: Prefs; onPrefs: (patch: Partial<Prefs>) => void }) {
  return (
    <div className="seg" role="group" aria-label="Show the asks">
      <span className="seg__label">Show</span>
      {(Object.keys(STATE_LABEL) as AskState[]).map((id) => (
        <button key={id} type="button" aria-pressed={prefs.asksState === id}
          className={"seg__btn" + (prefs.asksState === id ? " seg__btn--on" : "")}
          onClick={() => onPrefs({ asksState: id })}>{STATE_LABEL[id]}</button>
      ))}
    </div>
  )
}

/** Group by (#800): the Progress page's control, here for the asks. */
function AskGroupBy({ prefs, onPrefs }: { prefs: Prefs; onPrefs: (patch: Partial<Prefs>) => void }) {
  return (
    <div className="seg" role="group" aria-label="Group the asks by">
      <span className="seg__label">Group by</span>
      {(Object.keys(GOAL_BY_LABEL) as GoalBy[]).map((id) => (
        <button key={id} type="button" aria-pressed={prefs.asksBy === id}
          className={"seg__btn" + (prefs.asksBy === id ? " seg__btn--on" : "")}
          onClick={() => onPrefs({ asksBy: id })}>{GOAL_BY_LABEL[id]}</button>
      ))}
    </div>
  )
}

const NONE: Record<AskState, string> = { open: "No ask is open.", answered: "No ask is answered.", all: "No ask." }

/** Whether a page without rows shows no panel at all, instead of one that says there is none. */
function noPanel({ expired, prompts, loaded, state }: {
  expired: number
  prompts: number
  loaded: boolean
  state: AskState
}): boolean {
  if (!loaded) return true   // nothing is known: neither rows nor "none"
  // an open prompt stands above as an open ask: no panel then says there is none
  if (prompts > 0 && state !== "answered") return true
  return expired > 0 && state === "all"
}

/** The asks in their groups (#800), each folding, with its count and how many wait on the
 * operator; a group with one that waits on them stays open. */
function AskGroups({ groups, prefs, onPrefs, focusKey, empty, expired, prompts = 0, loaded, state, row }: {
  groups: AskGroup[]
  prefs: Prefs
  onPrefs: (patch: Partial<Prefs>) => void
  focusKey: string | null
  empty: boolean
  /** How many expired asks stand below: "all" then never says there is none. */
  expired: number
  prompts?: number
  loaded: boolean
  state: AskState
  row: (ask: Ask) => ReactNode
}) {
  if (empty && noPanel({ expired, prompts, loaded, state })) return null
  return (
    <section className="panel asks" aria-label="Asks">
      {groups.map((group) => {
        const held = (g: AskGroup) => askGroupHeld(g, focusKey)
        const folded = askGroupFolded(prefs, group, focusKey)
        const yours = group.asks.filter(waitsOnYou).length
        const fold = askFoldKey(prefs.asksBy, group.key)
        return (
          <div key={group.key} className="asks__group" role="group" aria-label={group.label}>
            {prefs.asksBy !== "none" && (
              <button type="button" className="asks__group-head" aria-expanded={!folded}
                disabled={held(group)}
                title={held(group) ? "Stays open: an ask in it waits on you, or a link points at it"
                  : prefs.asksBy === "repo" ? "The repository each agent states itself" : undefined}
                onClick={() => onPrefs({ asksFolded: { ...prefs.asksFolded, [fold]: !folded } })}>
                <ChevronRight size={14} className={"asks__chev" + (folded ? "" : " asks__chev--open")} aria-hidden="true" />
                <span className="asks__group-name">{group.label}</span>
                <span className="muted small">{group.asks.length} {group.asks.length === 1 ? "ask" : "asks"}
                  {yours > 0 && <> · <span className="chip chip--for-me">{yours} for you</span></>}</span>
              </button>
            )}
            {!folded && <ul className="asks__list">{group.asks.map(row)}</ul>}
          </div>
        )
      })}
      {empty && <p className="asks__empty">{NONE[state]}</p>}
    </section>
  )
}

/** The fold of the expired section: what the person last set, and the link's ask it was set under. */
export interface ExpiredFold { open: boolean; link: string | null }

/** Whether the expired section is open: folded until the person opens it; a link to an ask in it
 * (`link`, its key, #669) opens it, until they fold it under that link. */
export function expiredOpen(fold: ExpiredFold, link: string | null): boolean {
  return (link !== null && fold.link !== link) || fold.open
}

/** The expired asks (#1820), below the open ones: one folded section without groups, nothing
 * without one. They wait on nobody and count nowhere, but stay until their agent ends them. */
function ExpiredAsks({ asks, focusKey, row }: {
  asks: readonly Ask[]
  focusKey: string | null
  row: (ask: Ask) => ReactNode
}) {
  const [fold, setFold] = useState<ExpiredFold>({ open: false, link: null })
  if (asks.length === 0) return null
  const link = asks.some((a) => askKey(a) === focusKey) ? focusKey : null
  const open = expiredOpen(fold, link)
  return (
    <section className="panel asks asks--expired" aria-label="Expired asks">
      <button type="button" className="asks__group-head" aria-expanded={open}
        onClick={() => setFold({ open: !open, link })}>
        <ChevronRight size={14} className={"asks__chev" + (open ? " asks__chev--open" : "")} aria-hidden="true" />
        <span className="asks__group-name">Expired</span>
        <span className="num muted small">{asks.length}</span>
      </button>
      {open && <ul className="asks__list">{asks.map(row)}</ul>}
    </section>
  )
}

/** What makes a row unfold its ask: a click, Enter or the space bar. */
function toggling(open: boolean, onToggle: () => void) {
  return {
    role: "button", tabIndex: 0, "aria-expanded": open, onClick: onToggle,
    onKeyDown: (e: KeyboardEvent) => {
      if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault()
        onToggle()
      }
    },
  }
}

/** Whose the ask is to answer — nobody's once it is answered or expired — and whether it is a
 * foreign request's (ADR-045). */
function RowChips({ ask }: { ask: Ask }) {
  const request = ask.foreign && <span className="chip">request</span>
  if (ask.end === "expired") return <span className="asks__chip">{request}</span>
  return (
    <span className="asks__chip">
      {request}
      {ask.forMe === null && <span className="muted" title="no operator anchor until the login's own record has arrived">n/a</span>}
      {ask.forMe && isOpen(ask) && <span className="chip chip--for-me" title="asked human: you">for you</span>}
      {!ask.forMe && ask.mayAnswer &&
        <span className="chip chip--may-answer" title="an agent whose owner or trusts name you">may answer</span>}
    </span>
  )
}

/** One ask's row and, unfolded, its detail: the ids the need, the card's texts
 * and the decision name resolve through one read, made when the row unfolds
 * and kept for both, the row and the card alike (#1624, #796). */
function AskItem({ api, ask, cards, open, onToggle, onThread, onOpenThread, total, fresh, item,
  waived, onManage, title, box, unfolded }: {
  ask: Ask
  api: ConsoleApi
  cards: readonly AgentCard[]
  waived: Waived | null
  onManage?: () => void
  /** In place of the ask's need. */
  title?: string
  /** Stands open under the row, which then unfolds nothing. */
  box?: ReactNode
  onThread: (ask: Ask) => void
  onOpenThread: (postId: string) => void
  open: boolean
  onToggle: () => void
  total: number | string | undefined
  fresh: number
  item: ReturnType<typeof itemProps>
  /** What the unfolded detail needs beyond the row: the answer's paths. */
  unfolded: { onAnswered: () => void; who: string | null; memberAnswers: MemberAnswers | undefined
    login: LoginGate; onLoginStale: (href: string | null) => void }
}) {
  const texts = [ask.need, ...CARD_PARTS.map(([, key]) => ask[key] ?? ""), ask.decision ?? ""]
  const refs = usePostRefs(api, texts, onOpenThread, cards, open)
  return (
    <AskRow ask={ask} cards={cards} open={open} onToggle={onToggle} onThread={onThread} total={total} fresh={fresh}
      item={item} waived={waived} onManage={onManage} refs={refs} title={title} box={box}>
      <Unfolded api={api} ask={ask} fresh={fresh} refs={refs} onThread={onThread}
        onAnswered={unfolded.onAnswered} who={unfolded.who} memberAnswers={unfolded.memberAnswers}
        onOpenThread={onOpenThread} login={unfolded.login} onLoginStale={unfolded.onLoginStale} />
    </AskRow>
  )
}

/** One ask's row alone: the need as text, only the ids it names become links
 * (#1624) — no other markup, as the row always was; the thread button's number
 * only once the row's unfold read the thread's first page (#796). */
function AskRow({ ask, cards, open, onToggle, onThread, total, fresh, item, children,
  waived, onManage, title, box, refs = null }: {
  ask: Ask
  cards: readonly AgentCard[]
  waived: Waived | null
  onManage?: () => void
  /** In place of the ask's need. */
  title?: string
  /** Stands open under the row, which then unfolds nothing. */
  box?: ReactNode
  /** The ids the need names, resolved by the row's unfold (#796). */
  refs?: PostRefs | null
  onThread: (ask: Ask) => void
  open: boolean
  onToggle: () => void
  total: number | string | undefined
  fresh: number
  item: ReturnType<typeof itemProps>
  children: ReactNode
}) {
  return (
    <li {...item}>
      <div className="asks__row" {...(box ? {} : toggling(open, onToggle))}>
        <RowChips ask={ask} />
        <span className="asks__main">
          <span className="asks__need"><TextWithRefs text={title ?? ask.need} refs={refs} /></span>
          <span className="asks__meta small muted">
            <AgentLabel name={askerName(ask, cards)} /> · {ask.home} · asked{" "}
            {ask.human ?? "no listed human"} · {ask.kind}
            {overNats(ask) && <> · <span title="asked over NATS; answer it here where its buttons show, else on its copy in Mattermost">over NATS</span></>}
          </span>
          <WaivedNote waived={waived} onManage={onManage} />
        </span>
        <span className="asks__age num muted">{since(ask.at)}</span>
        <span className="asks__state">
          {ask.end === "open" && <OpenChip ask={ask} />}
          {ask.end === "answered" && answeredText(ask)}
          {ask.agentGone && <span className="chip chip--away">away</span>}
          <UnsignedChip ask={ask} />
        </span>
        {onThread && <button type="button" className="asks__thread" title="Open the thread"
          aria-label={`Thread, ${total ?? "n/a"} posts, ${fresh} new`}
          onClick={(e) => { e.stopPropagation(); onThread(ask) }}>
          <SpeechBubbleIcon />
          {total !== undefined && <span className="num">{total}</span>}
          <NewBadge n={fresh} />
        </button>}
      </div>
      {box ?? (open && children)}
    </li>
  )
}

/** An open ask's state: "sent" once this login answered an ended agent's ask (#1547), else "open". */
function OpenChip({ ask }: { ask: Ask }) {
  return ask.sent ? <span className="chip chip--sent">sent</span> : <span className="chip chip--open">open</span>
}

/** A row's item: the ask a link pointed at (#669) is marked, current, and held for
 * the scroll. */
function itemProps(focused: boolean, ref: MutableRefObject<HTMLLIElement | null>) {
  return focused
    ? { className: "asks__item asks__item--focus", ref, "aria-current": "true" as const }
    : { className: "asks__item" }
}

/** The ask a link points at among the rows (#669): the one with that id and asker,
 * or with the id alone when the link names no asker; null when none is in view. */
export function focusedAsk(rows: readonly Ask[], focus: { id: string; by?: string } | null): Ask | null {
  if (focus === null) return null
  return rows.find((a) => a.id === focus.id && (focus.by === undefined || a.by === focus.by)) ?? null
}

/** The card's texts in the design's order, each with its caption above it. */
const CARD_PARTS = [["Context", "context"], ["Recommendation", "recommendation"], ["Where", "where"]] as const

/** What the unfolded row shows of an ask: its card (Context, Recommendation, Where,
 * each with its caption above the text; an empty one is left out with its caption),
 * the answer box with the decision's wording and the ask's own answers. The API
 * hands the card only to the asked human and to those the asking agent trusts
 * ("may answer"), who also get the answer box; everybody else reads the title and
 * the answers an approval always has (go / no-go) as plain text. Context,
 * recommendation and where are the ask's Markdown, rendered inert (#519,
 * markdown.tsx); the decision's wording, which an approval counts for, is plain
 * text exactly as written, white space and line breaks kept, a fenced block in it set
 * in a monospaced box (Decision.tsx). Long texts wrap,
 * never cut. The box's buttons send where the console may answer (AnswerHere); while
 * the server refused an answer as `login_stale`, "Log in again" stands in their place
 * (LoginAgain).
 * "Chat with agent" comes last, below the card, at its left edge. */
export function Unfolded({ api, ask, fresh, onThread, memberAnswers, onAnswered = () => {}, who = null,
  onOpenThread, login = FRESH_GATE, onLoginStale = () => {}, refs = null }: {
  api: ConsoleApi
  ask: Ask
  fresh: number
  onThread: (ask: Ask) => void
  /** A click on a post id the card's texts name: open that post's thread (#1624). */
  onOpenThread: (postId: string) => void
  /** The ids the need, the card's texts and the decision name, resolved once for
   * the row and the card alike by the row's unfold (#796). */
  refs?: PostRefs | null
  /** A member's right to answer here (#1341); absent for an operator. */
  memberAnswers?: MemberAnswers
  onAnswered?: () => void
  /** The operator's username, which an answer goes out as (the server takes it from the login). */
  who?: string | null
  /** Whether the login is too old to answer here, and the way to a fresh one. */
  login?: LoginGate
  /** The server refused an answer as `login_stale`, with the path of a fresh login. */
  onLoginStale?: (href: string | null) => void
}) {
  const mine = mayType(ask, true, memberAnswers)
  const answered = ask.end === "answered"
  const list = answersOf(ask)
  const remark = remarkField(api, ask, mine, onThread, who)
  return (
    <div className="asks__unfolded">
      <UnsignedNote ask={ask} />
      <div className="asks__unfolded-main">
        {CARD_PARTS.map(([caption, key]) => {
          // the start is kept: an indented ``` there is text, and trimmed it would open a block (#1692)
          const text = ask[key]?.trimEnd()
          return text ? (
            <div key={key} className="asks__part">
              <p className="small muted asks__caption">{caption}</p>
              <Markdown className="asks__text" text={text} refs={refs} />
            </div>
          ) : null
        })}
        {mine && !answered && <AnswerBox api={api} ask={ask} answers={list} onAnswered={onAnswered} who={who}
          login={login} onLoginStale={onLoginStale} threads={onThread !== null} remark={remark} refs={refs} />}
        <RefusedNote ask={ask} />
        {(!mine || answered) && list.length > 0 && <AnswersText ask={ask} answers={list} />}
        {answered && <Answered ask={ask} remark={remark} />}
        <ReaderNote mine={mine} member={memberAnswers} ask={ask} />
      </div>
      <ChatButton ask={ask} fresh={fresh} onThread={onThread} />
    </div>
  )
}

/** The free-text field (ADR-031): for an operator the ask is meant for, where the server says
 * a text can reach the agent; else null. */
function remarkField(api: ConsoleApi, ask: Ask, mine: boolean, onThread: ((ask: Ask) => void) | null,
  who: string | null): ReactNode {
  return mine && onThread !== null && ask.consoleRemark === true
    ? <RemarkBox api={api} ask={ask} who={who} /> : null
}

/** What stands under an answered ask: the field, which has no answer box then, in a box of
 * its own, and where the answer is. */
function Answered({ ask, remark }: { ask: Ask; remark: ReactNode }) {
  return (
    <>
      {remark && <div className="asks__box">{remark}</div>}
      <p className="muted">{answeredText(ask)}; the answer stands in the thread.</p>
    </>
  )
}

/** Whether the answer box stands under an ask: it is for the person or they may answer it,
 * and their view answers at all — a member's (her `memberView`, #1341) where her
 * `memberAnswers` says so (memberRight gates it), any other view where it has the thread. */
function mayType(ask: Ask, threads: boolean, member: MemberAnswers | undefined): boolean {
  // a member answers where `/v1/me` says so (#1341); an operator where the view has
  // the thread — which since #796 every view has, so the operator's word is `threads`
  const may = member === undefined ? threads : member === "yes"
  return may && (ask.forMe === true || ask.mayAnswer === true)
}

/** What a member reads under an ask of hers without an answer box (#1341): the chat counts
 * while she has no key, the agent's terminal always. */
const NOT_HERE = "You cannot answer here: answer it in the chat or in the agent's terminal."

/** A member's line: whose the ask is, or why her own cannot be answered here. */
function memberNote(ask: Ask): string {
  if (ask.forMe === true || ask.mayAnswer === true) return NOT_HERE
  return `This ask is ${ask.human ? `${ask.human}'s` : "not yours"} to answer; you read it.`
}

/** Under an unfolded ask without an answer box: for a member whose it is or why hers
 * cannot be answered here (#1341), for an ask not the reader's to answer that word,
 * for anyone else the chat. */
function ReaderNote({ mine, member, ask }: {
  mine: boolean; member?: MemberAnswers; ask: Ask
}) {
  if (mine) return null
  if (member) return <p className="muted">{memberNote(ask)}</p>
  if (ask.forMe !== true && ask.mayAnswer !== true)
    return <p className="muted">This ask is not meant for you; you read it.</p>
  return <p className="muted">You read this ask here; answer it in the chat, where its agent posted it.</p>
}

/** "Chat with agent", none in a member's read-only view. */
function ChatButton({ ask, fresh, onThread }: { ask: Ask; fresh: number; onThread: ((ask: Ask) => void) | null }) {
  if (onThread === null) return null
  return (
    <button type="button" className="asks__chat" onClick={() => onThread(ask)}>
      Chat with agent <NewBadge n={fresh} />
    </button>
  )
}

/** The answer box of an ask the operator may answer: the decision's wording an approval
 * counts for, plain text exactly as written; for whom it is meant; the answers as buttons
 * that send (AnswerHere) where the console may answer, else disabled with the reason. Where
 * they would send but the server refused an answer as `login_stale`, "Log in again" stands
 * in their place. */
function AnswerBox({ api, ask, answers, onAnswered, who, login, onLoginStale, threads, remark, refs = null }: {
  api: ConsoleApi
  ask: Ask
  answers: string[]
  onAnswered: () => void
  who: string | null
  login: LoginGate
  onLoginStale: (href: string | null) => void
  /** Whether this view reads threads: a member's does not (ADR-035). */
  threads: boolean
  /** The free-text field under the answers, null where it cannot reach the agent. */
  remark: ReactNode
  /** The ids the decision names, resolved once for the whole ask (#796). */
  refs?: PostRefs | null
}) {
  const expired = ask.end === "expired"
  const decision = ask.decision?.trim() ?? ""
  const here = canAnswer(ask)
  const waited = useClassWaitedLong(api, ask)
  return (
    <div className="asks__box" aria-label="Answer">
      {ask.kind === "approval" && (decision
        ? <div className="asks__counts">
            <p>{approvalHeading(expired)}</p>
            <Decision text={ask.decision ?? ""} refs={refs} />
          </div>
        : <p className="asks__counts muted">The ask states no decision of its own; read {threads ? "its thread" : "it in the chat"} before you answer.</p>
      )}
      {!ask.forMe && ask.human &&
        <p className="muted small">Meant for {ask.human}; you may answer because the asking agent trusts you.</p>}
      {!expired && answers.length > 0 && <AnswerArea api={api} ask={ask} answers={answers} onAnswered={onAnswered}
        who={who} login={login} onLoginStale={onLoginStale} />}
      <DisabledWhy ask={ask} expired={expired} here={here} waited={waited && !login.stale ? answers : null} />
      {remark}
    </div>
  )
}

/** The buttons of an answer box: those that send, else disabled ones (those of a sent answer keep it
 * pressed), else the way to a fresh login. */
function AnswerArea({ api, ask, answers, onAnswered, who, login, onLoginStale }: {
  api: ConsoleApi
  ask: Ask
  answers: string[]
  onAnswered: () => void
  who: string | null
  login: LoginGate
  onLoginStale: (href: string | null) => void
}) {
  const here = canAnswer(ask)
  if (here && !login.stale) {
    return <AnswerHere api={api} ask={ask} answers={answers} onAnswered={onAnswered} who={who}
      onLoginStale={onLoginStale} />
  }
  if (ask.sent) {
    // after a yes the "no" still goes: with a login too old for it, the way to a fresh one stands below
    return (<>
      <SentButtons answers={answers} sent={ask.sent} />
      {here && stillGoes(answers, ask.sent, 1) && <LoginAgain href={login.href} />}
    </>)
  }
  return here ? <LoginAgain href={login.href} /> : <AnswerButtons answers={answers} why={whyNotHere(ask)} />
}

/** The line under disabled buttons: an expired ask, one the console cannot answer, and one whose class has
 * not come for long (#1767; `waited`: its answers). None for an ended agent once this login sent an answer
 * (#1547), nor the class line for one: its terminal is gone. */
function DisabledWhy({ ask, expired, here, waited }: {
  ask: Ask; expired: boolean; here: boolean; waited: readonly string[] | null
}) {
  if (!expired && (ask.sent || (here && (waited === null || ask.agentGone)))) return null
  return (
    <p className="muted small asks__why">
      {expired ? "Expired: older than 24 hours, an answer approves nothing."
        : here && waited !== null ? classNeverCame(ask, waited) : `Disabled: ${whyNotHere(ask)}.`}
    </p>
  )
}

/** Why the class is missing the console cannot know, so the line says only what is disabled (the "no" of a
 * go / no-go ask still goes) and where an answer counts on every host: the agent's terminal. */
function classNeverCame(ask: Ask, answers: readonly string[]): string {
  const noGoes = answers.length === 2 && !awaitsClass(ask, "no")
  return `${noGoes ? `“${answers[0]}” is disabled` : "Disabled"}: answer at the agent's terminal.`
}

/** The heading above an approval's decision: an expired ask approves nothing (#311 point 8),
 * so its decision is shown as what it asked, never as what an answer would approve. */
export function approvalHeading(expired: boolean): string {
  return expired ? "It asked for approval of:" : "This counts as your approval of:"
}

/** The note of an ask an approval without a signature is enough for (RT-6.52 step 1b), else nothing. In the
 * last 7 days of the setting it names the end, amber, and leads to the Manage page (#1493). */
export function WaivedNote({ waived, onManage }: { waived: Waived | null; onManage?: () => void }) {
  if (waived === null) return null
  if (waived.until === null) return <span className="asks__waived"><span className="chip">{WAIVED_MARK}</span></span>
  const click = (e: MouseEvent<HTMLAnchorElement>) => {
    e.stopPropagation() // not the row's fold
    if (!onManage || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return
    e.preventDefault()
    onManage()
  }
  return (
    <span className="asks__waived">
      <a className="term-soon" href={searchOf({ view: "homes" })} onClick={click}>
        <ClockIcon />{WAIVED_MARK} until {shortDay(waived.until)}
      </a>
    </span>
  )
}

/** The chip of an open ask whose host dropped an unsigned answer (#1265), else nothing. */
function UnsignedChip({ ask }: { ask: Ask }) {
  if (!ask.unsignedReaction || ask.end !== "open") return null
  return <span className="chip chip--unsigned" title={UNSIGNED_NOTE}>{unsignedMark(ask.unsignedReaction.emoji)} unsigned</span>
}

/** The note on the unfolded card of an open ask whose host dropped an unsigned answer (#1265). */
function UnsignedNote({ ask }: { ask: Ask }) {
  if (!ask.unsignedReaction || ask.end !== "open") return null
  return (
    <p className="asks__unsigned" role="note">
      {unsignedMark(ask.unsignedReaction.emoji)} in Mattermost, unsigned: sign here. {UNSIGNED_NOTE}
    </p>
  )
}

/** What an unsigned answer in Mattermost is on a host that pins keys (RT-6.52): a note, no answer. */
export const UNSIGNED_NOTE = "The asking host pins keys, so an answer in Mattermost counts only signed: answer here with your passkey."

/** What the person reads when the asking host refused their signed answer (#1881, RT-6.56 step 5b): one
 * sentence by the rule of the host's `approvals.verify` that refused it, the drafts of 7dw7 verbatim. A
 * rule this console does not know says nothing: the note is a help, never a word about the answer. */
const REFUSED_NOTE: Readonly<Record<string, string>> = {
  card: "The question changed. It will be asked again.",
  "not-pinned": "This agent's host does not count your passkey for approvals.",
  signer: "This agent's host does not count your passkey for approvals.",
  certificate: "Sign in to the console again, then answer once more.",
  "iat-future": "The clocks differ. Try again in a minute.",
}

/** The sentence of a refusing rule, null for an ask without a note or a rule this console does not know. */
export function refusedText(rule: string | undefined): string | null {
  return rule === undefined ? null : REFUSED_NOTE[rule] ?? null
}

/** The note under the answer buttons of an open ask whose host refused the signature (#1881): what the
 * person can do next, in the style of UnsignedNote. Never an answer: it changes nothing of the ask. */
function RefusedNote({ ask }: { ask: Ask }) {
  const text = ask.end === "open" ? refusedText(ask.refused) : null
  if (text === null) return null
  return <p className="asks__refused" role="note">{text}</p>
}

/** The mark of an unsigned answer: 👍 or 👎 for those two, a plain word for any other emoji or a reply. */
export function unsignedMark(emoji: string): string {
  return emoji === "+1" || emoji === "thumbsup" ? "👍" : emoji === "-1" || emoji === "thumbsdown" ? "👎" : "A reply"
}

/** Whether the console may answer this ask here (RT-6.43 step 14): the server said so for
 * it (an ask over NATS, whole, open, of a reachable agent on a release that reads console
 * answers) and gave its card hash. A hint: the server checks every point again. */
export function canAnswer(ask: Ask): boolean {
  return ask.consoleAnswer === true && (ask.cut !== true || ask.full === true) && typeof ask.cardSha256 === "string"
    && ask.cardSha256.length === 64 && ask.end === "open"
    && (ask.forMe === true || ask.mayAnswer === true)
}

/** Why an ask's buttons are disabled, and where to answer instead. */
export function whyNotHere(ask: Ask): string {
  if (!isNatsPostId(ask.id)) return "an ask in Mattermost is answered in the chat"
  if (ask.consoleAnswer === undefined) return answerDisabled(ask)   // a server before console answers
  if (ask.outsideHome) return "asked outside the agent's home (the lobby or a guest channel), where the console cannot answer: answer in the chat"
  if (ask.cut && ask.full !== true) return "the console does not hold this ask's whole wording: answer it in Mattermost"
  if (ask.agentGone) return "the asking agent is gone, so an answer would be lost: answer in Mattermost"
  return "the asking agent's release does not take answers from the console: answer in Mattermost"
}

/** The choice an answer at position `at` sends (docs/protocol.md): go or no for two
 * answers (the first or the second), A to D by position for three or four. */
export function choiceOf(answers: readonly string[], at: number): AnswerChoice {
  if (answers.length === 2) return at === 0 ? "go" : "no"
  return (["A", "B", "C", "D"] as const)[at]
}

/** What a refusal of the server (its `state`) means for the person. */
export const REFUSED: Record<string, string> = {
  card: "The ask changed since this page showed it. It is read again: check it and answer again.",
  choice: "That answer is not one this ask offers.",
  ambiguous: "Another agent lists the same ask: answer it in the chat.",
  cut: "The console does not hold this ask's whole wording: answer it in Mattermost.",
  agent_gone: "The asking agent is gone, so an answer now would be lost.",
  agent_release: "The asking agent's release does not take answers from the console: answer in Mattermost.",
  expired: "Older than 24 hours: an answer approves nothing.",
  unknown: "This ask is no longer open for you.",
  no_right: "The bus refused this answer here. If the agent trusted you only just now, log in again; otherwise your login gives no answer right in this ask's home (a halted home, or one outside the agent's own): answer it in the chat.",
  rate: "Too many answers in a short time: wait a few seconds and try again.",
  unavailable: "Nothing was sent: try again in a moment.",
  cross_site: "Refused as a request from another site: nothing was sent.",
  body: "The console refused the request's form: reload the page and answer again.",
  media_type: "The console refused the request's form: reload the page and answer again.",
  class_unknown: "Nothing was sent: try again in a moment.",
}

export type Outcome =
  | { kind: "sent" | "confirmed" }
  | { kind: "refused"; text: string; login: string | null; again?: string }
  | { kind: "unsure"; text: string }

/** What the answer buttons hold: the picked answer's position and the card hash it was
 * picked on, a send under way, and what the last send came to. */
export interface AnswerState {
  picked: number | null; card: string | null; busy: boolean; outcome: Outcome | null
  /** The server has said `sent` for this ask (#1547, serverSays). */
  serverSent?: boolean
  /** The answer that last went out from this box: it wins over the server's `sent` until the server names
   * the same one, so a "no" just sent after a yes is not shown as not sent meanwhile. */
  justSent?: AnswerChoice
  /** The host's refusal was read while the send still ran (hostRefused): the send's end frees the buttons. */
  refusedMeanwhile?: boolean
}
export type AnswerAction =
  | { type: "pick"; at: number; card?: string; again?: boolean } | { type: "cancel" } | { type: "sending" }
  | { type: "card"; card: string } | { type: "server"; sent: boolean; answer?: AnswerChoice }
  | { type: "refused" }
  | { type: "done"; outcome: Outcome; choice?: AnswerChoice }
export const ANSWER_START: AnswerState = { picked: null, card: null, busy: false, outcome: null }

const sentAlready = (s: AnswerState): boolean =>
  s.outcome?.kind === "sent" || s.outcome?.kind === "confirmed"

/** The buttons' steps, pure: a pick only marks an answer and the card it was made on
 * (nothing is sent), Cancel clears it, Send marks the send under way, its end records the
 * outcome and clears the pick. A pick or a Cancel while a send runs, or a pick after one
 * went out, changes nothing. A new card (the ask's wording read again and changed) clears
 * a pick made on the old one: the person decides again on what is shown now. */
/** No answer is picked while one is being sent, nor after one went out; `again`: the server says the ask
 * still takes one (#1547). */
const noPick = (s: AnswerState, again = false): boolean => s.busy || (sentAlready(s) && !again)

/** The server's word on an ended agent's ask (#1547): once it said "sent" and says it no more (a signed
 * approval's `exp` passed, or the agent published a newer record), the open card forgets what it sent. */
function serverSays(s: AnswerState, sent: boolean, answer?: AnswerChoice): AnswerState {
  if (!sent) {
    if (!s.serverSent) return s
    // a send under way keeps its pick and its lock; its end then stands without the server's `sent`
    return s.busy ? { ...s, serverSent: false, justSent: undefined } : ANSWER_START
  }
  const caughtUp = s.justSent !== undefined && s.justSent === answer
  if (s.serverSent && !caughtUp) return s
  return { ...s, serverSent: true, justSent: caughtUp ? undefined : s.justSent }
}

/** The asking host refused the answer this box sent (#1881, RT-6.56 step 5b): the box forgets it, so the
 * buttons answer again as the note below them says. The server's own `sent` stays; a send under way keeps its
 * lock and the refusal is remembered for its end (sendEnded), since the page reads it only once. */
function hostRefused(s: AnswerState): AnswerState {
  if (s.serverSent) return s
  return s.busy ? { ...s, refusedMeanwhile: true } : ANSWER_START
}

/** A send's end: the pick is cleared, and an answer that went out is remembered, unless the host refused it
 * meanwhile (`refusedMeanwhile`): then the box forgets it as hostRefused does. A send that failed says so. */
function sendEnded(s: AnswerState, outcome: Outcome, choice?: AnswerChoice): AnswerState {
  const next: AnswerState = { ...ANSWER_START, outcome, serverSent: s.serverSent, justSent: s.justSent }
  if (!sentAlready(next)) return next
  return s.refusedMeanwhile ? hostRefused(next) : { ...next, justSent: choice }
}

/** A new card clears a pick made on the old one; not while a send runs. */
const newCard = (s: AnswerState, card: string): AnswerState =>
  s.picked === null || s.busy || s.card === card ? s : { ...s, picked: null, card: null }

export function answerStep(s: AnswerState, a: AnswerAction): AnswerState {
  switch (a.type) {
    case "pick": return noPick(s, a.again) ? s : { ...s, picked: a.at, card: a.card ?? null, outcome: null }
    case "cancel": return s.busy ? s : { ...s, picked: null, card: null }
    case "card": return newCard(s, a.card)
    case "sending": return s.picked === null || s.busy ? s : { ...s, busy: true }
    case "done": return sendEnded(s, a.outcome, a.choice)
    case "server": return serverSays(s, a.sent, a.answer)
    case "refused": return hostRefused(s)
  }
}

/** A held Enter must not pass both steps: focus moves to Send on the pick, and the key's
 * repeat would click it. A repeated key press on Send does nothing. */
export function holdKeyRepeat(e: { repeat: boolean; preventDefault: () => void }): void {
  if (e.repeat) e.preventDefault()
}

/** RT-6.56: a classed ask's yes is signed first; nothing is sent without its gesture. */
async function signFirst(sign: Sign | null, choice: AnswerChoice, card: string): Promise<{ kind: "signed"; proof: string | null } | Outcome> {
  try {
    return { kind: "signed", proof: sign ? await sign(choice, card) : null }
  } catch (err) {
    return { kind: "refused", login: null,
             text: `Not sent: the answer was not signed (${err instanceof Error ? err.message : String(err)}).` }
  }
}

/** Send the answer at position `at` (the choice by position, and the card hash the pick was
 * made on, else the one the server gave), and say what came of it. A refusal names its reason; a stale login carries the
 * link to log in again; a 401 means the session ended (the page goes to the login); a
 * failure after the request left may or may not have reached the server, and a second
 * try within a minute is never sent twice. */
export async function sendAnswer(api: ConsoleApi, ask: Ask, answers: readonly string[],
                                 at: number, card: string | null = null,
                                 sign: Sign | null = null): Promise<Outcome> {
  const choice = choiceOf(answers, at)
  const shown = card ? { ...ask, cardSha256: card } : ask
  const signed = await signFirst(sign, choice, shown.cardSha256 ?? "")
  if (signed.kind !== "signed") return signed
  const { proof } = signed
  try {
    const kind = await api.answerAsk(shown, choice, proof)
    rememberSent(api, shown, kind)
    return { kind }
  } catch (err) {
    if (err instanceof AnswerRefused) {
      return err.state === "login_stale"
        ? { kind: "refused", login: err.login,
            text: "Your login no longer carries the right to answer: log in again to answer." }
        // #1088: no stale gate, but the way to a fresh login, for a trust that came only just now
        : err.state === "no_right" && err.login
          ? { kind: "refused", login: null, again: err.login, text: REFUSED.no_right }
          : { kind: "refused", login: null, text: REFUSED[err.state] ?? `Not sent (${err.state}).` }
    }
    if (err instanceof SignedOutError) {
      return { kind: "refused", login: null,
               text: "Your console session ended: the page goes to the login. Nothing was sent." }
    }
    return { kind: "unsure",
             text: "The answer may not have been sent: try again (the same answer within a minute is not sent twice)." }
  }
}

/** Where the focus goes as the answer box changes: to Send on a pick, back to the picked answer after a
 * Cancel or a refusal, and to the status region while a send runs and after it, the buttons being gone or
 * disabled then. */
function useAnswerFocus(state: AnswerState, { buttons, sendButton, status, last }: {
  buttons: { current: (HTMLButtonElement | null)[] }
  sendButton: { current: HTMLButtonElement | null }
  status: { current: HTMLDivElement | null }
  last: { current: number | null }
}): void {
  useEffect(() => {
    if (state.busy) status.current?.focus()
    else if (state.picked !== null) sendButton.current?.focus()
    else if (last.current === null) return
    else if (sentAlready(state)) status.current?.focus()
    else buttons.current[last.current]?.focus()
  }, [state])
}

/** The answer buttons that send (RT-6.43 step 14): a click picks an answer, a second
 * step sends it, so a stray click approves nothing. What went out, and what the server
 * refused, is said below the buttons; a login whose answer right ended gets the link to
 * log in again first. Who answers is never sent: the server takes it from the login. Focus
 * goes to Send once an answer is picked, and back to that answer after Send or Cancel.
 * A `login_stale` refusal turns the page's login gate (onLoginStale): "Log in again"
 * then stands in place of the buttons in every answer box. */
function AnswerHere({ api, ask, answers, onAnswered, who, onLoginStale }: {
  api: ConsoleApi
  ask: Ask
  answers: string[]
  onAnswered: () => void
  who: string | null
  onLoginStale: (href: string | null) => void
}) {
  const [state, dispatch] = useReducer(answerStep, ANSWER_START)
  const buttons = useRef<(HTMLButtonElement | null)[]>([])
  const sendButton = useRef<HTMLButtonElement | null>(null)
  const status = useRef<HTMLDivElement | null>(null)
  const last = useRef<number | null>(null)
  const card = ask.cardSha256 ?? ""
  const offer = useFollowOffer(ask, answers)
  const [andFollow, setAndFollow] = useState(false)
  const { sign, pick } = useAnswerSign(ask)
  useEffect(() => { dispatch({ type: "card", card }) }, [card])
  useEffect(() => {
    if (ask.sent === undefined) last.current = null   // buttons that come back take no focus
    dispatch({ type: "server", sent: ask.sent !== undefined, answer: ask.sent })
  }, [ask.sent])
  const refusedAt = refusedText(ask.refused) === null ? undefined : ask.refusedAt
  useEffect(() => { if (refusedAt !== undefined) dispatch({ type: "refused" }) }, [refusedAt])
  useAnswerFocus(state, { buttons, sendButton, status, last })
  const send = async (at: number, pickedOn: string | null) => {
    dispatch({ type: "sending" })
    const outcome = await sendAnswer(api, ask, answers, at, pickedOn, sign)
    dispatch({ type: "done", outcome, choice: choiceOf(answers, at) })
    if (outcome.kind === "refused" && outcome.login) onLoginStale(outcome.login)
    if (outcome.kind !== "refused" || outcome.text === REFUSED.card) onAnswered()
    // RT-6.54 step 9: the yes is out (or taken); the follow is the form's own act, with the passkey
    if (andFollow && offer && (outcome.kind === "confirmed" || outcome.kind === "sent")) offer.go()
  }
  return (<>
    <AskSigns ask={ask} pick={pick} />
    <AnswerView answers={answers} state={state} buttons={buttons} sendButton={sendButton} status={status} who={who}
      away={ask.agentGone}
      sent={ask.sent}
      follow={offer ? { offer, picked: andFollow } : undefined}
      held={(at) => awaitsClass(ask, choiceOf(answers, at))}
      earlier={sentBefore(api, ask)}
      onPick={(at, follow = false) => {
        last.current = at
        setAndFollow(follow)
        dispatch({ type: "pick", at, card, again: ask.sent !== undefined })
      }}
      onSend={(at) => { void send(at, state.card) }}
      onCancel={() => { setAndFollow(false); dispatch({ type: "cancel" }) }} />
  </>)
}

/** The "Sent" line to show: of the answer just sent, else of one sent before on this card (#1767), none while
 * a send runs. */
function wentOf({ busy, outcome }: AnswerState, earlier: Sent | undefined): Sent | undefined {
  if (outcome?.kind === "sent" || outcome?.kind === "confirmed") return outcome.kind
  return busy ? undefined : earlier
}

/** What the answer buttons show for a state (AnswerHere keeps the state). */
export function AnswerView({ answers, state, buttons, sendButton, status, who = null, away = false, sent, follow, held, earlier, onPick, onSend, onCancel }: {
  answers: readonly string[]
  /** The asking agent's session ended (#1547): a sent answer gets no line; the row's chips say it. */
  away?: boolean
  /** The answer this login already sent to an ended agent's ask (#1547): pressed, and after a yes of two
   * answers only the "no" still goes. */
  sent?: AnswerChoice
  /** The answers that wait for the ask's class (#1767): their buttons are disabled. */
  held?: (at: number) => boolean
  /** An answer that went out on this card before the box was drawn anew: its line stays, the buttons answer
   * again. */
  earlier?: Sent
  /** "Yes, and accept tasks from <owner> here" (RT-6.54 step 9): the offer, and whether it is what was picked. */
  follow?: { offer: FollowOffer; picked: boolean }
  state: AnswerState
  buttons?: { current: (HTMLButtonElement | null)[] }
  sendButton?: { current: HTMLButtonElement | null }
  status?: { current: HTMLDivElement | null }
  /** The operator's username, which the answer goes out as. */
  who?: string | null
  onPick: (at: number, follow?: boolean) => void
  onSend: (at: number) => void
  onCancel: () => void
}) {
  const { busy, outcome } = state
  const as = who ? `as ${who}` : "under your name"
  const went = wentOf(state, earlier)
  return (
    <>
      {!busy && <AnswerChoices answers={answers} state={state} buttons={buttons} sendButton={sendButton}
        sent={sent} follow={follow} held={held} onPick={onPick} onSend={onSend} onCancel={onCancel} />}
      {/* One live region, there from the start, so its new text is announced; focus goes here
          while a send runs (#1598) and after it, since the buttons are gone or disabled then. */}
      <div role="status" tabIndex={-1} ref={(el) => { if (status) status.current = el }}>
        {busy && <p className="small muted">Sending…</p>}
        {went === "confirmed" && <p className="small asks__why">Answered: the agent took it.</p>}
        {away && outcome?.kind === "sent" && <p className="sr-only">Sent</p>}
        {went === "sent" && !away && <p className="small asks__why">
          Sent {as}. The agent has not shown it yet; its server decides whether it counts.</p>}
        {outcome?.kind === "unsure" && <p className="small asks__why">{outcome.text}</p>}
      </div>
      {outcome?.kind === "refused" && <RefusedLine text={outcome.text} login={outcome.login ?? outcome.again ?? null} />}
    </>
  )
}

/** The answer buttons, the follow offer and the second step that sends; gone while a send runs (#1598). */
function AnswerChoices({ answers, state, buttons, sendButton, sent: served, follow, held = () => false, onPick,
  onSend, onCancel }:
  Omit<Parameters<typeof AnswerView>[0], "status" | "who">) {
  const { picked } = state
  // what this box just sent wins over an older `sent` of the server's
  const earlier = served && (state.justSent ?? served)
  const following = follow?.picked === true && picked === 0
  const sent = sentAlready(state)
  const off = (at: number) => earlier === undefined ? sent : !stillGoes(answers, earlier, at)
  const pressed = (at: number) => picked === null && earlier !== undefined
    ? choiceOf(answers, at) === earlier : picked === at && !(following && at === 0)
  return (
    <>
      <div className={`asks__answers asks__answers--${answers.length === 2 ? "side" : "stack"}`}>
        {answers.map((a, i) => (
          <button key={i} type="button" disabled={off(i) || held(i)} aria-pressed={pressed(i)}
            ref={(el) => { if (buttons) buttons.current[i] = el }}
            onClick={() => onPick(i)}>
            {answers.length > 2 && <kbd className="asks__key">{KEYS[i]}</kbd>}<span>{a}</span>
          </button>
        ))}
      </div>
      <FollowButton follow={follow} sent={sent || earlier !== undefined} held={held(0)} pressed={following} onPick={onPick} />
      {picked !== null && !sent && (
        <div className="asks__confirm" role="group" aria-label="Send the answer">
          <p className="small">
            Send “{answers[picked]}”?
            {following && follow && <> Then the Manage page opens the form to accept tasks from {follow.offer.owner}'s
              coordinator in {follow.offer.home}: this answer counts for this one ask, and your agents accept them
              only once you save that form with your passkey.</>}
          </p>
          <button type="button" ref={(el) => { if (sendButton) sendButton.current = el }}
            onKeyDown={holdKeyRepeat} onClick={() => onSend(picked)}>Send</button>
          <button type="button" onClick={onCancel}>Cancel</button>
        </div>
      )}
    </>
  )
}

/** After a yes this login sent to an ended agent, the "no" still goes (#1547); nothing after another answer. */
function stillGoes(answers: readonly string[], sent: AnswerChoice, at: number): boolean {
  return sent === "go" && choiceOf(answers, at) === "no"
}

/** "Yes, and accept tasks from <owner> here" (RT-6.54 step 9), where it is offered. */
function FollowButton({ follow, sent, held, pressed, onPick }: {
  follow: { offer: FollowOffer } | undefined; sent: boolean; held: boolean; pressed: boolean
  onPick: (at: number, follow: boolean) => void
}) {
  if (!follow) return null
  return (
    <div className="asks__answers asks__answers--stack">
      <button type="button" disabled={sent || held} aria-pressed={pressed} onClick={() => onPick(0, true)}>
        <span>Yes, and accept tasks from {follow.offer.owner} here</span>
      </button>
    </div>
  )
}

/** A refusal in words, with the way to a fresh login where one may help: a stale login, or
 * (#1088) a trust the agent gave only after this login's credential. */
function RefusedLine({ text, login }: { text: string; login: string | null }) {
  return (
    <p className="small asks__why" role="alert">
      {text}{login && <> <a className="link" href={loginHref(login)}>Log in again</a></>}</p>
  )
}

/** In place of the answer buttons once the server refused an answer as `login_stale` (RT-6.43
 * step 14; no fresh-login window since 0.127.0, #1167, but a login service before 0.127.0 ends
 * the right 10 minutes after the login):
 * what is missing, why, and the way to a fresh login, as the box's one action. */
export function LoginAgain({ href }: { href: string }) {
  return (
    <div className="asks__login" role="status">
      <p className="asks__login-title">Log in again to answer</p>
      <p className="small">
        The bus no longer lets this login answer: its right to answer has ended. Keycloak
        asks for your password again; then open this ask and answer.
      </p>
      <a className="asks__login-go" href={loginHref(href)}>Log in again</a>
    </div>
  )
}

/** Exactly two answers stand side by side, without letters; more stand below each
 * other with a key cap A to D and the full text. Disabled, with the reason. */
function AnswerButtons({ answers, why }: { answers: string[]; why: string }) {
  if (answers.length === 2) {
    return (
      <div className="asks__answers asks__answers--side">
        {answers.map((a, i) => <button key={i} type="button" disabled title={why}>{a}</button>)}
      </div>
    )
  }
  return (
    <div className="asks__answers asks__answers--stack">
      {answers.map((a, i) => (
        <button key={i} type="button" disabled title={why}>
          <kbd className="asks__key">{KEYS[i]}</kbd><span>{a}</span>
        </button>
      ))}
    </div>
  )
}

/** The answers of an ended agent's ask once this login sent one (#1547): disabled, the sent one
 * pressed. */
function SentButtons({ answers, sent }: { answers: string[]; sent: AnswerChoice }) {
  return (
    <div className={`asks__answers asks__answers--${answers.length === 2 ? "side" : "stack"}`}>
      {answers.map((a, i) => (
        <button key={i} type="button" disabled aria-pressed={choiceOf(answers, i) === sent}>
          {answers.length > 2 && <kbd className="asks__key">{KEYS[i]}</kbd>}<span>{a}</span>
        </button>
      ))}
    </div>
  )
}

/** The answers as plain text, for a reader who may not answer and for an answered
 * ask; the picked one in bold. */
function AnswersText({ ask, answers }: { ask: Ask; answers: string[] }) {
  return (
    <div className="asks__plain">
      <p className="small muted">Answers</p>
      <ul>
        {answers.map((a, i) => (
          <li key={i}>
            {answers.length > 2 && <kbd className="asks__key">{KEYS[i]}</kbd>}
            {a === ask.chosen ? <strong>{a}</strong> : a}
          </li>
        ))}
      </ul>
    </div>
  )
}
