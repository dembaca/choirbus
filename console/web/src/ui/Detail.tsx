import { X } from "lucide-react"
import { Fragment, useEffect, useMemo, useState, type ReactNode } from "react"
import type { AgentCard, AgentStatsRow, Ask, ConsoleApi, Post, PostInfo, ThreadPage } from "../api/types"
import { NATS_POST_ID } from "../api/types"
import { clock, since } from "../clock"
import {
  NO_LAST_POST, STATS_ROWS_NOTE, agentName, askerName, equivalentsFact, harnessAndModel, type Fact, isOpen,
  missingNumbers, rowTokensToday, stateClass, stateText, tokenCount,
} from "./agents"
import { AgentLabel, Context, NameSub, SharedMark, nameTitle } from "./AgentList"
import { AskLink } from "./AskLink"
import { CrownIcon, LockIcon } from "./icons"
import { Led } from "./Led"
import { PostCount, agentPosts } from "./PostCount"
import type { Light } from "../live"
import { running } from "./gaps"
import { Markdown, MarkdownInline } from "./markdown"
import "./Detail.css"

type Fail = (what: string, error: unknown) => void

/** How long the agent's bus has run: from the start its presence states (`since`, #367);
 * n/a when an older MCP server states none, never a made-up time. */
const busAge = (at: number | null): string => (at === null ? "n/a" : since(at))

/** The bus-start time as the detail's facts show it: the bus's start (#367), n/a when not stated. */
const helloFact = (at: number | null): string => (at === null ? "n/a" : `${clock(at)} · ${busAge(at)} ago`)

/** The drawer's threads: the ask's when no card is open, the HELLO thread and the agent's
 * open asks' threads. */
