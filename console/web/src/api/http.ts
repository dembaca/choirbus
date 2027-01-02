// The real console server behind the same ConsoleApi as the mock. The
// server does the Keycloak authorization-code flow with PKCE; the browser
// holds a same-origin HttpOnly session cookie, which fetch (same-origin)
// and EventSource carry with every call. `VITE_CB_CONSOLE_API` names the
// server; without it the app runs the mock (see main.tsx).
//
// --- The wire contract, in one place -------------------------------------
// The console server (#94) sends the app's own camelCase shapes for the
// fleet (its events and the cards in them), the thread pages (`posts`
// with `rootId`, `at`, …, and `next`, a cursor) and the groups and report
// documents — so those pass through unchanged, and the TypeScript types
// `are` the contract. The ask rows and `/v1/me` use the ADR-015 spellings
// (`for_me`, `may_answer`, `display_name`, `username`), mapped here so no
// cast goes unchecked. A 401 anywhere means the session is gone: the app
// goes to the server's `/login` route (the mock never 401s), once per page
// load, and no further request leaves (RT-6.43 step 1, #526).
import type {
  AgentCard, AgentStatsRow, Ask, ConsoleApi, ForeignInfo, PermissionPrompt, PromptAnswer, PromptSent, TheftNotice, ConnState, FleetEvent, GoalBy, GoalsAnswer, GraphData, GroupBy,
  GroupsAnswer, HomeAct, ServicesAnswer, RoleWish, TrustOwn, TrustRetry, TrustSend, HomesAnswer, JoinInfo, JoinPending, MyAgents, NoticeSeen, NoticesSeenAll, Post, LatestAnswer, PostIdsAnswer, PostInfo, RangeKey, Report, Scope, ThreadPage,
  AnswerChoice, AnswerSent, KeysView, Operator, PromptsAnswer,
} from "./types"
import { PROMPT_OUTCOMES, READINGS, AnswerRefused, KeysRefused, TrustRefused } from "./types"

/** The wire contract: snake_case where the ADR spells it that way. Only
 * the fields the app maps itself are declared; everything else passes
 * through with the shape the app types already expect (`asked human` is
 * `human`, the ADR's columns are ADR-015's own words). */
export interface WireAsk {
  id: string
  by: string
  display_name: string
  /** The asking agent's readable name (#522): "" for none, absent from an older server. */
  alias?: string
  home: string
  /** The asking agent's repository and attested owner (#800); null for none, absent from a
   * server before 0.117.0. */
  repo?: string | null
  owner?: string | null
  kind: "approval" | "question"
  human: string | null
  need: string
  at: number
  end: "open" | "answered" | "expired"
  for_me: boolean | null
  may_answer: boolean | null
  agent_gone: boolean
  thread_id: string
  /** #1265: the emoji (shortcode, "" for a reply) and the time in ms of an unsigned answer. */
  unsigned_reaction?: { emoji: string; at: number }
  /** #1881: the rule that refused this person's signed answer and when (Unix seconds); both go
   * together, only where the note names the ask and this reader may answer it. */
  refused?: string
  refused_at?: number
  /** #1547: the choice this login sent to an ended agent's ask; absent for none. */
  sent?: string
  /** Only for the asked human and those the asking agent trusts; absent for
   * everyone else (and from a server before the card). */
  card?: WireAskCard
  /** The server's ask about a foreign request (ADR-045): only for the asked agent's owner. */
  foreign?: ForeignInfo
}

