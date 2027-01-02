import { ExternalLink } from "lucide-react"
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import type { AgentCard, ConsoleApi, Operator, Post, ThreadPage } from "../api/types"
import { HttpError, Unavailable, homeClosed, notMemberLock } from "../api/http"
import { clock } from "../clock"
import { authorShown, authorTitle } from "./agents"
import { LockIcon, PersonIcon } from "./icons"
import { Markdown } from "./markdown"
import { homeOf } from "./postRefs"
import { repliesByOthers } from "../reads"
import { RETRY_HELD_MSEC, THREAD_PAGES } from "./threadPosts"

type Fail = (what: string, error: unknown) => void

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

/** The site's word colors: asks orange, tasks blue, done green. */
function wordTone(word: string): string {
  if (["WAITING", "BLOCKED"].includes(word)) return "ask"
  if (["TASK", "PROGRESS", "ACK", "DELEGATE", "HANDOVER", "ASSIGNMENTS"].includes(word)) return "task"
  if (["DONE", "RESULT"].includes(word)) return "done"
  return "plain"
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
          {post.author.startsWith("hu:") && <PersonIcon label="person" />}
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

/** The thread's box between head and posts, one word of a failure (#796): the
 * lock alone names the home in its own line under it, so its note is null. */
function threadNoteOf(failed: "gone" | "locked" | "closed" | "later" | "failed" | "inChat" | null,
                      home: string | null): string | null {
  return failed === "inChat" ? "In the chat"
    : failed === "gone" ? "No longer available"
    : failed === "closed" ? "This home is closed"
    : failed === "later" ? "Too many reads, wait a moment"
    : failed === "locked" && home !== null ? null          // the lock's own line
    : failed !== null ? "Could not read the thread now." : null
}

/** The thread's reading, moved out of the view (#796): its state and its
 * reads. The pages that came, the failure's kind, the 429's hold, the chat's
 * link and the More and Try again buttons' reads. */
function useThreadRead(api: ConsoleApi, threadId: string, askId: string | null,
                       operator: Operator | null, onRead: ((ask: string, others: number) => void) | undefined,
                       onFail: Fail) {
  const [pages, setPages] = useState<ThreadPage[]>([])
  const [failed, setFailed] = useState<"gone" | "locked" | "closed" | "later" | "failed" | "inChat" | null>(null)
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
    if (homeOf(threadId) === null) {     // a Mattermost id: the thread lives in the chat alone
      setFailed("inChat")                // no read, no chat link asked — none is to have
      return
    }
    void readPages(null, THREAD_PAGES)   // the chat's link is asked once its first page came
    return () => { now.current++ }
  }, [api, threadId, who, readPages])
  const next = pages.length > 0 ? pages[pages.length - 1].next : null
  const more = () => { if (!busy && !held && next !== null) { setFailed(null); void readPages(next, THREAD_PAGES) } }
  const retry = () => {
    if (busy || held) return
    setFailed(null)
    void readPages(next, THREAD_PAGES)     // the pages that came stay; the read goes on behind them
  }
  return { pages, failed, held, busy, chatLink, next, more, retry }
}

/** The thread's box between head and posts: the words of its state, one kind at a
 * time — "loading…" while the first page comes, "No posts" once a page came
 * empty, the failure's note, and the lock's own line, which names the home under
 * it (#796). */
function threadNotes(pages: ThreadPage[], posts: Post[],
                     failed: "gone" | "locked" | "closed" | "later" | "failed" | "inChat" | null,
                     home: string | null, note: string | null) {
  return (
    <>
      {pages.length === 0 && failed === null && <p className="muted thread__note">loading…</p>}
      {pages.length > 0 && posts.length === 0 && failed === null
        && <p className="muted thread__note">No posts</p>}
      {note !== null && <p className="muted thread__note">{note}</p>}
      {failed === "locked" && home !== null
        && <p className="muted thread__note"><LockIcon /> Members of ~{home}</p>}
    </>
  )
}

