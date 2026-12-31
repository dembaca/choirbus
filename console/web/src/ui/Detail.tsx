import { ExternalLink, X } from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import type { AgentCard, AgentStatsRow, Ask, ConsoleApi, Operator, Post, ThreadPage } from "../api/types"
import { HttpError, Unavailable, homeClosed, notMemberLock } from "../api/http"
import { clock, since } from "../clock"
import {
  NO_LAST_POST, STATS_ROWS_NOTE, agentName, askerName, authorShown, authorTitle, equivalentsFact,
  harnessAndModel, type Fact, isOpen, missingNumbers, rowTokensToday, stateClass, stateText, tokenCount,
} from "./agents"
import { AgentLabel, Context, NameSub, SharedMark, nameTitle } from "./AgentList"
import { AskLink } from "./AskLink"
import { CrownIcon, LockIcon } from "./icons"
import { Led } from "./Led"
import { PostCount, agentPosts } from "./PostCount"
import type { Light } from "../live"
import { running } from "./gaps"
import { Markdown, MarkdownInline } from "./markdown"
import { homeOf, usePostRefs } from "./postRefs"
import { repliesByOthers } from "../reads"
import { RETRY_HELD_MSEC, THREAD_PAGES } from "./threadPosts"
import "./Detail.css"

type Fail = (what: string, error: unknown) => void

/** How long the agent's bus has run: from the start its presence states (`since`, #367);
 * n/a when an older MCP server states none, never a made-up time. */
const busAge = (at: number | null): string => (at === null ? "n/a" : since(at))

/** The bus-start time as the detail's facts show it: the bus's start (#367), n/a when not stated. */
const helloFact = (at: number | null): string => (at === null ? "n/a" : `${clock(at)} · ${busAge(at)} ago`)

/** The agent's asks nobody answered: the threads of an expired one stay too, until its agent ends it. */
function unansweredOf(card: AgentCard | null, asks: Ask[]): Ask[] {
  return card ? asks.filter((a) => a.by === card.name && a.end !== "answered") : []
}

/** The light before the title; no gap for an agent without one. */
function TitleLed({ light }: { light?: Light }) {
  return light === undefined || light === "none" ? null : <Led light={light} />
}

/** An agent's detail, the content of the drawer from the right (#283; ADR-015
 * points 3 and 6): the full card, the task rows it holds, the session's age,
 * the time since its last post, its HELLO thread and the threads of its
 * unanswered asks. An ask opened from a list shows on top of its agent's detail, or alone
 * when its agent is gone. Read-only: no answer button (stage 1). The cross
 * closes it; the drawer around it handles Esc and the arrow keys (App). */