/** The ask's card as `/v1/asks` hands it: "" for a part the ask has none of. */
export interface WireAskCard {
  context: string
  recommendation: string
  where: string
  decision: string
  answers: string[]
  chosen: string | null
  /** The SHA-256 of the ask's card (docs/protocol.md), which an answer from the console
   * carries; absent from a server before console answers (RT-6.43 step 14). */
  sha256?: string
  /** The record does not carry the ask's whole wording: answer it in the chat. */
  cut?: boolean
  /** The card holds the ask's whole wording, read from its full card (#667 part 2): the
   * texts are the whole ones and `sha256` is the v2 hash; a cut ask is answerable then. */
  full?: boolean
  /** The console may answer it: an ask over NATS, whole, open, of a reachable agent whose
   * release reads console answers. A hint; the server checks again. */
  console_answer?: boolean
  console_remark?: boolean
  /** Asked outside the asking agent's attested home (the lobby, a guest channel): no console
   * answer reaches it there, so it is answered in the chat. Absent otherwise. */
  outside_home?: boolean
  /** The ask's class is not known yet: its full card is not read (#1767). Absent otherwise. */
  class_pending?: boolean
  /** A classed ask (card v3, RT-6.56 step 1): its typed action and the asking agent's NATS name. */
  class?: "approach" | "effect" | "host"
  action?: string
  object?: string
  scope?: string
  agent?: string
}

/** `GET /v1/me`: the operator in the ADR's spelling, and the console's
 * build (#182) — absent from an older server. */
export interface WireMe {
  username: string
  display_name: string
  groups: string[]
  build?: { version: string | null; revision: string | null }
  /** Seconds this login may still answer an ask (RT-6.43 step 14); absent from an older server. */
  login_fresh_sec?: number
  /** The path of a fresh login; absent from an older server. */
  fresh_login?: string
  anchor?: string
  /** In the operators group; absent from an older server (then true). */
  operator?: boolean
  /** A member who is no operator, reading her own sphere (ADR-035); absent from an older server. */
  member_view?: boolean
  member_answers?: string
  homes?: boolean
  join?: JoinInfo | null
}

/** What `/v1/me` says of a member's view (ADR-035, #1341), each field only as a value this page
 * knows. */
function memberFields(me: { member_view?: boolean; member_answers?: string }): Partial<Operator> {
  const answers = me.member_answers
  return {
    ...(me.member_view === true ? { memberView: true } : {}),
    ...(answers === "yes" || answers === "none" ? { memberAnswers: answers } : {}),
  }
}

interface WireThread {
  posts: Post[]
  /** The next page's cursor; null or absent on the last page. */
  next?: string | null
}

const textOrNull = (v: unknown): string | null => (typeof v === "string" ? v : null)
const wordOf = <T extends string>(v: unknown, words: readonly T[]): T | null => words.find((w) => w === v) ?? null

/** A row of `/v1/prompts`. A key that is missing or has another type is null, and only a literal
 * `true` is answerable: in doubt the terminal. */
export function promptOf(row: Partial<PermissionPrompt>): PermissionPrompt {
  return {
    ...(row as PermissionPrompt),
    tool: textOrNull(row.tool), allow: wordOf(row.allow, ["plain", "signed", "terminal"] as const),
    salt: textOrNull(row.salt), call: textOrNull(row.call), description: textOrNull(row.description),
    answerable: row.answerable === true, doubt: row.doubt === true, last: wordOf(row.last, ["refused"] as const),
    outcome: wordOf(row.outcome, PROMPT_OUTCOMES),
  }
}

/** The body of `/v1/prompts/answer`: exactly the route's keys. An allow without a proof is never
 * built, at any level of signed approvals. */
export function promptBody(a: PromptAnswer): Record<string, string> {
  const head = { agent: a.agent, request: a.request, behavior: a.behavior }
  if (a.behavior === "deny") return { ...head, prompt_ref: a.promptRef }
  if (typeof a.proof !== "string" || a.proof === "") throw new Error("an allow needs a signature; nothing was sent")
  return { ...head, proof: a.proof }
}

function promptSentOf(status: number, got: { state?: unknown; outcome?: unknown }): PromptSent {
  if (status !== 200) return { state: "sent" }
  if (got.state === "confirmed") return { state: "confirmed", outcome: wordOf(got.outcome, PROMPT_OUTCOMES) }
  return got.state === "refused" ? { state: "refused" } : { state: "sent" }
}

/** A 503: the console is not ready yet — after a restart its readiness
 * probe (`/healthz`) answers 503 until the fleet's replay is read, and the
 * proxy in front answers 503 for it meanwhile. The app shows "syncing…"
 * for it, not an error, and tries again. */