/** The thread a click or an ask's drawer opened (#285, #796): the panel with
 * the head "Thread" and the home right, then "loading…" while the first page
 * comes, "No posts" once a page came empty, "No longer available" for a root
 * the stream no longer holds, the lock for a home the reader is no member of,
 * "In the chat" for a Mattermost id — an ask whose thread lives in the chat
 * alone needs no read, and no link is to have — "This home is closed" for a
 * closed one — without a retry, for no read will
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
export function ThreadView({ api, threadId, cards = [], askId = null, operator = null, onRead, onFail, chatLine }: {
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
  /** A line in place of the chat's link below the box, given that link or null while none is known. */
  chatLine?: (link: string | null) => ReactNode
}) {
  const { pages, failed, held, busy, chatLink, next, more, retry } =
    useThreadRead(api, threadId, askId, operator, onRead, onFail)
  const posts: Post[] = pages.flatMap((page) => page.posts)
  const home = homeOf(threadId)
  const note = threadNoteOf(failed, home)
  return (
    <>
      <section className="panel thread" aria-label="Thread">
        <div className="panel__head">
          <h2>Thread</h2>
          {home !== null && <span className="muted mono">~{home}</span>}
        </div>
        {threadNotes(pages, posts, failed, home, note)}
        <ol className="thread__posts">
          {posts.map((post) => <PostRow key={post.id} post={post} cards={cards} />)}
        </ol>
        {next !== null && <button type="button" className="thread__more" disabled={busy || held} onClick={more}>More</button>}
        {(failed === "failed" || failed === "later")
          && <button type="button" className="thread__more" disabled={busy || held} onClick={retry}>Try again</button>}
      </section>
      {/* the chat's link stands below the box, its symbol for other sites after its words */}
      {chatLine ? chatLine(chatLink) : chatLink && <a className="thread__chat-btn" href={chatLink} target="_blank" rel="noreferrer">
        Open in chat <ExternalLink size={13} aria-hidden="true" />
      </a>}
    </>
  )
}

/** The latest list's reading, moved out of the panel (#796): the posts, the
 * lock and the closed home, and a failed read's Try again, which reads the
 * list anew. A 429 holds the Try again five seconds (RETRY_HELD), as the
 * thread's: the same budget is not spent again at once. */
function useLatestPosts(api: ConsoleApi, card: AgentCard, onFail: Fail) {
  const [posts, setPosts] = useState<Post[] | null>(null)
  const [beginning, setBeginning] = useState(true)   // the read's window: nothing older exists
  const [locked, setLocked] = useState(false)
  const [closed, setClosed] = useState(false)
  const [failed, setFailed] = useState(false)
  const [later, setLater] = useState(false)     // a 429's note: the budget refills
  const [held, setHeld] = useState(false)       // the Try again stays, but held
  const [again, setAgain] = useState(0)          // the Try again button: read the list anew
  const hold = useRef<ReturnType<typeof setTimeout> | null>(null)   // the timer that frees the held Try again
  useEffect(() => {
    let gone = false
    setPosts(null)
    setBeginning(true)
    setLocked(false)
    setClosed(false)
    setFailed(false)
    setLater(false)
    setHeld(false)
    if (hold.current !== null) {
      clearTimeout(hold.current)
      hold.current = null
    }
    api.latest(card.home, card.name)
      .then((latest) => { if (!gone) { setPosts(latest.posts); setBeginning(latest.beginning) } })
      .catch((error: unknown) => {
        if (gone) return
        if (notMemberLock(error)) setLocked(true)
        else if (homeClosed(error)) setClosed(true)
        else if (error instanceof HttpError && error.status === 429) {
          // the budget refills: as the thread's, the note says "wait" and the Try
          // again stays, but held, and the hold ends by itself
          setLater(true)
          setHeld(true)
          if (hold.current !== null) clearTimeout(hold.current)
          hold.current = setTimeout(() => setHeld(false), RETRY_HELD_MSEC)
        }
        else {
          setFailed(true)
          // a 503 stays the box's own word: the page does not go to "syncing" for it
          if (!(error instanceof Unavailable)) onFail("latest posts", error)
        }
      })
    return () => { gone = true }
  }, [api, card.home, card.name, onFail, again])
  const retry = () => setAgain((n) => n + 1)
  return { posts, beginning, locked, closed, failed, later, held, retry }
}