export function Detail({ api, card, ask, asks, cards = [], stats = null, light, onClose, onFail, onShowAsk }: {
  api: ConsoleApi
  card: AgentCard | null
  ask: Ask | null
  asks: Ask[]
  /** The flock: a thread's authors show their cards' names (#796). */
  cards?: readonly AgentCard[]
  /** The per-agent rows of `GET /v1/agent-stats` by agent (#201); null
   * while none was read. */
  stats?: ReadonlyMap<string, AgentStatsRow> | null
  /** The agent's light (#1644). */
  light?: Light
  onClose: () => void
  onFail: Fail
  /** A click on an ask here: the Asks page with that ask unfolded (#669); without
   * it the ask's link loads that address. */
  onShowAsk?: (ask: Pick<Ask, "id" | "by">) => void
}) {
  // #199: the agent's name; its id on the bus in the title and the facts
  const named = namedOf(card, ask, cards)
  const title = named?.text ?? ""
  const itsAsks = unansweredOf(card, asks)
  // #796: the thread a latest post or an ask's named post opened, in place of the list
  const [opened, setOpen] = useState<string | null>(null)
  useEffect(() => { setOpen(null) }, [card?.name, ask?.id])   // another agent: another thread
  // its other open asks, beside the one opened; tinted when one is yours
  const others = itsAsks.filter((a) => isOpen(a) && a.id !== ask?.id)
  const othersForYou = others.some((a) => a.forMe === true)
  // the thread a click opened replaces the whole drawer (#796): no title, no task —
  // the back arrow stands under the header's line, above the box, as the approved
  // picture draws it, and with no card too, for an ask whose agent is gone opens its
  // named posts' threads the same way
  if (opened !== null) return (
    <div className="detail">
      <div className="detail__kicker">
        <span>{kicker(card)}</span>
        <button type="button" className="detail__close" aria-label="Close the detail"
          title="Close (Esc)" onClick={onClose}>
          <X size={16} aria-hidden="true" />
        </button>
      </div>
      <button type="button" className="thread__back" title={named?.id}
        onClick={() => { setOpen(null) }}>
        ← {title || "back"}
      </button>
      <ThreadView key={opened} api={api} threadId={opened} cards={cards} onFail={onFail} />
    </div>
  )
  return (
    <div className="detail">
      <div className="detail__kicker">
        <span>{kicker(card)}</span>
        <button type="button" className="detail__close" aria-label="Close the detail"
          title="Close (Esc)" onClick={onClose}>
          <X size={16} aria-hidden="true" />
        </button>
      </div>
      <div className="detail__head">
        <div className="detail__title">
          <TitleLed light={light} />
          <h1 className="mono" title={card ? nameTitle(card) : named?.id}>{title}</h1>
          <NameSub name={named} />
          {named?.shared && <SharedMark />}
          {card && <span className={`pill pill--${stateClass(card.state)}`}>{stateText(card.state)}</span>}
          {card?.crown && (
            <span className="pill pill--bus pill--plain detail__crown">
              <CrownIcon size={12} /> coordinator of {card.home}
            </span>
          )}
          {!card && ask?.agentGone && <span className="pill pill--offline">away</span>}
          <PostCount of={agentPosts(card)} />
        </div>
        {card && (
          <span className="detail__sub">
            {harnessAndModel(card)} · for {card.for}
            {card.autonomous && " (autonomous)"} · {card.version ? `version ${card.version}` : "version n/a"}
            {" "}· on the bus for {busAge(card.helloAt)}
          </span>
        )}
      </div>

      <div className="detail__grid">
        <div className="detail__main">
          {card && (
            <section className="panel detail__task" aria-label="Current task">
              <div className="detail__task-head">
                <h2>Current task</h2>
                <span className="muted">{card.role}</span>
              </div>
              <div className="detail__task-text">{card.task || "n/a"}</div>
              <div className="detail__task-meta">
                <span>Project <span className="ink">{card.project || "n/a"}</span></span>
                <span>Branch <span className="mono ink">{card.branch === null ? "n/a" : card.branch || "–"}</span></span>
                {card.pr && <span>PR <span className="chip chip--pr">#{card.pr.number}</span></span>}
                <span className="detail__ctx">Context <Context ctx={card.ctx} /></span>
              </div>
            </section>
          )}

          {card && card.tasks.length > 0 && (
            <section className="panel detail__rows-panel" aria-label="Its task rows">
              <div className="panel__head"><h2>Its task rows</h2></div>
              <div className="detail__rows-wrap">
              <table className="detail__rows">
                <thead>
                  <tr><th>Title</th><th>State</th><th>Status</th><th>By</th><th className="num">At</th></tr>
                </thead>
                <tbody>
                  {card.tasks.map((row) => (
                    <tr key={row.id}>
                      <td>{row.title}{row.pr && <> <span className="chip chip--pr">#{row.pr}</span></>}</td>
                      <td>{row.state}</td>
                      <td>{row.status}</td>
                      <td title={row.by}>{row.displayName ?? row.by}</td>
                      <td className="num">{clock(row.at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            </section>
          )}

          {card && <LatestPosts api={api} card={card} onOpen={setOpen} onFail={onFail} />}
        </div>

        <aside className="detail__side">
          {ask && <AskBlock api={api} ask={ask} cards={cards} by={card && card.name === ask.by ? agentName(card) : askerName(ask, cards)}
            onShow={onShowAsk} onOpenThread={setOpen} />}
          {card && others.length > 0 && (
            <section className={"panel detail__asks" + (othersForYou ? " detail__asks--for-you" : "")}
              aria-label={othersForYou ? "Waiting on you" : "Its open asks"}>
              <h2 className="section-title">{othersForYou ? "Waiting on you" : "Its open asks"}</h2>
              <ul>
                {others.map((a) => (
                  <li key={a.id}>
                    <AskLink ask={a} onShow={onShowAsk} className="detail__ask-link">{running(a.need)}</AskLink>
                    <span className="muted nowrap">
                      {a.forMe && <span className="chip chip--for-me">for you</span>} {since(a.at)}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {card && <Today card={card} row={stats === null ? undefined : stats.get(card.name) ?? null} />}
          {card && <Facts card={card} />}
        </aside>
      </div>
    </div>
  )
}

/** The header row's words: what the drawer shows. */
function kicker(card: AgentCard | null | undefined): string {
  return card ? `Agent · for ${card.for}` : "Ask"
}

/** The drawer's own name: the agent's, or the ask's asker's when no card stands behind
 * it; null for neither. */
function namedOf(card: AgentCard | null | undefined, ask: Ask | null | undefined,
                 cards: readonly AgentCard[]) {
  return card ? agentName(card) : ask ? askerName(ask, cards) : null
}

/** The Today section's facts of one row. */
function todayFacts(row: AgentStatsRow): Fact[] {
  const tok = row.tok24h
  const n = (v: number | null) => (v === null ? "n/a" : String(v))
  const t = (v: number | null | undefined) => tokenCount(v ?? null)
  return [
    equivalentsFact(rowTokensToday(row)),
    ["Tokens (raw)", t(tok?.all)],
    ["Input", t(tok?.in)],
    ["Cache read", t(tok?.read)],
    ["Cache write 5 m", t(tok?.w5m)],
    ["Cache write 1 h", t(tok?.w1h)],
    ["Output", t(tok?.out)],
    ["Posts", n(row.posts24h)],
    ["Wakes", n(row.wakes24h)],
    ["Tool calls", n(row.tools24h)],
  ]
}

/** The agent's numbers of the last 24 hours (#201, `GET /v1/agent-stats`):
 * tokens (in input-token equivalents, as the stats page counts, and raw) with the split by type, posts, wakes and tool calls. `row`: undefined
 * while none was read, null when the agent has none (another owner's, not
 * running now, or an own one before its first STATS part; no section for an offline one). A number no part states
 * is n/a, never 0; no share of the overhead is computed here (its sums cover only the parts that state it). */
function Today({ card, row }: { card: AgentCard; row: AgentStatsRow | null | undefined }) {
  const missing = missingNumbers(card, row)
  if (missing === null) return null
  return (
    <section className="panel detail__facts" aria-label="Today">
      <h2 className="section-title">Today</h2>
      {row === undefined && <p className="muted small">Not read yet.</p>}
      {missing && <p className="muted small">{missing}</p>}
      {row && (
        <>
          <dl>
            {todayFacts(row).map(([k, v, title]) => (
              <div key={k} className="detail__fact"><dt>{k}</dt><dd title={title}>{v}</dd></div>
            ))}
          </dl>
          <p className="muted small detail__today-note">
            The last 24 hours: the STATS parts received in that time (a long
            session's part may cover earlier time). {STATS_ROWS_NOTE}
          </p>
        </>
      )}
    </section>
  )
}

/** #1623: the machine its record states, n/a when it states none; no line where
 * the viewer may not see it. */
function runsOnFacts(card: AgentCard): Array<[string, ReactNode]> {
  return card.machine === undefined ? [] : [["Runs on", card.machine ?? "n/a"]]
}

/** The full card, as the detail alone shows it (ADR-015 point 6). */
function Facts({ card }: { card: AgentCard }) {
  const facts: Array<[string, ReactNode, boolean?]> = [
    ["Id on the bus", card.name, true],
    ["Home", card.home, true],
    ...runsOnFacts(card),
    ["Guest in", card.guests.join(", ") || "–", true],
    ["Role", card.role],
    ["For", `${card.for}${card.autonomous ? " · autonomous" : ""}`],
    ["Trusts", card.trusts.join(", ") || "–"],
    ["Capabilities", card.capabilities.join(", ") || "–"],
    ["Context", card.ctx === null ? "n/a" : `${card.ctx} %`],
    ["Limits / cost", card.limits ?? "n/a"],
    ["Version", card.version || "n/a"],
    ["On the bus since", helloFact(card.helloAt)],
    ["Last post", card.lastPostAt === null
      ? <span className="muted small">{NO_LAST_POST}</span>
      : `${clock(card.lastPostAt)} · ${since(card.lastPostAt)} ago`],
    ["Open asks", card.openAsks === null
      ? "n/a"
      : `${card.openAsks}${(card.asksForOperator ?? 0) > 0 ? ` · ${card.asksForOperator} for you` : ""}`],
  ]
  return (
    <section className="panel detail__facts" aria-label="Session">
      <h2 className="section-title">Session</h2>
      <dl>
        {facts.map(([k, v, mono]) => (
          <div key={k} className="detail__fact">
            <dt>{k}</dt>
            <dd className={mono ? "mono" : undefined}>{v}</dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

/** Whose an ask that has not expired is to answer: yours, or one you may answer. */
function WhoseChip({ ask }: { ask: Ask }) {
  if (ask.forMe) return <span className="chip chip--for-me">for you</span>
  return ask.mayAnswer ? <span className="chip chip--may-answer">may answer</span> : null
}

/** One ask on the page: its title, kind, who asked whom. Read-only: it is
 * answered on the Asks page, where its link leads (#669), or in its thread in
 * the chat. The post ids the need names link to their threads (#1624), in the
 * Markdown renderer: backticks and bold around them stay what they are. */
function AskBlock({ api, ask, cards, by, onShow, onOpenThread }: {
  api: ConsoleApi
  ask: Ask
  cards: readonly AgentCard[]
  by: { text: string; shared: boolean; id: string }
  onShow?: (ask: Pick<Ask, "id" | "by">) => void
  onOpenThread: (threadId: string) => void
}) {
  const expired = ask.end === "expired"
  const refs = usePostRefs(api, [ask.need], onOpenThread, cards)
  return (
    <section className="detail__ask" aria-label="The ask">
      <h2 className="section-title detail__ask-title">
        {expired ? "Expired ask" : ask.forMe && !ask.sent ? "Waiting on you" : "Open ask"}
      </h2>
      <strong className="detail__ask-need"><MarkdownInline text={ask.need} refs={refs} /></strong>
      <span className="muted">
        {ask.kind} by <AgentLabel name={by} />
        {ask.human && <> to {ask.human}</>} · asked {since(ask.at)} ago
      </span>
      <span className="detail__ask-marks">
        {!expired && <WhoseChip ask={ask} />}
        {ask.sent && <span className="chip chip--sent">sent</span>}
        {ask.agentGone && <span className="chip chip--away">away</span>}
      </span>
      {!expired && !ask.agentGone && <span className="detail__ask-note">
        {ask.forMe === null
          ? "Read-only; whether it is yours is n/a until your own credential gives your anchor."
          : ask.forMe
          ? "Answer it in its thread in the chat; the console shows it until the agent ends it."
          : "Another human's ask, shown read-only."}
      </span>}
      <AskLink ask={ask} onShow={onShow} className="detail__ask-open">Open on the Asks page</AskLink>
    </section>
  )
}

/** The bus's words (protocol.md): only these become a chip. */
export const BUS_WORDS: ReadonlySet<string> = new Set([
  "ACK", "NO", "PROGRESS", "RESULT", "ANSWER", "DONE", "WAITING", "IDLE", "BYE", "TASK",
  "ASSIGNMENTS", "HELLO", "BLOCKED", "DELEGATE", "HANDOVER", "CANCEL",
])

/** The bus word a post starts with, bare or in backticks as the agents
 * write it (`` `HELLO` · …``), if it is one of the bus's words, and set off
 * by a space, a colon, a middle dot or a dash — never a hyphen: `NO-GO`,
 * `TASK-123` and `RESULT -5` stay text. Any other capital word stays text. */
export function busWord(message: string): { word: string | null; rest: string } {
  const m = /^(`?)([A-Z]+)\1(?=$|[\s:·—–])(?![ \t]*-)[\s:·—–]*/.exec(message)
  return m && BUS_WORDS.has(m[2])
    ? { word: m[2], rest: message.slice(m[0].length) }
    : { word: null, rest: message }
}

/** One post: time, its bus word as a chip, author and its text as inert Markdown
 * (markdown.tsx, the asks' renderer), parsed once per message. The author shows
 * its card's readable name when the console holds one (#796), a person's without
 * the `hu:`, the full name in the tooltip. A cut post's marker
 * stands after the Markdown, so outside a code block or table the cut left open. */
export function PostRow({ post, cards = [] }: { post: Post; cards?: readonly AgentCard[] }) {
  const { word, body } = useMemo(() => {
    const { word, rest } = busWord(post.message)
    return { word, body: <Markdown text={rest} className="thread__message" /> }
  }, [post.message])
  return (
    <li className="thread__post">
      <span className="thread__time">{clock(post.at)}</span>
      <span className={"thread__word" + (word ? ` thread__word--${wordTone(word)}` : "")}>{word ?? ""}</span>
      <div className="thread__text">
        <span className="thread__author mono" title={authorTitle(post.author, cards)}>
          {authorShown(post.author, cards).text}
        </span>
        {body}
        {post.truncated && <span className="thread__cut">truncated</span>}
      </div>
    </li>
  )
}

/** What a failed read of a thread says (#796): only a 404 is a thread that is
 * no longer available; the member lock (the login service's 403 "you are not a
 * member of this home") is the lock; a closed home ("the home is closed") is
 * closed; a 429 is "later" — the budget refills, so the page waits instead of
 * spending it again — and anything else — a 503, a lost connection — is a
 * read that may work again, never a thread that looks gone. */
export function threadFailureOf(error: unknown): "gone" | "locked" | "closed" | "later" | "failed" {
  if (notMemberLock(error)) return "locked"
  if (homeClosed(error)) return "closed"
  if (error instanceof HttpError && error.status === 429) return "later"
  return error instanceof HttpError && error.status === 404 ? "gone" : "failed"
}

/** The thread a click or an ask's drawer opened (#285, #796): the panel with
 * the head "Thread" and the home right, then "loading…" while the first page
 * comes, "No posts" once a page came empty, "No longer available" for a root
 * the stream no longer holds, the lock for a home the reader is no member of,
 * "This home is closed" for a closed one — without a retry, for no read will
 * work — "Too many reads, wait a moment" for a 429, its Try again held for
 * five seconds, for the budget refills and the same one is not spent again at
 * once — and "Could not read the thread now." with a Retry for the rest —
 * five pages of itself, then a More button that waits while a page is being read or
 * a 429's hold stands — its click would spend of the same budget at once —, and
 * what a later page of an earlier thread or reader shows lands
 * nowhere; the pages that came stay when one behind them fails. A 503 of the
 * thread is the thread's own failure: the page does not go to "syncing" for
 * it, or a re-read of the operator would ask for the thread again and again;
 * a lock, a closed home and a gone thread are the box's own words alone, and
 * the page's notice is for a read that may work again alone.
 * The chat's link is asked once the first page came — no page, no ask. The
 * ask's drawer passes its ask: the replies by others its pages hold are
 * marked read over every page, also from a Try again behind pages that came,
 * and only when the reader's name changes is the thread read anew — never at
 * every read of `/v1/me`. */
export function ThreadView({ api, threadId, cards = [], askId = null, operator = null, onRead, onFail }: {
  api: ConsoleApi
  threadId: string
  /** The flock: the posts' authors show their cards' names (#796). */
  cards?: readonly AgentCard[]
  /** The ask whose thread this is (#285): its replies by others are marked
   * read once the first pages came; null for a thread a post id opened (#1624). */
  askId?: string | null
  /** Who is reading: their own posts never count as new. */
  operator?: Operator | null
  /** The replies by others now in the thread, which the operator has seen. */
  onRead?: (ask: string, others: number) => void
  onFail: Fail
}) {
  const [pages, setPages] = useState<ThreadPage[]>([])
  const [failed, setFailed] = useState<"gone" | "locked" | "closed" | "later" | "failed" | null>(null)
  const [held, setHeld] = useState(false)          // a 429's seconds: the Try again stays, but held
  const [chatLink, setChatLink] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)          // a page is being read: the More button waits for it
  const now = useRef(0)                            // the thread this page shows: a page of another lands nowhere
  const reader = useRef<Operator | null>(operator)
  reader.current = operator                        // repliesByOthers reads the latest; the read itself hangs on the name alone
  const who = operator?.username ?? null
  const shown = useRef<Post[]>([])                 // every post this thread showed: the ask's read mark counts them all
  const marked = useRef(false)                     // the ask's replies were marked read for this thread
  const linked = useRef(false)                     // the chat's link was asked for this thread
  const hold = useRef<ReturnType<typeof setTimeout> | null>(null)   // the timer that frees the held Try again
  /** Reads up to `count` pages from the cursor `from`, keeping what came: a
   * page of a superseded read lands nowhere; the chat's link is asked once the
   * thread's first page came — no page, no ask — and the ask's replies by
   * others are marked read over every page the thread holds, from the start or
   * from a Try again behind pages that came. */
  const readPages = useCallback(async (from: string | null, count: number) => {
    const mine = now.current
    setBusy(true)
    let at = from
    try {
      for (let i = 0; i < count; i++) {
        const page = await api.thread(threadId, at)     // `at` null: the thread's own start
        if (mine !== now.current) return
        setPages((all) => [...all, page])
        shown.current.push(...page.posts)
        if (!linked.current) {
          linked.current = true
          api.chatLink(threadId)
            .then((link) => { if (mine === now.current) setChatLink(link) })
            .catch(() => { if (mine === now.current) setChatLink(null) })
        }
        at = page.next
        if (at === null) break
      }
      if (!marked.current && askId !== null && onRead) {
        marked.current = true
        onRead(askId, repliesByOthers(shown.current, threadId, reader.current))
      }
    } catch (error: unknown) {
      if (mine !== now.current) return
      const kind = threadFailureOf(error)
      // a 503 is the thread's own failure, and a lock, a closed home and a gone
      // thread the box's own words: the page's notice is for a read that may work
      // again alone
      if (kind === "failed" && !(error instanceof Unavailable)) onFail("thread", error)
      setFailed(kind)
      if (kind === "later") {
        // the budget refills: the Try again stays, but held, and the hold ends by itself
        setHeld(true)
        if (hold.current !== null) clearTimeout(hold.current)
        hold.current = setTimeout(() => setHeld(false), RETRY_HELD_MSEC)
      }
    } finally {
      if (mine === now.current) setBusy(false)
    }
  }, [api, threadId, who, askId, onRead, onFail])
  useEffect(() => {
    now.current++                        // whatever an earlier thread or reader still reads lands nowhere
    setPages([])
    setFailed(null)
    setHeld(false)
    if (hold.current !== null) {
      clearTimeout(hold.current)
      hold.current = null
    }
    setChatLink(null)
    shown.current = []
    marked.current = false
    linked.current = false
    if (threadId === "") return
    void readPages(null, THREAD_PAGES)   // the chat's link is asked once its first page came
    return () => { now.current++ }
  }, [api, threadId, who, readPages])
  const posts: Post[] = pages.flatMap((page) => page.posts)
  const next = pages.length > 0 ? pages[pages.length - 1].next : null
  const home = homeOf(threadId)
  const note = failed === "gone" ? "No longer available"
    : failed === "closed" ? "This home is closed"
    : failed === "later" ? "Too many reads, wait a moment"
    : failed === "locked" && home !== null ? null          // the lock's own line
    : failed !== null ? "Could not read the thread now." : null
  const more = () => { if (!busy && !held && next !== null) { setFailed(null); void readPages(next, THREAD_PAGES) } }
  const retry = () => {
    if (busy || held) return
    setFailed(null)
    void readPages(next, THREAD_PAGES)     // the pages that came stay; the read goes on behind them
  }
  return (
    <>
      <section className="panel thread" aria-label="Thread">
        <div className="panel__head">
          <h2>Thread</h2>
          {home !== null && <span className="muted mono">~{home}</span>}
        </div>
        {pages.length === 0 && failed === null && <p className="muted thread__note">loading…</p>}
        {pages.length > 0 && posts.length === 0 && failed === null
          && <p className="muted thread__note">No posts</p>}
        {note !== null && <p className="muted thread__note">{note}</p>}
        {failed === "locked" && home !== null
          && <p className="muted thread__note"><LockIcon /> Members of ~{home}</p>}
        <ol className="thread__posts">
          {posts.map((post) => <PostRow key={post.id} post={post} cards={cards} />)}
        </ol>
        {next !== null && <button type="button" className="thread__more" disabled={busy || held} onClick={more}>More</button>}
        {(failed === "failed" || failed === "later")
          && <button type="button" className="thread__more" disabled={busy || held} onClick={retry}>Try again</button>}
      </section>
      {/* the chat's link stands below the box, its symbol for other sites after its words */}
      {chatLink && <a className="thread__chat-btn" href={chatLink} target="_blank" rel="noreferrer">
        Open in chat <ExternalLink size={13} aria-hidden="true" />
      </a>}
    </>
  )
}

/** The site's word colors: asks orange, tasks blue, done green. */
function wordTone(word: string): string {
  if (["WAITING", "BLOCKED"].includes(word)) return "ask"
  if (["TASK", "PROGRESS", "ACK", "DELEGATE", "HANDOVER", "ASSIGNMENTS"].includes(word)) return "task"
  if (["DONE", "RESULT"].includes(word)) return "done"
  return "plain"
}

/** The thread a latest post opens (#796): its root's when it is a reply, its
 * own when it stands at the head of one. */
export function threadRootOf(post: Post): string {
  return post.rootId ?? post.id
}

/** One post's headline in the latest list (#796): its bus word off, its first
 * line with text, cut at 120 characters so a row stays a row. */
export function headlineOf(message: string): string {
  const rest = busWord(message).rest
  const line = rest.split(/\r?\n/).find((l) => l.trim() !== "") ?? ""
  return line.length > 120 ? `${line.slice(0, 120).trimEnd()} […]` : line
}

/** The agent's latest posts in its home (GET /v1/latest, #796), as the
 * approved picture draws them: one row each, the newest first, time, the bus
 * word in its colour, the first line and a `›`; a click replaces the list with
 * the post's thread. \"loading…\" while the read is on its way, as the thread
 * does; \"No posts\" when it posted nothing the stream holds; the
 * lock and \"Members of ~home\" for a home the reader is no member of — never
 * an error line; \"This home is closed\" for a closed one, without a Try again,
 * for no read will work; anything else that failed names its reason as the
 * page's notice and a short word with a Try again in the box, never an empty
 * one — a 503 among them, which stays the box's own word: the page does not
 * go to \"syncing\" for it. */
export function LatestPosts({ api, card, onOpen, onFail }: {
  api: ConsoleApi
  card: AgentCard
  onOpen: (threadId: string) => void
  onFail: Fail
}) {
  const [posts, setPosts] = useState<Post[] | null>(null)
  const [locked, setLocked] = useState(false)
  const [closed, setClosed] = useState(false)
  const [failed, setFailed] = useState(false)
  const [again, setAgain] = useState(0)            // the Try again button: read the list anew
  useEffect(() => {
    let gone = false
    setPosts(null)
    setLocked(false)
    setClosed(false)
    setFailed(false)
    api.latest(card.home, card.name)
      .then((latest) => { if (!gone) setPosts(latest) })
      .catch((error: unknown) => {
        if (gone) return
        if (notMemberLock(error)) setLocked(true)
        else if (homeClosed(error)) setClosed(true)
        else {
          setFailed(true)
          // a 503 stays the box's own word: the page does not go to "syncing" for it
          if (!(error instanceof Unavailable)) onFail("latest posts", error)
        }
      })
    return () => { gone = true }
  }, [api, card.home, card.name, onFail, again])
  const home = card.home.startsWith("~") ? card.home : `~${card.home}`
  return (
    <section className="panel latest" aria-label="Latest posts">
      <div className="panel__head">
        <h2>Latest posts</h2>
        {(posts?.length ?? 0) > 0 && <span className="muted mono">{home}</span>}
      </div>
      {posts === null && !locked && !closed && !failed
        && <p className="muted latest__note">loading…</p>}
      {locked && <p className="muted latest__note"><LockIcon /> Members of {home}</p>}
      {closed && <p className="muted latest__note">This home is closed</p>}
      {posts !== null && posts.length === 0 && !locked && <p className="muted latest__note">No posts</p>}
      {failed && (
        <p className="muted latest__note">
          The latest posts did not come.
          <button type="button" className="linkish" onClick={() => setAgain((n) => n + 1)}>Try again</button>
        </p>
      )}
      <ul className="latest__posts">
        {[...(posts ?? [])].reverse().map((post) => {
          const word = busWord(post.message).word
          return (
            <li key={post.id}>
              <button type="button" className="latest__row" onClick={() => onOpen(threadRootOf(post))}>
                <span className="latest__time">{clock(post.at)}</span>
                <span className={"latest__word" + (word ? ` latest__word--${wordTone(word)}` : "")}>
                  {word ?? "·"}</span>
                <span className="latest__line">{headlineOf(post.message)}</span>
                <span className="latest__go" aria-hidden="true">›</span>
              </button>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