export class Unavailable extends Error {
  constructor(path: string) {
    super(`${path}: 503, the console is syncing`)
    this.name = "Unavailable"
  }
}

/** Where the page stands after a 401 (RT-6.43 step 1, #526): `"in"` until
 * one; `"redirecting"` once it went to the server's `/login`; `"waiting"` in a
 * tab nobody looks at, which starts the login only when it is shown again or
 * the person clicks "sign in again" — an idle tab's poll walking to Keycloak
 * is what let a login's state expire before anyone typed a password. */
export type SignedOut = "in" | "waiting" | "redirecting"

let signedOut: SignedOut = "in"
const watchers = new Set<() => void>()

/** The page's sign-in state, for the App's notice (useSyncExternalStore). */
export function signedOutState(): SignedOut { return signedOut }

export function watchSignedOut(onChange: () => void): () => void {
  watchers.add(onChange)
  return () => { watchers.delete(onChange) }
}

function setSignedOut(next: SignedOut): void {
  signedOut = next
  for (const onChange of watchers) onChange()
}

/** The session is gone: every call of this page load after it fails at once,
 * without a request, so the polls stop and the console's 16 logins a minute
 * (RISK-24) are not spent by one tab. */
export class SignedOutError extends Error {
  constructor() {
    super("operator login required")
    this.name = "SignedOutError"
  }
}

// A page the browser restores from its back/forward cache (the person came
// back from Keycloak with "Back") is a page shown anew: it may go to the login
// once more, else it would wait for a redirect that left with the old showing.
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("pageshow", (event: PageTransitionEvent) => {
    if (event.persisted && signedOut === "redirecting") setSignedOut("in")
  })
}

/** A login path that returns to this page and its ask afterwards (#793): `back` is the web app's
 * address, "/" and its query; the server keeps it with the login's state, checks it again and
 * never takes one from the callback. Without a place to return to, the plain path. */
export function loginHref(base = "/login"): string {
  if (typeof window === "undefined") return base
  const { pathname, search } = window.location ?? {}
  if (pathname !== "/" || !search) return base
  return `${base}${base.includes("?") ? "&" : "?"}back=${encodeURIComponent(pathname + search)}`
}

/** Go to the server's `/login`, at most once per page load, to return here afterwards. */
export function startLogin(): void {
  if (signedOut === "redirecting" || typeof window === "undefined") return
  setSignedOut("redirecting")
  window.location.assign(loginHref())
}

/** A 401: in a visible tab the login starts at once; in a hidden one it
 * waits until the tab is shown (or the person clicks). */
function sessionGone(): SignedOutError {
  if (signedOut !== "in") return new SignedOutError()
  if (typeof document !== "undefined" && document.visibilityState !== "visible") {
    setSignedOut("waiting")
    const onShown = () => {
      if (document.visibilityState !== "visible") return
      document.removeEventListener("visibilitychange", onShown)
      startLogin()
    }
    document.addEventListener("visibilitychange", onShown)
  } else {
    startLogin()
  }
  return new SignedOutError()
}

const call = async (url: string, init: RequestInit): Promise<Response> => {
  if (signedOut !== "in") throw new SignedOutError()
  const res = await fetch(url, init)
  if (res.status === 401) throw sessionGone()
  return res
}

/** The wait a 429 names (#1883): `Retry-After` in whole seconds, 1 to 5 digits, and only on a 429 — the same
 * guard the console server puts on the login service's header. 0: no wait named, no retry. */
const namedWait = (res: Response): number => {
  if (res.status !== 429) return 0
  const header = res.headers.get("Retry-After") ?? ""
  return /^[0-9]{1,5}$/.test(header) ? Number(header) : 0
}

/** One call, sent once more after the wait a 429 named (#1883): only for a wait of at most 5 s, else the first
 *  answer stands; the second answer stands, a refusal included — never a loop, and no error surfaces meanwhile.
 *  A read takes a random part of up to about 2 s on top, so refused reads do not all come back together; an act
 *  goes without that part. */