/** The latest list's words between head and rows, one kind at a time: "loading…"
 * while the read is on its way, the lock and the closed home, "No posts", the
 * short list's word when the read's window did not begin at the stream's first
 * message and older posts may be missing (#796 review), the failed read's word
 * with its Try again, and a 429's "wait" with its held one (#796). */
function latestNotes(posts: Post[] | null, beginning: boolean, locked: boolean, closed: boolean,
                     failed: boolean, later: boolean, held: boolean, home: string, retry: () => void) {
  return (
    <>
      {posts === null && !locked && !closed && !failed && !later
        && <p className="muted latest__note">loading…</p>}
      {locked && <p className="muted latest__note"><LockIcon /> Members of {home}</p>}
      {closed && <p className="muted latest__note">This home is closed</p>}
      {latestListNotes(posts, beginning, locked, closed, failed, later)}
      {latestRetryNotes(failed, later, held, retry)}
    </>
  )
}

/** What the list itself says about the posts the read brought (#796): nothing
 * at all when the beginning says no post was cut away, and a word under a
 * short list, so the reader knows older posts were simply not read. */
function latestListNotes(posts: Post[] | null, beginning: boolean, locked: boolean,
                         closed: boolean, failed: boolean, later: boolean) {
  return (
    <>
      {posts !== null && posts.length === 0 && !locked && beginning && <p className="muted latest__note">No posts</p>}
      {posts !== null && posts.length < 10 && !beginning && !locked && !closed && !failed && !later
        && <p className="muted latest__note">Fewer than ten: older posts were not read.</p>}
    </>
  )
}

/** The two failures that keep their Try again in the box (#796): a read that
 * failed outright, and one the read budget refused — its Try again waits out
 * the five seconds the budget takes to refill. */
function latestRetryNotes(failed: boolean, later: boolean, held: boolean, retry: () => void) {
  return (
    <>
      {failed && (
        <p className="muted latest__note">
          The latest posts did not come.
          <button type="button" className="linkish" onClick={retry}>Try again</button>
        </p>
      )}
      {later && (
        <p className="muted latest__note">
          Too many reads, wait a moment.
          <button type="button" className="linkish" disabled={held} onClick={retry}>Try again</button>
        </p>
      )}
    </>
  )
}

/** The agent's latest posts in its home (GET /v1/latest, #796), as the
 * approved picture draws them: one row each, the newest first, time, the bus
 * word in its colour, the first line and a `›`; a click replaces the list with
 * the post's thread. \"loading…\" while the read is on its way, as the thread
 * does; \"No posts\" when it posted nothing the stream holds; the
 * lock and \"Members of ~home\" for a home the reader is no member of — never
 * an error line; \"This home is closed\" for a closed one, without a Try again,
 * for no read will work; a 429 says \"Too many reads, wait a moment\" and holds
 * its Try again five seconds, for the budget refills; anything else that failed
 * names its reason as the
 * page's notice and a short word with a Try again in the box, never an empty
 * one — a 503 among them, which stays the box's own word: the page does not
 * go to \"syncing\" for it. */
export function LatestPosts({ api, card, onOpen, onFail }: {
  api: ConsoleApi
  card: AgentCard
  onOpen: (threadId: string) => void
  onFail: Fail
}) {
  const { posts, beginning, locked, closed, failed, later, held, retry } = useLatestPosts(api, card, onFail)
  const home = card.home.startsWith("~") ? card.home : `~${card.home}`
  return (
    <section className="panel latest" aria-label="Latest posts">
      <div className="panel__head">
        <h2>Latest posts</h2>
        {(posts?.length ?? 0) > 0 && <span className="muted mono">{home}</span>}
      </div>
      {latestNotes(posts, beginning, locked, closed, failed, later, held, home, retry)}
      <ul className="latest__posts">
        {[...(posts ?? [])].reverse().map((post) => {
          const word = busWord(post.message).word
          return (
            <li key={post.id}>
              <button type="button" className="latest__row" onClick={() => onOpen(threadRootOf(post))}>
                <span className="latest__time">{clock(post.at)}</span>
                <span className={"latest__word" + (word ? ` latest__word--${wordTone(word)}` : "")}>
                  {word ?? "·"}
                </span>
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