function Threads({ api, card, ask, itsAsks, onFail }: {
  api: ConsoleApi
  card: AgentCard | null
  ask: Ask | null
  itsAsks: Ask[]
  onFail: Fail
}) {
  return (
    <>
      {!card && ask && (
        <Thread key={ask.threadId} title="Ask thread" api={api} onFail={onFail} threadId={ask.threadId} />
      )}
      {card?.helloPostId && (
        <Thread key={card.helloPostId} title="HELLO thread" api={api}
          onFail={onFail} threadId={card.helloPostId} />
      )}
      {itsAsks.map((a) => (
        <Thread key={a.id} title={`Ask thread · ${a.need}`} api={api}
          onFail={onFail} threadId={a.threadId} />
      ))}
    </>
  )
}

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
export function Detail({ api, card, ask, asks, stats = null, light, onClose, onFail, onShowAsk, threads = true }: {
  api: ConsoleApi
  card: AgentCard | null
  ask: Ask | null
  asks: Ask[]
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
  /** false: no threads here (a member's own view, ADR-035: GET /v1/threads is the operators'). */
  threads?: boolean
}) {
  // #199: the agent's name; its id on the bus in the title and the facts
  const named = card ? agentName(card) : ask ? askerName(ask, []) : null
  const title = named?.text ?? ""
  const itsAsks = unansweredOf(card, asks)
  // #796: the thread a latest post or an ask's named post opened
  const [openedThread, setOpenedThread] = useState<string | null>(null)
  // its other open asks, beside the one opened; tinted when one is yours
  const others = itsAsks.filter((a) => isOpen(a) && a.id !== ask?.id)
  const othersForYou = others.some((a) => a.forMe === true)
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

          {card && <LatestPosts api={api} card={card} onOpen={setOpenedThread} onFail={onFail} />}
          {openedThread && <Thread key={openedThread} title="Thread" api={api}
            onFail={onFail} threadId={openedThread} />}
          {threads && <Threads api={api} card={card} ask={ask} itsAsks={itsAsks} onFail={onFail} />}
        </div>

        <aside className="detail__side">
          {ask && <AskBlock api={api} ask={ask} by={card && card.name === ask.by ? agentName(card) : askerName(ask, [])}
            onShow={onShowAsk} onOpenThread={setOpenedThread} />}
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

/** The full card, as the detail alone shows it (ADR-015 point 6). */
function Facts({ card }: { card: AgentCard }) {
  const facts: Array<[string, ReactNode, boolean?]> = [
    ["Id on the bus", card.name, true],
    ["Home", card.home, true],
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

/** The pieces of an ask's need: text between the post ids it names, and
 * those ids themselves, in order (#796); every id becomes a link to its
 * thread, wherever in the need it stands. */
export type NeedPart = { text: string } | { id: string }

export function needParts(need: string): NeedPart[] {
  // the id pattern without its ^ and $ anchors: an id may stand anywhere in the need
  const ids = new RegExp(NATS_POST_ID.source.slice(1, -1), "g")
  const parts: NeedPart[] = []
  let last = 0
  let m: RegExpExecArray | null
  while ((m = ids.exec(need)) !== null) {
    if (m.index > last) parts.push({ text: need.slice(last, m.index) })
    parts.push({ id: m[0] })
    last = m.index + m[0].length
  }
  if (last < need.length) parts.push({ text: need.slice(last) })
  return parts
}

/** One ask on the page: its title, kind, who asked whom. Read-only: it is
 * answered on the Asks page, where its link leads (#669), or in its thread in
 * the chat. The post ids the need names link to their threads (#796): the
 * author and time the server names of them, the bare id until then, a lock
 * when the reader may not read the post. */
function AskBlock({ api, ask, by, onShow, onOpenThread }: {
  api: ConsoleApi
  ask: Ask
  by: { text: string; shared: boolean; id: string }
  onShow?: (ask: Pick<Ask, "id" | "by">) => void
  onOpenThread: (threadId: string) => void
}) {
  const expired = ask.end === "expired"
  const parts = useMemo(() => needParts(ask.need), [ask.need])
  const ids = parts.flatMap((part) => ("id" in part ? [part.id] : []))
  const [infos, setInfos] = useState<Record<string, PostInfo | "locked">>({})
  useEffect(() => {
    if (ids.length === 0) return
    let gone = false
    setInfos({})
    api.postInfos(ids)
      .then((found) => {
        if (gone) return
        setInfos(Object.fromEntries(ids.map((id) => [id, found.find((info) => info.id === id) ?? "locked" as const])))
      })
      .catch(() => { if (!gone) setInfos(Object.fromEntries(ids.map((id) => [id, "locked" as const]))) })
    return () => { gone = true }
  }, [api, ask.need])
  const idPart = (id: string): ReactNode => {
    const info = infos[id]
    if (info === undefined) return (
      <button type="button" className="detail__id-link mono" onClick={() => onOpenThread(id)}>{id}</button>
    )
    if (info === "locked") return (
      <button type="button" className="detail__id-link mono" title="You may not read this post"
        onClick={() => onOpenThread(id)}>
        <LockIcon /> {id}
      </button>
    )
    return (
      <button type="button" className="detail__id-link" title={id} onClick={() => onOpenThread(id)}>
        {info.author} · {clock(info.at)}
      </button>
    )
  }
  return (
    <section className="detail__ask" aria-label="The ask">
      <h2 className="section-title detail__ask-title">
        {expired ? "Expired ask" : ask.forMe && !ask.sent ? "Waiting on you" : "Open ask"}
      </h2>
      <strong className="detail__ask-need">
        {parts.map((part, i) =>
          "id" in part
            ? <Fragment key={i}>{idPart(part.id)}</Fragment>
            : <MarkdownInline key={i} text={part.text} />)}
      </strong>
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
 * (markdown.tsx, the asks' renderer), parsed once per message. A cut post's marker
 * stands after the Markdown, so outside a code block or table the cut left open. */
export function PostRow({ post }: { post: Post }) {
  const { word, body } = useMemo(() => {
    const { word, rest } = busWord(post.message)
    return { word, body: <Markdown text={rest} className="thread__message" /> }
  }, [post.message])
  return (
    <li className="thread__post">
      <span className="thread__time">{clock(post.at)}</span>
      <span className={"thread__word" + (word ? ` thread__word--${wordTone(word)}` : "")}>{word ?? ""}</span>
      <div className="thread__text">
        <span className="thread__author mono">{post.author}</span>
        {body}
        {post.truncated && <span className="thread__cut">truncated</span>}
      </div>
    </li>
  )
}

/** A thread as the bus has it (GET /v1/threads/<id>): the page the server
 * sends, then any page its cursor names — the whole thread at last. */
function Thread({ title, api, onFail, threadId }: {
  title: string
  api: ConsoleApi
  onFail: Fail
  threadId: string
}) {
  const [pages, setPages] = useState<ThreadPage[]>([])
  const [chatLink, setChatLink] = useState<string | null>(null)
  useEffect(() => {
    // Another thread than the one shown resets what was read: opening a
    // second agent must not pile the first's posts under it.
    setPages([])
    setChatLink(null)
    let gone = false
    const load = async (cursor: string | null) => {
      try {
        const page = await api.thread(threadId, cursor)
        if (gone) return
        setPages((all) => [...all, page])
        if (page.next) await load(page.next)
      } catch (error: unknown) {
        if (!gone) onFail("thread", error)
      }
    }
    void load(null)
    // The chat's link to the thread (#796): a permalink when the bridge holds
    // one, none without — the thread stays here either way.
    api.chatLink(threadId)
      .then((link) => { if (!gone) setChatLink(link) })
      .catch(() => { if (!gone) setChatLink(null) })
    return () => { gone = true }
  }, [api, onFail, threadId])
  const posts: Post[] = pages.flatMap((page) => page.posts)
  if (posts.length === 0) return null
  return (
    <section className="panel thread" aria-label={title}>
      <div className="panel__head">
        <h2>{title}</h2>
        {chatLink && <a className="thread__chat" href={chatLink} target="_blank" rel="noreferrer">Open in chat</a>}
        <span className="muted">{posts.length} posts</span>
      </div>
      <ol className="thread__posts">
        {posts.map((post) => <PostRow key={post.id} post={post} />)}
      </ol>
    </section>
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

/** The agent's latest posts in its home (GET /v1/latest, #796): one row each,
 * a click opens the post's thread; none until the server named them, nothing
 * at all when it posted nothing the stream holds. */
function LatestPosts({ api, card, onOpen, onFail }: {
  api: ConsoleApi
  card: AgentCard
  onOpen: (threadId: string) => void
  onFail: Fail
}) {
  const [posts, setPosts] = useState<Post[] | null>(null)
  useEffect(() => {
    let gone = false
    api.latest(card.home, card.name)
      .then((latest) => { if (!gone) setPosts(latest) })
      .catch((error: unknown) => { if (!gone) onFail("latest posts", error) })
    return () => { gone = true }
  }, [api, card.home, card.name, onFail])
  if (posts === null || posts.length === 0) return null
  return (
    <section className="panel latest" aria-label="Latest posts">
      <div className="panel__head"><h2>Latest posts</h2><span className="muted">{posts.length}</span></div>
      <ul className="latest__posts">
        {posts.map((post) => (
          <li key={post.id}>
            <button type="button" className="latest__row" onClick={() => onOpen(threadRootOf(post))}>
              <span className="latest__time">{clock(post.at)}</span>
              <span className="latest__word">{busWord(post.message).word ?? "·"}</span>
              <span className="latest__line">{headlineOf(post.message)}</span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  )
}