const again = async (send: () => Promise<Response>, why: "read" | "act"): Promise<Response> => {
  const first = await send()
  const wait = namedWait(first)
  if (wait === 0 || wait > 5) return first
  const ms = wait * 1000 + (why === "read" ? Math.floor(Math.random() * 2000) : 0)
  await new Promise((done) => setTimeout(done, ms))
  return await send()
}

/** A refused call, with its HTTP status (#796): the page can tell the member
 * lock (403, "you are not a member of this home") from a halted home's 403 and
 * a gone thread's 404. The message is the server's own `{"error": "..."}` text
 * when it names one, else the status line. */
export class HttpError extends Error {
  constructor(readonly status: number, message: string) {
    super(message)
    this.name = "HttpError"
  }
}

const json = async <T>(base: string, path: string): Promise<T> => {
  const res = await call(`${base}${path}`, { credentials: "same-origin" })
  if (res.status === 503) throw new Unavailable(path)
  if (!res.ok) throw new HttpError(res.status, await errorText(res, path))
  return await res.json() as Promise<T>
}

/** Whether a refused read is the member lock (#796): the login service's 403
 * "you are not a member of this home". Its other 403 is a halted home, which
 * is no lock but a refusal the page reports. */
export function notMemberLock(error: unknown): boolean {
  return error instanceof HttpError && error.status === 403
    && error.message.includes("not a member of this home")
}

/** Whether a refused read is a closed home (#796 review): the login service's
 * 403 "the home is closed", a halted or retired home. No read will work until
 * the home is opened, so the page offers no "Try again" for it. */
export function homeClosed(error: unknown): boolean {
  return error instanceof HttpError && error.status === 403
    && error.message.includes("the home is closed")
}

/** Wire → app: the ask rows and pages keep the shapes the server sends;
 * the marked fields get their app names here, so no cast goes unchecked. */
/** What a row names only sometimes: the unsigned answer a pinned host dropped (#1265), the foreign block
 * (ADR-045) and the refusal of a signed answer (#1881). */
function sometimesOf(row: WireAsk): Pick<Ask, "unsignedReaction" | "foreign" | "refused" | "refusedAt"> {
  return {
    ...(row.unsigned_reaction === undefined ? {} : { unsignedReaction: row.unsigned_reaction }),
    ...(row.foreign === undefined ? {} : { foreign: row.foreign }),
    ...(row.refused === undefined ? {} : { refused: row.refused }),
    ...(row.refused_at === undefined ? {} : { refusedAt: row.refused_at }),
  }
}

/** What a card says of the ask's class: the typed action of a classed ask, or that it is not known yet (#1767). */
function classOf(card: NonNullable<WireAsk["card"]>): Pick<Ask, "typed" | "classPending"> {
  if (card.class_pending === true) return { classPending: true }
  return card.class === undefined ? {} : { typed: {
    class: card.class, action: card.action ?? "", object: card.object ?? "",
    scope: card.scope ?? "", agent: card.agent ?? "" } }
}

/** What the card says the console can do here: answer, write a text, or neither for another home. */
function writableOf(card: NonNullable<WireAsk["card"]>): Partial<Ask> {
  return {
    ...(card.console_answer === undefined ? {} : { consoleAnswer: card.console_answer }),
    ...(card.console_remark === true ? { consoleRemark: true } : {}),
    ...(card.outside_home === true ? { outsideHome: true } : {}),
  }
}

const CHOICES: readonly string[] = ["go", "no", "A", "B", "C", "D"]

/** The answer this login sent to an ended agent's ask (#1547), only a choice the protocol knows. */
function sentOf(row: WireAsk): Pick<Ask, "sent"> {
  return typeof row.sent === "string" && CHOICES.includes(row.sent) ? { sent: row.sent as AnswerChoice } : {}
}

function askOf(row: WireAsk): Ask {
  return {
    id: row.id,
    by: row.by,
    displayName: row.display_name,
    alias: row.alias ?? "",
    home: row.home,
    repo: row.repo ?? null,
    owner: row.owner ?? null,
    kind: row.kind,
    human: row.human,
    need: row.need,
    at: row.at,
    end: row.end,
    forMe: row.for_me,
    mayAnswer: row.may_answer,
    agentGone: row.agent_gone,
    threadId: row.thread_id,
    ...sometimesOf(row),
    ...sentOf(row),
    ...(row.card === undefined ? {} : {
      context: row.card.context,
      recommendation: row.card.recommendation,
      where: row.card.where,
      decision: row.card.decision,
      answers: row.card.answers,
      chosen: row.card.chosen,
      ...(row.card.sha256 === undefined ? {} : { cardSha256: row.card.sha256 }),
      ...(row.card.cut === undefined ? {} : { cut: row.card.cut }),
      ...(row.card.full === undefined ? {} : { full: row.card.full }),
      ...writableOf(row.card),
      ...classOf(row.card),
    }),
  }
}

/** The server's `{"error": "..."}` text of a refused call, else the status line. */
async function errorText(res: Response, path: string): Promise<string> {
  const body = await res.json().catch(() => null) as { error?: unknown } | null
  return typeof body?.error === "string" && body.error !== ""
    ? body.error : `${path}: ${res.status} ${res.statusText}`
}

/** The login service's answer on a person's keys: the list, or KeysRefused with its word and rule. */
async function keysAnswer(res: Response): Promise<KeysView> {
  const body = await res.json().catch(() => null) as (Partial<KeysView> & { error?: unknown; rule?: unknown }) | null
  if (res.ok && body !== null && Array.isArray(body.keys) && Array.isArray(body.removed)) {
    return { rp_id: body.rp_id ?? "", origin: body.origin ?? "", keys: body.keys, removed: body.removed,
      ...(typeof body.published === "boolean" ? { published: body.published } : {}) }
  }
  throw new KeysRefused(res.status, typeof body?.error === "string" ? body.error : `${res.status} ${res.statusText}`,
    typeof body?.rule === "string" ? body.rule : "")
}

/** The answer's JSON body: a signed approval (RT-6.56) only where the page made one: a classed ask's yes. */
function answerBody(ask: Ask, choice: AnswerChoice, proof: string | null): Record<string, string> {
  return { ask: ask.id, choice, card: ask.cardSha256 ?? "", ...(proof ? { proof } : {}) }
}

/** The answer of `POST /v1/notices/confirm-all`: an unknown state reads as `sent`. */
function seenAllOf(body: { state?: unknown; n?: unknown }): NoticesSeenAll {
  const known: readonly unknown[] = ["confirmed", "none"]
  const state = known.includes(body.state) ? body.state as NoticesSeenAll["state"] : "sent"
  return { state, n: typeof body.n === "number" ? body.n : 0 }
}

export function httpApi(base: string): ConsoleApi {
  const strip = base.endsWith("/") ? base.slice(0, -1) : base
  const keysAct = async (body: Record<string, string>): Promise<KeysView> =>
    keysAnswer(await again(() => call(`${strip}/v1/keys/act`, {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }), "act"))
  return {
    async me() {
      const me = await json<WireMe>(strip, "/v1/me")
      return {
        username: me.username, displayName: me.display_name, groups: me.groups,
        // an older server sends no build: the footer says n/a
        build: { version: me.build?.version ?? null, revision: me.build?.revision ?? null },
        // an older server says nothing of the login's age: the page learns it from a refusal
        ...(typeof me.login_fresh_sec === "number" && Number.isFinite(me.login_fresh_sec)
          ? { loginFreshUntil: Date.now() + Math.max(0, me.login_fresh_sec) * 1000 } : {}),
        // a path on this origin only: no `//host` or `/\host`, which a browser reads as another
        ...(typeof me.fresh_login === "string" && /^\/(?![/\\])/.test(me.fresh_login)
          ? { freshLogin: me.fresh_login } : {}),
        ...(typeof me.anchor === "string" && me.anchor !== "" ? { anchor: me.anchor } : {}),
        ...(typeof me.operator === "boolean" ? { operator: me.operator } : {}),
        ...memberFields(me),
        ...(typeof me.homes === "boolean" ? { homes: me.homes } : {}),
        ...(me.join === undefined ? {} : { join: me.join }),
      }
    },
    watchFleet(onEvent: (event: FleetEvent) => void,
               onState?: (state: ConnState) => void): () => void {
      let opened = false
      // After a 401 no request leaves (#526): no stream is opened, and an open
      // one closes, so the browser does not reconnect it either.
      if (signedOut !== "in") return () => {}
      // Same-origin: EventSource carries the session cookie by default.
      const source = new EventSource(`${strip}/v1/fleet`)
      const unwatch = watchSignedOut(() => { if (signedOut !== "in") source.close() })
      source.onopen = () => { opened = true; onState?.("live") }
      source.onerror = () => {
        // CLOSED without a session or a server: error; in between, the
        // browser reconnects the stream itself.
        if (!opened || source.readyState === EventSource.CLOSED) {
          onState?.("error")
        } else {
          onState?.("reconnecting")
        }
      }
      source.onmessage = (ev) => {
        try {
          onEvent(JSON.parse(ev.data) as FleetEvent)
        } catch { /* one unreadable line does not end the stream */ }
      }
      return () => { unwatch(); source.close() }
    },
    async asks(): Promise<Ask[]> {
      const rows = await json<WireAsk[]>(strip, "/v1/asks")
      return rows.map(askOf)
    },
    async prompts(): Promise<PromptsAnswer> {
      const got = await json<{ prompts: Partial<PermissionPrompt>[]; reads?: unknown }>(strip, "/v1/prompts")
      // a server before 0.133.0 does not say: as before, what is empty is empty
      return { prompts: got.prompts.map(promptOf), reading: wordOf(got.reads, READINGS) ?? "yes" }
    },
    async answerPrompt(answer: PromptAnswer): Promise<PromptSent> {
      const path = "/v1/prompts/answer"
      const body = promptBody(answer)   // throws for an allow without a proof: nothing is sent
      const res = await call(`${strip}${path}`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
      const got = await res.json().catch(() => ({})) as { state?: unknown; outcome?: unknown; login?: unknown }
      if (res.status === 200 || res.status === 202) return promptSentOf(res.status, got)
      const login = typeof got.login === "string" && got.login.startsWith("/login") ? got.login : null
      throw new AnswerRefused(typeof got.state === "string" ? got.state : String(res.status), res.status, login)
    },
    async notices(): Promise<TheftNotice[]> {
      return await json<TheftNotice[]>(strip, "/v1/notices")
    },
    async confirmNotice(id: string): Promise<NoticeSeen> {
      // The console's one write (RT-6.34): a same-origin POST, so the server sees the
      // page's own Origin; the key alone, the server takes the anchor from the login.
      const path = `/v1/notices/confirm?id=${encodeURIComponent(id)}`
      const res = await call(`${strip}${path}`, { method: "POST", credentials: "same-origin" })
      if (res.status === 503) throw new Unavailable(path)
      if (res.status === 404) throw new Error("this notice is no longer open")
      if (!res.ok) throw new Error(`${path}: ${res.status} ${res.statusText}`)
      const body = await res.json() as { state?: unknown }
      return body.state === "confirmed" ? "confirmed" : "sent"
    },
    async confirmAllNotices(): Promise<NoticesSeenAll> {
      // "Seen all" (RT-6.34): the same same-origin POST without an id, the server confirms its own list.
      const path = "/v1/notices/confirm-all"
      const res = await call(`${strip}${path}`, { method: "POST", credentials: "same-origin" })
      if (res.status === 503) throw new Unavailable(path)
      if (!res.ok && res.status !== 202) throw new Error(`${path}: ${res.status} ${res.statusText}`)
      return seenAllOf(await res.json() as { state?: unknown; n?: unknown })
    },
    async answerAsk(ask: Ask, choice: AnswerChoice, proof: string | null = null): Promise<AnswerSent> {
      // The console's answer (RT-6.43 step 14): a same-origin POST of JSON, so the server
      // sees the page's own Origin; the ask, the choice and the card hash this page showed,
      // nothing about who answers: the server takes the person from the login.
      const path = "/v1/asks/answer"
      const res = await call(`${strip}${path}`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(answerBody(ask, choice, proof)),
      })
      const body = await res.json().catch(() => ({})) as { state?: unknown; login?: unknown }
      if (res.status === 200 || res.status === 202) {
        return body.state === "confirmed" ? "confirmed" : "sent"
      }
      const login = typeof body.login === "string" && body.login.startsWith("/login") ? body.login : null
      throw new AnswerRefused(typeof body.state === "string" ? body.state : String(res.status),
                              res.status, login)
    },
    async sendRemark(askId: string, text: string): Promise<void> {
      const path = "/v1/asks/remark"
      const res = await call(`${strip}${path}`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ask: askId, text }),
      })
      const body = await res.json().catch(() => ({})) as { state?: unknown; login?: unknown }
      // only a 200 that says so is sent: the server answers it when NATS refused nothing
      if (res.status === 200 && body.state === "sent") return
      const login = typeof body.login === "string" && body.login.startsWith("/login") ? body.login : null
      throw new AnswerRefused(typeof body.state === "string" ? body.state : "unavailable", res.status, login)
    },
    async groups(by: GroupBy, scope: Scope): Promise<GroupsAnswer> {
      return await json(strip, `/v1/groups?by=${by}&scope=${scope}`)
    },
    async graph(scope: Scope): Promise<GraphData> {
      return await json(strip, `/v1/graph?scope=${scope}`)
    },
    async goals(by: GoalBy, scope: Scope): Promise<GoalsAnswer> {
      return await json(strip, `/v1/goals?by=${by}&scope=${scope}`)
    },
    async stats(range: RangeKey): Promise<Report[]> {
      return await json(strip, `/v1/stats?range=${range}`)
    },
    async agentStats(): Promise<AgentStatsRow[]> {
      return await json(strip, "/v1/agent-stats")
    },
    async services(): Promise<ServicesAnswer> {
      return await json(strip, "/v1/services")
    },
    async thread(rootId: string, next?: string | null): Promise<ThreadPage> {
      const query = next ? `?next=${encodeURIComponent(next)}` : ""
      const page = await json<WireThread>(strip, `/v1/threads/${encodeURIComponent(rootId)}${query}`)
      return { rootId, posts: page.posts, next: page.next ?? null }
    },
    async latest(home: string, agent: string): Promise<LatestAnswer> {
      const page = await json<WireThread & { beginning?: unknown }>(strip,
        `/v1/latest/${encodeURIComponent(home)}/${encodeURIComponent(agent)}`)
      return { posts: page.posts ?? [], beginning: page.beginning === true }
    },
    async chatLink(postId: string): Promise<string | null> {
      const got = await json<{ link?: unknown }>(strip, `/v1/chat-link/${encodeURIComponent(postId)}`)
      return typeof got.link === "string" && got.link.startsWith("https://") ? got.link : null
    },
    async postInfos(ids: string[]): Promise<PostIdsAnswer> {
      if (ids.length === 0) return { posts: [], locked: [] }
      const got = await json<{ posts?: unknown; locked?: unknown }>(strip,
        `/v1/posts?ids=${ids.map(encodeURIComponent).join(",")}`)
      return {
        posts: (Array.isArray(got.posts) ? got.posts : []) as PostInfo[],
        locked: (Array.isArray(got.locked) ? got.locked : []).filter((h): h is string => typeof h === "string"),
      }
    },
    async homes(): Promise<HomesAnswer> {
      const path = "/v1/homes"
      const res = await again(() => call(`${strip}${path}`, { credentials: "same-origin" }), "read")
      if (res.status === 503) throw new Unavailable(path)
      if (!res.ok) throw new Error(await errorText(res, path))
      const body = await res.json() as Partial<HomesAnswer>
      return {
        owned: body.owned ?? [], offered: body.offered ?? [], names: body.names ?? {}, join: body.join ?? {},
        ...(body.member ? { member: body.member } : {}),
      }
    },
    async myAgents(): Promise<MyAgents | null> {
      const path = "/v1/my-agents"
      const res = await again(() => call(`${strip}${path}`, { credentials: "same-origin" }), "read")
      if (res.status === 404) return null // a login service before 0.119.0: no list, no banner
      if (res.status === 503) throw new Unavailable(path)
      if (!res.ok) throw new Error(await errorText(res, path))
      // `trust` stays out where the console server is older than it (#1812): the page gates nothing then
      const doc = (await res.json()) as Partial<MyAgents>
      return { agents: doc.agents ?? [], ...(doc.trust ? { trust: doc.trust } : {}) }
    },
    async joinPending(): Promise<JoinPending | null> {
      const path = "/v1/join-pending"
      const res = await call(`${strip}${path}`, { credentials: "same-origin" })
      if (res.status === 404) return null // a console before 0.131.0: no route, no row
      if (res.status === 503) throw new Unavailable(path)
      if (!res.ok) throw new Error(await errorText(res, path))
      const body = await res.json() as Partial<JoinPending>
      return { entries: body.entries ?? [], sign_in: body.sign_in ?? null, agent_logins: body.agent_logins ?? null }
    },
    async homesAct(body: HomeAct): Promise<void> {
      const path = "/v1/homes/act"
      const res = await again(() => call(`${strip}${path}`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }), "act")
      if (res.status === 503) throw new Unavailable(path)
      if (!res.ok) throw new Error(await errorText(res, path))
    },
    async trustOwn(): Promise<TrustOwn | null> {
      const path = "/v1/trust/own"
      const res = await call(`${strip}${path}`, { credentials: "same-origin" })
      if (res.status === 404) return null // a console before 0.134.0
      if (!res.ok) throw new Error(await errorText(res, path))
      return await res.json() as TrustOwn
    },
    async trustOwnRetry(): Promise<TrustRetry> {
      const path = "/v1/trust/own/retry"
      const res = await call(`${strip}${path}`, { method: "POST", credentials: "same-origin" })
      if (!res.ok) throw new Error(await errorText(res, path))
      return (await res.json() as { did: TrustRetry }).did
    },
    async keysList(): Promise<KeysView> {
      const res = await again(() => call(`${strip}/v1/keys`, { method: "GET", credentials: "same-origin" }), "read")
      return keysAnswer(res)
    },
    keysPut(envelope: string): Promise<KeysView> {
      return keysAct({ act: "put", envelope })
    },
    keysRemove(credentialId: string): Promise<KeysView> {
      return keysAct({ act: "remove", credential_id: credentialId })
    },
    async wish(wish: RoleWish): Promise<number> {
      const res = await call(`${strip}/v1/fleet/wish`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(wish),
      })
      const body = await res.json().catch(() => ({})) as { state?: unknown; until?: unknown }
      if (res.status === 200 && body.state === "sent" && typeof body.until === "number") return body.until
      throw new AnswerRefused(typeof body.state === "string" ? body.state : "unavailable", res.status, null)
    },
    async trustSend(body: TrustSend): Promise<void> {
      const path = "/v1/trust/send"
      const res = await call(`${strip}${path}`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
      if (res.ok) return
      const err = await res.json().catch(() => ({})) as { state?: unknown; login?: unknown }
      const login = typeof err.login === "string" && err.login.startsWith("/login") ? err.login : null
      throw new TrustRefused(typeof err.state === "string" ? err.state : String(res.status), res.status, login)
    },
  }
}

/** Cards arrive as events or as one snapshot payload; HTTP servers may also
 * answer GET /v1/fleet with the plain array once. Exported for the server
 * contract, kept beside the api it belongs to. */
export type FleetSnapshot = AgentCard[]
