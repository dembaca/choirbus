// The console API as ADR-15 point 10 defines it (docs/arc42, section 9):
// the same shapes the agents' tools return, so a number means the same in
// both. The console server (Python, ADR-015's decided point) will serve
// them; this app is built against a mock (mock.ts) or a real server
// (http.ts) behind the same ConsoleApi interface.
//
// The wire contract (what the server sends) is snake_case where the ADR
// spells it that way (`for_me`, `may_answer`, `hello_post_id`,
// `display_name`); `http.ts` maps the wire to the app's camelCase types —
// the mock speaks the app's shapes directly.

import type { ApprovalLevel } from "../trust/signedobj"

/** An agent's state as the console server reads it (ADR-015 point 5,
 * `Fleet.state_of`), the first that holds: `offline` at a bye or no fresh
 * presence; `waiting` while one of its asks waits on a human; `silent` while it did not take up
 * what waits for it (#201, "no response"); the state word
 * its presence states, `working`, `listening`, `idle` or `bus` (shown as "on the
 * bus": reachable and in no turn, also a server that never ran one, such as those
 * an OpenCode background service keeps alive); else `online` (or `away`) from an
 * MCP server before 0.105.0, which states no word. The agent's own claim, display
 * only. A state the console does not know shows as
 * "other". WAITING, BLOCKED and BYE are also words of posts; `waiting` here is
 * an open ask, not a post. */
export type AgentState =
  | "waiting" | "working" | "listening" | "idle" | "online" | "offline"
  | "bus" | "away" | "silent"

/** The list's order, the server's precedence with offline last; the older
 * words beside the word they stand for. Anything else sorts after. */
export const AGENT_STATES: readonly AgentState[] = [
  "waiting", "working", "listening", "bus", "idle", "away", "silent", "online", "offline",
]

/** The card's harness decides the logo: these, else "other" (ADR-015 point 6). */
// Held equal to natsbus.HARNESSES and stats.RUNTIMES by mcp/tests/test_console_records.py.
export type Harness =
  | "claude-code" | "opencode" | "cursor" | "codex" | "pi" | "vibe" | "other"

export const HARNESS_LABEL: Record<Harness, string> = {
  "claude-code": "Claude Code",
  opencode: "OpenCode",
  cursor: "Cursor",
  codex: "Codex",
  pi: "pi",
  vibe: "Mistral Vibe",
  other: "other",
}

/** How the fleet stream stands — one state for the whole console, shown in
 * the top bar; every view's failed load shows in the notice under it. */
export type ConnState = "connecting" | "live" | "reconnecting" | "syncing" | "error"

/** "none": her login holds no answer right, because no home of hers gives one or the login
 * service is older than 0.131.0; the page does not tell the two apart. */
export type MemberAnswers = "yes" | "none"

/** The operator the console is logged in as (`GET /v1/me`; the server runs
 * the Keycloak authorization-code flow with PKCE, the browser holds a
 * same-origin session cookie). */
export interface Operator {
  username: string
  displayName: string
  groups: string[]
  /** The console's own build, for the footer (#182). */
  build: BuildInfo
  /** When this login stops being fresh enough to send keys (RT-6.52 step 10a: a Keycloak
   * login of at most 10 minutes; answering an ask needs none since 0.127.0, #1167), in the
   * browser's milliseconds: the server's
   * seconds left, counted from when `/v1/me` came. Absent from a server that does not
   * say (before this release): then the page learns it from a refusal. A hint only. */
  loginFreshUntil?: number
  /** The path of a fresh login (`/login?fresh=1`), where Keycloak asks for the password. */
  freshLogin?: string
  /** The person's anchor from the login's own record (never the login name): what the Manage
   * page's signed objects name. Absent from an older server or before that record came. */
  anchor?: string
  /** In the operators group: only they may use the four operator views. Absent (an
   * older server, an old test's shape) is true: today's behaviour. */
  operator?: boolean
  /** A member who is no operator, reading her own sphere with a reader of her own (ADR-035
   * point 5): the Agents, Asks and Progress views, without threads and with no
   * Stats; answers where `memberAnswers` says so. Absent: the Manage page alone, as before. */
  memberView?: boolean
  /** Whether the person may answer asks here (#1341), as `/v1/me` says for the session; the
   * page reads it for a member (`memberView`) alone. Absent from an older server. */
  memberAnswers?: MemberAnswers
  /** Whether the Manage page is on (`GET /v1/homes` answers 501 when not). */
  homes?: boolean
  /** "Add agents" for the console's default home, or null/absent. */
  join?: JoinInfo | null
}

/** What the person needs to add agents to a home: the join URL, the DNS TXT record's
 * name (`_choirbus.<host>`, null for none) and the `export` lines: `CB_JOIN_URL` and, where the
 * URL names an owner, `CB_RESPONSIBLE_HUMAN`, which the drawer leaves out where the harness does
 * without it. */
export interface JoinEntry {
  url: string
  record: string | null
  commands: string[]
}

/** The console's default home's join: `GET /v1/me`'s `join`. */
export interface JoinInfo extends JoinEntry {
  base: string
  owner: string
  /** The console's pinned, verified release tag ("v0.116.0"); null where it pins none. */
  release?: string | null
  /** The marketplace's address on this console; null where it serves none. */
  marketplace?: string | null
  /** The marketplace's name (CB_CONSOLE_MARKETPLACE_NAME), for `/plugin install choirbus@<name>`. */
  marketplace_name?: string
}

/** Who set a home's agent setting, and when (`at`: RFC3339). */
export interface AgentsBy { by: string; by_anchor?: string; at: string }

/** A home's agent settings as `GET /v1/homes` lists them; each field is absent when unset. */
export interface HomeAgents {
  mandate?: { home: string; until?: string; note?: string } & AgentsBy
  debug?: { categories: string[]; until: string } & AgentsBy
}

/** A home record as `GET /v1/homes` lists it; people are subs (see `HomesAnswer.names`). */
export interface HomeRecord {
  name: string
  owner: string
  public: boolean
  members?: string[]
  bindings?: Record<string, string>
  planb?: unknown
  chat_ids?: unknown
  halt?: { by: string; admin: boolean; at: number | string; why?: string }
  retired?: { by: string; admin: boolean; at: number | string }
  offer?: { to: string; by: string; at: number | string }
  agents?: HomeAgents
  /** What the home is for, one line its owner wrote (#771); absent for none. */
  purpose?: string
}

/** A home the person belongs to and neither owns nor is offered (#927): read-only, its owner's
 * `sub` (the name is in `names`) and its state. */
export interface MemberHome {
  name: string
  owner: string
  /** The owner's anchor as the directory holds it, a dot kept (not the subject token with "~"): the form
   * agents read from the owner's agents' login records, so a follow record names it exactly as it comes
   * (RT-6.54). Absent from a login service before 0.123.0, or while the owner has no anchor yet. */
  owner_anchor?: string
  state: "active" | "halted" | "retired"
  /** Every identity of the tenant may read the home (#1518). Absent from a login service before 0.133.0. */
  public?: boolean
}

/** One login that waits for the person, `GET /v1/join-pending` (ADR-040 point 3.3, RT-6.51
 * step 12): what its host announced, the address it came from and when (ms). It carries no link
 * and no code; `key` only tells rows apart. */
export interface JoinPendingEntry {
  key: string
  home: string
  host: string
  project: string
  harness: string
  source: string
  at: number
}

/** Where a person ends all their agents' logins (#1378): the Applications page of their Keycloak
 * account and the agents' client id there, both from the console's own served settings. */
export interface AgentLogins {
  page: string
  client_id: string
}

/** The waiting logins of the person in the session, and where "Sign in" goes: the console's own
 * login page for devices (`<CB_LOGIN_ISSUER>/device`), null when the console serves no issuer. */
export interface JoinPending {
  entries: JoinPendingEntry[]
  sign_in: string | null
  /** Null when the console serves no issuer or no client id; absent before 0.132.0. */
  agent_logins?: AgentLogins | null
}

/** One of her own agents that holds a credential now, `GET /v1/my-agents` (#927): the name
 * of its credential, its readable name, its home and when that credential was issued (Unix seconds, 0 when
 * unknown): the last credential, not activity. */
export interface MyAgent {
  name: string
  /** Its readable name (0.121.0): the credential's name is a hash on NATS. Absent when the
   * login service sends none (an older one, or a record from before the agent's next credential). */
  alias?: string
  home: string
  last_login: number
  /** What the agent's own fresh presence states (RT-6.54 step 8, 0.123.0): its host follows its
   * home's crown now, and its host holds a live pin of her key. Both absent while its presence
   * is not known (not fresh, an older login service): "not known", never "no". */
  follows?: boolean
  pinned?: boolean
  /** The level of signed approvals that same presence states for its home (RT-6.52 step 13, 0.132.0).
   * Absent while the presence is not known, on a host without pins and from an older host or login service. */
  approvals?: AgentApprovals
  /** The number (`iat`) of the person's foreign-requests record in force at the agent's host, by that same
   * presence (RT-6.52 step 13, 0.132.0; #1495). Absent for none, while the presence is not known and from an older
   * host or login service. The agent's own word: a page that knows a lower number only becomes stricter. */
  foreign_requests?: { iat: number }
}

/** `GET /v1/my-agents`'s answer (#927): her own agents that hold a credential now, and from 0.134.0 the
 * trust state of her login (#1812): `left`, the seconds left of the login's ten-minute window, and
 * `covered`, the homes its credential may write. `waits` (#1902): the open homes without an agent of
 * hers where the login service gives the right too, so that a signed setting waits there for an agent;
 * absent for none, and with a login service before 0.134.0. `waits_known: false`: the login service has
 * such a list and the console does not know it just now, so `waits` says nothing; absent otherwise, with a
 * login service before 0.134.0 too, where none waits. The state says what the page may
 * keep off, never a grant: the console server renews the right early, but NATS still refuses a
 * publish it does not carry. Absent from an older console server: the page gates nothing then. */
export interface MyAgents {
  agents: MyAgent[]
  trust?: { left: number; covered: string[]; waits?: string[]; waits_known?: false }
}

/** What an agent says about signed approvals in its home: to show, never to sign from (a steered agent can
 * state anything about itself). */
export interface AgentApprovals {
  level: ApprovalLevel
  /** The end of the record in force (Unix seconds); absent without one, and the level is then "all". Not
   * compared with the clock on the way here. */
  until?: number
  /** The highest number (`iat`) the agent's host knows the person signed, in force or not; absent for none. */
  iat?: number
  /** Its open asks for which an unsigned approval is enough, at most 16 post ids, the newest; absent for none. */
  asks?: string[]
}

/** Why a person is not in a home's Mattermost channel, as the bridge words it (#1192). */
export type ChatGapWhy = "no_account" | "ambiguous" | "not_in_team" | "deactivated" | "bot" | "add_failed"

/** One home's Mattermost channel as the page says it (`GET /v1/homes`, `chat_people`, RT-6.50 step 12):
 * the caller is "in" it, "not_in" it (`why` says why) or the bridge has "unknown" (reported nothing yet,
 * or is of a release before 0.130.0). For the owner `others` lists the other people the bridge could not
 * add: a `sub` (the name is in `names`) or, for a person the directory has no name for, a short `label`. */
export interface ChatPeopleRow {
  state: "in" | "not_in" | "unknown"
  why?: ChatGapWhy
  at?: number
  others?: { sub?: string; label?: string; why: ChatGapWhy }[]
}

/** `GET /v1/homes`. */
export interface HomesAnswer {
  owned: HomeRecord[]
  offered: HomeRecord[]
  /** The homes she is a member of, read-only; absent from a login service before 0.119.0. */
  member?: MemberHome[]
  names: Record<string, string>
  /** The names of the retired homes the caller owns or is on the member list of, whatever the term (#1859);
   * absent from a login service before 0.134.0 or while there is none. */
  retired_names?: string[]
  /** The anchor of every member of the caller's own homes by `sub`, a dot kept (ADR-045 point 5): one map for
   * all homes, so who belongs to which stands in that home's `members`. Absent from a login service before
   * 0.132.0 or while it would be empty. */
  member_anchors?: Record<string, string>
  join: Record<string, JoinEntry>
  /** How many homes the person may hold, 0 when creating is off; absent from a login service
   * before 0.116.0. */
  limit?: number
  /** The homes that count against it: owned and not retired, or retired within the term. */
  held?: number
  /** How long a retired home still counts against the limit and stays listed, in seconds
   * (`CB_AUTH_HOMES_RETIRED_TERM`, #1264); absent from a login service before 0.131.0. */
  retired_term_sec?: number
  /** Per home bound to Mattermost and not retired: is the person in its channel (#1192); absent from a
   * login service before 0.130.0. */
  chat_people?: Record<string, ChatPeopleRow>
}

/** The body of `POST /v1/homes/act`. */
export type HomeAct =
  | { act: "create"; name: string; bridges?: string[]; purpose?: string }
  | { act: "purpose"; home: string; purpose: string }
  | { act: "bridges"; home: string; bridges: string[] }
  | { act: "halt"; home: string; why?: string }
  | { act: "lift" | "retire" | "withdraw" | "accept" | "decline"; home: string }
  | { act: "handover"; home: string; to: string }
  | { act: "agents"; home: string
      mandate?: { home: string; until?: string; note?: string } | null
      debug?: { categories: string[]; for_sec?: number } | null }
  | { act: "members"; home: string; add_names?: string[]; remove_names?: string[]; remove?: string[] }

/** The console's release version and source commit, written at image build
 * (#182); null when the server has none (a development run). */
export interface BuildInfo {
  version: string | null
  revision: string | null
}

/** An agent's card (ADR-015 point 6): what the agents list and the detail
 * page show of it. */
export type RoleName = "crown" | "reviewer"
/** A role symbol's state (RT-6.70 step 11), `why` a word for the tooltip, `note` the coordinator's reason for a
 * decline; `until`, `at` in ms: the end, and for `lapsed` when the home's switch was first seen off after the wish.
 * With `holder_old`: `holder`, the shown name of the home's coordinator, and `needs`, the release it must run first. */
export interface RoleMark {
  state: "off" | "wanted" | "active" | "ending"; until?: number; why?: string; note?: string; at?: number
  holder?: string; needs?: string
}
/** `mine`: the reader may click the symbols (their own agent in a home they own). */
export interface CardRoles { mine: boolean; crown: RoleMark | null; reviewer: RoleMark | null }
/** `POST /v1/fleet/wish`: the owner's wish for one of their own agents. */
export interface RoleWish { home: string; agent: string; role: RoleName; want: "on" | "end" }

export interface AgentCard {
  /** The agent's name on the bus: the stable key (on NATS a 25-character
   * hash without a prefix, the subject's last token, #274). */
  name: string
  /** What the card shows: the bot's username the agent states (the name
   * coordinator("who") shows), else the short bus name. */
  displayName: string
  /** The username the agent's presence states, even when another card
   * states it too (#199); "" when it states none. */
  statedName: string
  /** The readable name the login service issued, from the agent's attest record
   * (#522, ADR-018): shown beside the name above, never as the key; "" or
   * absent (an older server) for none. */
  alias?: string
  /** Another card states the same username: the name is not confirmed and
   * shows with a mark. */
  nameShared: boolean
  home: string
  /** The channels it visits beside its home (RT-6.16): the graph draws them
   * apart from the home edge. Empty when it has none. */
  guests: string[]
  state: AgentState
  /** Since when a push waits that an agent in state `silent` did not take up, ms (#201, "no
   * response"); null in every other state, absent from an older server. */
  untakenSince?: number | null
  /** The crown is a mark on the card, not a column (ADR-015 point 6). */
  crown: boolean
  /** Which machine the agent runs on, as its record states it (#1623): `null`
   * when an older MCP server sent none (unknown, never a guess). Absent from
   * an older server, and where the viewer may not see it (a member on another's
   * agent). */
  machine?: string | null
  /** The opaque id of the person the machine record is proven to be of (#1623):
   * the frames' key, never the display name; `null` when nothing proves it.
   * Sent with `machine`. */
  machineOwner?: string | null
  /** Why the agent is gone, when it is offline (#1623): `signed_off` (its
   * presence said bye), `vanished` (one that never did went stale) or
   * `unknown` (nothing states a reason). `null` while it runs; absent from an
   * older server. The graph's frames read it for grey and red. */
  left?: "signed_off" | "vanished" | "unknown" | null
  /** RT-6.62 step 10: "ad-hoc" while the agent's host counts its home's pattern. */
  pattern?: "ad-hoc" | null
  /** A pattern its host states would count: the home's owner is its owner. Absent from an older console. */
  patternCounts?: boolean
  /** It wears the crown of an `ad-hoc` home of its owner and states no pattern (an older host). */
  crownDespiteAdHoc?: boolean
  /** "Designated Reviewers" as its host states it (RT-6.70 step 8), only where it counts; null or absent:
   * not stated, which is not No. */
  reviewers?: boolean | null
  /** The role symbols (RT-6.70). Absent from an older console. */
  roles?: CardRoles
  /** null: not on the wire (an older MCP server states no card's data in its
   * presence). Harness, model, task, branch and open asks are self-stated
   * (RT-6.37): shown as text, never trusted. */
  harness: Harness | null
  model: string
  /** One line; customers as placeholders in production. */
  task: string
  role: "coordinator" | "member"
  /** The responsible human, with `autonomous` for a session without one. */
  for: string
  autonomous: boolean
  trusts: string[]
  capabilities: string[]
  project: string
  /** null: not stated (n/a); "": the agent stated no branch. */
  branch: string | null
  /** The pull request the agent named (#201): `url` is the server's own link to it on GitHub,
   * null when the repository is not known there: then the number is text. */
  pr: { number: number; url: string | null } | null
  /** Percent, or null when the bus does not carry it yet: unknown, never 0. */
  ctx: number | null
  /** The limits or the cost, when the card carries it. */
  limits: string | null
  version: string
  /** Its open asks (its own asks to a human still waiting, as its presence
   * states them), `asksForOperator` of those the operator's; `null` when not
   * stated (unknown is never guessed as 0). */
  openAsks: number | null
  asksForOperator: number | null
  /** Since the agent's bus started (the MCP server's bus start, not its HELLO post, #367), and its last post
   * in its home, ms: its presence states each (its clock, never later than
   * that presence); `null` when not stated (an older MCP server, no post yet),
   * never the presence's own time. */
  helloAt: number | null
  lastPostAt: number | null
  /** The agent is the person's own or trusts them, by its fresh attestation (the server's word): only
   * such an agent has a light (#1644). Absent from an older server: no light. */
  ownOrTrusted?: boolean
  /** Changes with each post in its home the presence states; null for none yet, and on every card that is
   * not `ownOrTrusted`. The post's time in the stream as the agent states it, unbounded: to compare, never to show. */
  postMark?: number | null
  /** Its own posts in its home of the last 24 hours and those of the last hour in twelve parts of five minutes,
   * oldest first (#1644): null when the presence states none, on an offline card and on every card that is not
   * `ownOrTrusted`. */
  posts24h?: number | null
  postCurve?: number[] | null
  /** Background work that outlives a turn, as its presence states it (#664): counts only,
   * `null` when none runs or an older MCP server states none. */
  background: { subagents: number; jobs: number } | null
  /** The post id of its HELLO: opens the HELLO thread in the detail. */
  helloPostId: string
}

/** What `GET /v1/fleet` streams after the cards: the changes. */
export type FleetEvent =
  | { type: "snapshot"; cards: AgentCard[] }
  | { type: "card"; card: AgentCard }
  | { type: "drop"; name: string }

/** An open ask, from the record the asking agent publishes on NATS
 * (RT-6.43 step 6): its title, and its card only for the asked human and the
 * people the asking agent trusts (the console server leaves it out for everyone
 * else, ADR-015, the owner's decision of 2026-11-28). The wire sends `for_me`/
 * `may_answer`/`agent_gone` and the card as one `card` object; the app speaks
 * `forMe`/`mayAnswer`/`agentGone` and keeps the card's parts on the ask. */
/** The login service's theft notice about the operator's own login key (RT-6.34, the ADR-015
 * addition of 2026-11-29 "a theft notice stays until its owner confirms it"): `GET /v1/notices`,
 * the open records of the operator's own anchor. `id` is the notice's key, what "Seen" sends;
 * the agent the record names (null for none), what was used from two networks
 * (`session`: the Keycloak session, `host_key`: the machine's key) and how (`copied`: in turn,
 * `moved`: once), its times in ms. A copied one stays until its owner says "Seen" in any
 * browser, or `exp` (30 days); a moved one is a report and goes at `exp` (a day). `state` is
 * `unconfirmed`: a confirmed one is not listed. Never the session id or the network. */
export interface TheftNotice {
  id: string
  agent: string | null
  kind: "session" | "host_key"
  verdict: "copied" | "moved"
  at: number
  exp: number
  state: "unconfirmed"
}

/** `POST /v1/notices/confirm?id=`: `confirmed` once the record came back confirmed, `sent`
 * when the login service has not written it yet; both take the notice off the list. */
export type NoticeSeen = "confirmed" | "sent"

/** `POST /v1/notices/confirm-all`: how many open notices the server confirmed (`n`) and whether
 * their records came back (`confirmed`), not yet (`sent`) or there was none (`none`). */
export interface NoticesSeenAll { state: "confirmed" | "sent" | "none"; n: number }

/** `GET /v1/prompts` (RT-6.43 step 15, the table "The console's route for a permission prompt's
 * answer" in ADR-015): a tool permission prompt of one of the operator's own agents. `text` is the
 * DM's text cut to 500 characters (`cut`), "" for a prompt the record does not list; `asked` and
 * `closed` are Unix seconds. `salt`, `call` and `description` are there only while the whole text is,
 * unchanged from the host: the page neutralizes them when it draws them. A server before 0.132.0
 * sends none of the keys from `tool` on; http.ts reads them as null and `answerable` false. */
export interface PermissionPrompt {
  agent: string
  name: string
  home: string
  id: string
  text: string
  cut: boolean
  asked: number
  state: "open" | "answered" | "expired" | "closed"
  closed: number
  where: string
  tool: string | null
  allow: "plain" | "signed" | "terminal" | null
  salt: string | null
  call: string | null
  description: string | null
  /** A hint for the buttons; the server's route and the host check again. */
  answerable: boolean
  /** The prompt may already be answered at the terminal (#1696): a hint, never a state or a verdict.
   * A server without it sends none, read as false. */
  doubt: boolean
  last: "refused" | null
  outcome: PromptOutcome | null
}

/** Whether this login's records arrive from the bus (RT-6.43 step 15): `wait` during a login or a short
 * reconnect, `no` while the console keeps trying, `ended` when only a new login reads again. */
export const READINGS = ["yes", "wait", "no", "ended"] as const
export type Reading = (typeof READINGS)[number]

/** `GET /v1/prompts`: the prompts, and whether anything is read at all. */
export interface PromptsAnswer { prompts: PermissionPrompt[]; reading: Reading }

export const PROMPT_OUTCOMES = ["allowed", "denied", "lapsed", "terminal"] as const
export type PromptOutcome = (typeof PROMPT_OUTCOMES)[number]

/** `POST /v1/prompts/answer`: an allow always with its signed proof, a deny never, but with the
 * name of the prompt it means. Nothing about who answers: the server takes that from the login. */
export type PromptAnswer = { agent: string; request: string } & (
  { behavior: "allow"; proof: string } | { behavior: "deny"; promptRef: string })

/** 200 `confirmed` (with what the prompt ended in) or `refused` (the host refused the signature),
 * 202 `sent`: published, no word back. */
export type PromptSent = { state: "confirmed"; outcome: PromptOutcome | null } | { state: "refused" } | { state: "sent" }

/** What `/v1/asks` says of a foreign request (RT-6.63 step 7). `anchor` and `name`: an agent requester's person
 * by its attestation; a person is looked up by the page. `iat` and `record`: the signed record in force at the
 * host, 0 and "" for none. `known`: the highest number the owner's agents state. */
export interface ForeignInfo {
  from: "agent" | "person"
  who: string
  home: string
  post: string
  iat: number
  record: string
  known: number
  anchor?: string
  name?: string
  /** The held request's text, another person's words: "" for a direct message or a post of files only, absent
   * where the card carries none or an unreadable one. `cut`: shortened. `files`: its attachments. */
  text?: string
  cut?: boolean
  files?: number
}

export interface Ask {
  /** The server's ask about a foreign request (ADR-045), for the owner of the asked agent alone. */
  foreign?: ForeignInfo
  /** The ask's post id: its Mattermost id, or for an ask over NATS (plan B
   * piece 6, #380) its NATS post id `n1:<home>:<n>`. An opaque key either way. */
  id: string
  /** The agent that asked, long and short, and its readable name (#522; "" or absent for none). */
  by: string
  displayName: string
  alias?: string
  /** The asking agent's home channel. */
  home: string
  /** The asking agent's repository as its presence states it, and its attested owner (#800):
   * what the Asks page groups by; null for none. */
  repo?: string | null
  owner?: string | null
  kind: "approval" | "question"
  /** The asked human by name, null when it waits on no listed human. */
  human: string | null
  /** The ask's title line, plain text (at most 200 characters). */
  need: string
  at: number
  /** `expired` after 24 h without an answer is a hint: the asking server decides. */
  end: "open" | "answered" | "expired"
  /** The strongest mark: its asked human is the operator's anchor (ADR-015
   * point 4); null (n/a) until the login's own record, which gives the anchor,
   * has arrived. */
  forMe: boolean | null
  /** Weaker: an ask to someone else by an agent whose owner or trusts name
   * the operator. */
  mayAnswer: boolean | null
  /** The asking agent's presence is not fresh. */
  agentGone: boolean
  /** An unsigned 👍/👎 in Mattermost that the asking host dropped because it pins keys (#1265,
   * RT-6.11 step 11): a note for the person, never an answer; the signed answer is the buttons
   * below. Absent for none, and from a server before 0.131.0. */
  unsignedReaction?: { emoji: string; at: number }
  /** #1881, RT-6.56 step 5b: the rule of the asking host's `approvals.verify` that refused this
   * person's signed answer, and when (Unix seconds). A note for the person, never an answer: absent
   * for none, and the server sends both keys only where a note names the ask and this reader may
   * answer it. */
  refused?: string
  refusedAt?: number
  /** The thread the ask sits in, for the detail (GET /v1/threads/<id>). */
  threadId: string
  /** The ask's card, plain text; absent or "" when the ask has none of it or
   * the reader may not see it. Context, recommendation and decision keep their
   * line breaks; `where` is one line. */
  context?: string
  recommendation?: string
  where?: string
  /** The decision's wording: what a yes approves. */
  decision?: string
  /** The ask's own answers, in the order and words it was posted with; absent
   * or empty, an approval reads go / no-go and a question has none. */
  answers?: string[]
  /** The answer a reaction picked; null for none or a reply. */
  chosen?: string | null
  /** The SHA-256 of the ask's card as the server holds it (docs/protocol.md), which an
   * answer from the console carries; absent from a server before console answers. */
  cardSha256?: string
  /** The record does not carry the ask's whole wording: answer it in the chat. */
  cut?: boolean
  /** The texts are the ask's whole wording, from its full card (#667 part 2): a `cut` record
   * does not stop the answer then. */
  full?: boolean
  /** The console may answer it (RT-6.43 step 14): an ask over NATS, whole, open, of a
   * reachable agent whose release reads console answers. A hint; the server checks again. */
  consoleAnswer?: boolean
  /** A free text to the asking agent can reach it (RT-6.43 step 14, ADR-031): the card shows
   * the field. A hint; the server checks again. */
  consoleRemark?: boolean
  /** The answer this login sent to the ask of an agent whose session ended (#1547), held by the
   * console server until the card ends; absent for none. */
  sent?: AnswerChoice
  /** Asked outside the asking agent's attested home (the lobby, a guest channel): a person's
   * answer right covers only that home, so the console does not answer it (RT-6.43 step 14). */
  outsideHome?: boolean
  /** The server has not read the ask's full card yet, which alone states its class: no yes goes out
   * until it has (#1767). */
  classPending?: boolean
  /** A classed ask's typed action (card v3, ADR-021), what a signed approval binds, and the asking
   * session's NATS name (RT-6.56 step 1); absent for an ask without a class. */
  typed?: AskTyped
}

/** The class and typed action of an ask (ADR-021 point 3) as its card v3 holds them. */
export interface AskTyped {
  class: "approach" | "effect" | "host"
  action: string
  object: string
  scope: string
  agent: string
}

/** What an answer from the console sends (docs/protocol.md): go or no for an ask with
 * no answers or two (the first or the second), A to D by position for three or four. */
export type AnswerChoice = "go" | "no" | "A" | "B" | "C" | "D"

/** `POST /v1/asks/answer` went out: `confirmed` once the agent's record showed it,
 * `sent` when the agent did not show it within 5 s (its server decides whether it counts). */
export type AnswerSent = "confirmed" | "sent"

/** Why the server sent no answer (RT-6.43 step 14), its `state` word. `login` names the
 * path of a fresh login when the credential's answer right ended (`login_stale`). */
export class AnswerRefused extends Error {
  constructor(readonly state: string, readonly status: number, readonly login: string | null = null) {
    super(`the answer was not sent: ${state}`)
    this.name = "AnswerRefused"
  }
}

/** A thread from the server's memory, paged, when the detail opens
 * (GET /v1/threads/<id>): `next` is the next cursor, null on the last page. */
export interface Post {
  id: string
  /** The thread's root id when this is a reply. */
  rootId: string | null
  author: string
  at: number
  /** The bus word first when the post carries one. */
  message: string
  /** The text was cut: `message` is its beginning. */
  truncated?: boolean
}

export interface ThreadPage {
  rootId: string
  posts: Post[]
  /** The next page's cursor, null on the last page. */
  next: string | null
}

/** The author and time behind one post id an ask names (#796): all the page
 * shows of a post it may not read; a lock stands for the rest. `rootId` names
 * the thread a reference opens: the root's when the post is a reply, its own
 * id when it stands at the head of one. */
export interface PostInfo {
  id: string
  rootId: string | null
  author: string
  at: number
}

/** `GET /v1/posts?ids=…` (#796, #1624): the posts found behind the ids an ask names,
 * and the homes the login service refused to read (their ids show the lock). */
export interface PostIdsAnswer {
  posts: PostInfo[]
  locked: string[]
}

/** An agent's latest posts as the latest read answered them (#796): the posts, and
 * whether the read's window began at the stream's own first message — fewer than ten
 * posts without it may be missing older ones, and the list says so. */
export interface LatestAnswer {
  posts: Post[]
  beginning: boolean
}

/** How the agents list groups its rows (#283): the server groups and counts. */
export type GroupBy = "home" | "repo" | "owner" | "host" | "version" | "none"

/** Whose agents the list shows: the operator's own, those that name the
 * operator as owner or trusted ("trusting me"), or everyone's. */
export type Scope = "mine" | "trusting" | "everyone"

/** The numbers the server counts of a set of agents (`GET /v1/groups`, #283);
 * the browser never counts over the presence cards. A token sum is null when
 * no agent counted states one (n/a, never 0); `tokensAgents` of `total`
 * agents are the ones the operator may see per-agent numbers of (own or
 * trusted, ADR-015 point 15) and that state a count: the sum covers those,
 * and the list says "6 of 7 agents" only when it leaves agents out. */
export interface GroupNumbers {
  total: number
  /** Agents by status group: working, listening, idle, offline, other. */
  states: Record<string, number>
  reachable: number
  working: number
  asksOpen: number
  asksForYou: number
  asksMayAnswer: number
  tokens: number | null
  tokensAgents: number
  /** How many of the group's agents the operator may see numbers of (own or trusted):
   * what `tokensAgents` and `tokensEqAgents` are "n of". */
  tokensSeen: number
  /** The same sum in input-token equivalents, as the stats page counts them, over the
   * agents that state them (`tokensEqAgents` of them); null when none does. */
  tokensEq: number | null
  tokensEqAgents: number
  /** The raw sum of exactly the agents counted in `tokensEq`; null when `tokensEq` is. */
  tokensEqRaw: number | null
}

/** One group of the list: its key and label, the names of its agents (the
 * rows come from the fleet stream's cards) and its numbers. */
export interface Group extends GroupNumbers {
  key: string
  label: string
  agents: string[]
  /** Home grouping only: the agents that visit this channel beside their own home,
   * listed after its own agents and never counted in the group's numbers. */
  guests?: string[]
  /** Host grouping only: whose machine it is, on a group whose machine name stands twice and
   * whose person is proven (#1623). */
  owner?: string
  /** Version grouping only, with a verified pinned release: that release, on a group
   * older than it (#1409). */
  olderThan?: string
}

/** The panel's ask tiles, whoever owns the asking agent: the open asks that
 * ask the operator, the open asks to another human by agents that trust the
 * operator, and all open asks in view. */
export interface GlanceAsks { forYou: number; mayAnswer: number; open: number }

/** `GET /v1/groups`: the groups, and the panel's numbers: the operator's own
 * agents, the whole flock and the asks. */
export interface GroupsAnswer {
  by: GroupBy
  scope: Scope
  groups: Group[]
  glance: { mine: GroupNumbers; flock: GroupNumbers; asks: GlanceAsks }
}

/** The graph beside the agents list (#353, `GET /v1/graph?scope=…`): the agents of
 * the list's scope, their owners and their channels; the server leaves out every
 * person and channel without an agent of the scope. */
export type GraphNode = {
  /** `agent:<name>`, `channel:<name>` or `person:<opaque>`: a person's id is a
   * keyed hash, never the owner's anchor; an edge's id is `<kind>:<from>-><to>`. */
  id: string
  kind: "person" | "channel" | "agent"
  label: string
  /** For an agent: it holds a crown. */
  crown?: boolean
  state?: AgentState
  /** For a person: the logged-in operator's own node (ADR-015 point 7),
   * marked from the login's own record's anchor — never from the browser. */
  you?: boolean
}

export interface GraphEdge {
  id: string
  from: string
  to: string
  /** `trusts`: the agent's owner, as attested; `coordinates`: its home
   * channel; `guest`: a channel it only visits (RT-6.16). */
  kind: "trusts" | "coordinates" | "guest"
}

export interface GraphData {
  nodes: GraphNode[]
  edges: GraphEdge[]
}

/** A report field: counts and seconds only, no names, no text
 * (ADR-015 point 8). A field a line does not have shows as "n/a",
 * never as 0 — so a missing value is null. */
export interface ReportField {
  label: string
  value: number | null
  unit: "count" | "s" | "%"
}

export interface ReportBar {
  label: string
  value: number
}

/** The three categories of the token split (RT-6.9 step 3). */
export type TokenCategory = "task" | "overhead" | "coordination"

/** One segment of a stacked bar: its value and its share of the bar,
 * within 0 to 100 (null when the bar has no tokens at all). */
export interface ReportSegment {
  category: TokenCategory
  value: number
  percent: number | null
}

/** One stacked bar (the tokens by category): the three categories in
 * input-token equivalents (`segments`) and in raw tokens (`raw`).
 * `estimated`: the split is an estimate, the bar says so. */
export interface ReportStack {
  label: string
  estimated: boolean
  segments: ReportSegment[]
  raw: ReportSegment[]
}

/** The time range of the Stats page (#284): `GET /v1/stats?range=`. */
export type RangeKey = "24h" | "7d" | "30d" | "90d" | "12m"

/** One bar of the activity chart: the agents' own posts of one bucket, in the four
 * groups and by every bus word (for the hover). `start` is the bucket's first second
 * (UTC, epoch seconds). */
export interface ActivityBar {
  start: number
  groups: Record<string, number>
  words: Record<string, number>
}

/** The first card (#284): one bar per hour, day, week or month. `unavailable` says
 * why there are no bars (24 h and no line carries hours). */
export interface Activity {
  bucket: "hour" | "day" | "week" | "month"
  groups: { id: string; label: string }[]
  bars: ActivityBar[]
  unavailable?: string
  /** "24 h": how many of the lines held carried hours (`lines` of `of`); running sessions' hours come with their next daily part. */
  hours?: { lines: number; of: number }
  /** The short reason behind `unavailable` ("hourly figures need agents that publish hourly"). */
  reason?: string
}

export interface Report {
  id: string
  title: string
  /** The range's label ("24 h", "7 d", "30 d", "90 d", "12 mo"), or "the 7 d before". */
  window: string
  /** Which export: when a value should draw attention. */
  warn?: string
  /** One line on how the numbers come about (an estimate's method). */
  note?: string
  /** Set when the whole card is n/a, and why (a range the stream does not hold); its
   * fields are then all n/a, never 0. */
  unavailable?: string
  fields: ReportField[]
  bars?: ReportBar[]
  stacks?: ReportStack[]
  activity?: Activity
}

/** One agent's token sums of a window (#201): `all` and the split by type
 * (the detail's "tokens/cache split"), the input's bus overhead and
 * coordination, summed over the same parts as `all`. A type no part states,
 * or an object stated empty, is null — n/a, never 0, the reports' rule; a
 * stated 0 stays 0; a window without any token counts at all is null as a
 * whole. */
export interface TokenSums {
  all: number | null
  in: number | null
  read: number | null
  w5m: number | null
  w1h: number | null
  out: number | null
  ovh: number | null
  coord: number | null
}

/** One row of `GET /v1/agent-stats` (#201): the canvas's per-agent numbers
 * from the STATS parts this session's own consumers deliver (RT-6.43 step 8)
 * — token sums of the last 24 hours and of the 7-day window, the posts,
 * wakes and tool calls of the last 24 hours. Only own or trusted agents have
 * a row: those whose attestation names the logged-in operator as owner or
 * trusted (ADR-015 point 15). "24 hours" are the parts the server received
 * in 24 hours; a long session's part may cover time before. A field no part
 * of the window carries is null, never 0. */
export interface AgentStatsRow {
  agent: string
  tok24h: TokenSums | null
  /** The last 24 hours in input-token equivalents, as the stats page counts them
   * (the server's `stats.split_summary`); null without the split (n/a, never 0). */
  tok24hEq: number | null
  tok7d: TokenSums | null
  posts24h: number | null
  wakes24h: number | null
  tools24h: number | null
}

/** How the Progress page groups its goals (#326): as the agents list, without status. */
export type GoalBy = "home" | "repo" | "owner" | "none"

/** A goal's state, as its record states it (the goal record of #364; paused since 0.117.0, #785). */
export type GoalState = "proposed" | "active" | "paused" | "done" | "dropped"
export const GOAL_STATES: readonly GoalState[] = ["proposed", "active", "paused", "done", "dropped"]

/** A step's five states, named neutrally (#326). */
export type StepState = "open" | "in-progress" | "in-check" | "waits-human" | "done"
export const STEP_STATES: readonly StepState[] = ["done", "in-check", "in-progress", "waits-human", "open"]

/** One step of a goal: its name, state, weight (1 to 10, how wide it is drawn), who works on
 * it (null when the record names nobody) and its links (https only). A step is no ticket. */
export interface GoalStep {
  name: string
  state: StepState
  weight: number
  who: string | null
  links: string[]
}

/** The coordinator's estimate, never a measurement: who estimated it and when (ms). */
export interface GoalEstimate {
  percent: number
  /** The estimated end, `YYYY-MM-DD`; null when the record names none. */
  end: string | null
  by: string
  byName: string
  /** Its readable name (#522): "" or absent for none. */
  byAlias?: string
  at: number
}

/** One update of a goal, from the record's history: null where that update had no estimate. */
export interface GoalPoint { at: number; percent: number | null; end: string | null }

/** One goal of a home (`GET /v1/goals`, #326, RT-6.43 step 13), as its newest record states it. */
export interface Goal {
  /** `<home>/<id>`: unique over the homes. */
  key: string
  id: string
  home: string
  repo: string | null
  /** The attested owner of the agent that wrote the newest record: its name, null when unknown. */
  owner: string | null
  /** That owner's anchor (subject form): what the Owner grouping keys by. */
  ownerKey: string | null
  title: string
  state: GoalState
  /** A paused goal's reason (#785); null for every other state. */
  why: string | null
  start: string | null
  /** null: no estimate, shown as n/a — never 0. */
  estimate: GoalEstimate | null
  writtenBy: string
  writtenByName: string
  /** The writer's readable name (#522): "" or absent for none. */
  writtenByAlias?: string
  writtenAt: number
  /** The estimate (else the record) is older than two hours. */
  stale: boolean
  /** the writer's owner is not the operator: shown "written by an agent of <owner>"; null without an anchor */
  foreign: boolean | null
  /** Steps waiting on a human named as the operator (0 for a foreign record); null without the anchor. */
  waitsOnYou: number | null
  steps: GoalStep[]
  trend: GoalPoint[]
  /** Steps the records state as done since `since` (a day back, else the oldest record). */
  pace: { steps: number; since: number } | null
}

export interface GoalGroup { key: string; label: string; goals: Goal[] }

/** `GET /v1/goals?by=&scope=`: the goals of the homes in view, grouped by the server, every
 * state in its group (#785: active, proposed, paused, done, dropped). `reading.reason` says why
 * there is nothing (none arrived, none read). */
export interface GoalsAnswer {
  by: GoalBy
  scope: Scope
  counts: Record<Scope, number>
  groups: GoalGroup[]
  reading: { records: number; refused: number; reason: string | null }
}

/** The whole API the app needs (ADR-015 point 10). */
/** One service tile of `GET /v1/services` (ADR-044). `since` and `last` are Unix seconds;
 * `reason` is one word with a fault; a number the server does not have is null. `loading`: the
 * session has not read the service's record yet. */
export type ServiceTile = {
  id: "auth" | "nats" | "bridge" | "console"
  state: "ok" | "fault" | "none" | "loading"
  since: number | null
  last: number | null
  reason: string | null
  numbers: Record<string, number | null>
}

export type ServicesAnswer = { services: ServiceTile[]; grafana: string | null }

export interface ConsoleApi {
  /** `GET /v1/me`: the logged-in operator. */
  me(): Promise<Operator>
  /** The cards once, then changes over SSE — one direction of push is
   * enough (ADR-015 point 10). watchFleet delivers snapshot and changes;
   * `onState` reports the stream itself when it changes; it returns the
   * stop function. */
  watchFleet(onEvent: (event: FleetEvent) => void,
             onState?: (state: ConnState) => void): () => void
  asks(): Promise<Ask[]>
  /** `GET /v1/prompts`: the operator's own agents' permission prompts (RT-6.43). */
  prompts(): Promise<PromptsAnswer>
  /** `POST /v1/prompts/answer`; a refusal is an AnswerRefused with the server's `state`. */
  answerPrompt(answer: PromptAnswer): Promise<PromptSent>
  /** `GET /v1/notices`: the theft notices about the operator's own login key (RT-6.34). */
  notices(): Promise<TheftNotice[]>
  /** `POST /v1/notices/confirm?id=`: the owner's "Seen" on one of them (RT-6.34), the
   * console's one write; it is gone in every browser of that owner. */
  confirmNotice(id: string): Promise<NoticeSeen>
  /** `POST /v1/notices/confirm-all`: "Seen all", every open notice of the owner at once (RT-6.34);
   * no id is sent, the server takes its own list. */
  confirmAllNotices(): Promise<NoticesSeenAll>
  /** `POST /v1/asks/answer`: the operator's answer to an ask over NATS, published under
   * their own name (RT-6.43 step 14); throws AnswerRefused when nothing was sent. */
  /** `proof`: base64url of a signed approval's envelope (RT-6.56), only for a classed ask. */
  answerAsk(ask: Ask, choice: AnswerChoice, proof?: string | null): Promise<AnswerSent>
  /** `POST /v1/asks/remark` (RT-6.43 step 14): a free text on an open ask, which approves
   * nothing. Resolves only once the server answered `sent`; throws AnswerRefused otherwise. */
  sendRemark(askId: string, text: string): Promise<void>
  /** `GET /v1/groups`: the groups of the list and the panel's numbers (#283). */
  groups(by: GroupBy, scope: Scope): Promise<GroupsAnswer>
  /** `GET /v1/graph`: the graph beside the list, over the same scope (#353). */
  graph(scope: Scope): Promise<GraphData>
  /** `GET /v1/goals`: the Progress page's goals, as the coordinators estimate them (#326). */
  goals(by: GoalBy, scope: Scope): Promise<GoalsAnswer>
  stats(range: RangeKey): Promise<Report[]>
  agentStats(): Promise<AgentStatsRow[]>
  /** `GET /v1/services`: the four service tiles of the Stats page (ADR-044), operators only. */
  services(): Promise<ServicesAnswer>
  thread(rootId: string, next?: string | null): Promise<ThreadPage>
  /** `GET /v1/latest/<home>/<agent>` (#796): the agent's ten latest posts in its home,
   * newest last; an empty list when it posted nothing the stream holds. */
  latest(home: string, agent: string): Promise<LatestAnswer>
  /** `GET /v1/chat-link/<id>` (#796): the chat's absolute https link of one post, the
   * bridge's alone to give; null without one — no chat, no copy, no bridge. */
  chatLink(postId: string): Promise<string | null>
  /** `GET /v1/posts?ids=…` (#796, #1624): the author and time behind the post ids an
   * ask names (at most sixteen), and the homes the login service refused to read —
   * their ids show the lock; ids the answer leaves out show as plain text. */
  postInfos(ids: string[]): Promise<PostIdsAnswer>
  /** `GET /v1/homes`: the person's homes, the offers to them and the join texts. */
  homes(): Promise<HomesAnswer>
  /** `GET /v1/my-agents` (#927): her own agents that hold a credential now, with the trust state
   * of her login from 0.134.0 (#1812); null when the login service has no such route yet
   * (an older one: the list is unavailable, no error). */
  myAgents(): Promise<MyAgents | null>
  /** `GET /v1/join-pending` (ADR-040 point 3.3): the logins that wait for her; null from a
   * console before 0.131.0 (no route: no row, no error). */
  joinPending(): Promise<JoinPending | null>
  /** `POST /v1/homes/act`; throws an Error with the server's `error` text when refused. */
  homesAct(body: HomeAct): Promise<void>
  /** `POST /v1/trust/send` (RT-6.52 step 10c): one signed envelope to a home's trust subject,
   * published under the person's own login; throws TrustRefused when nothing was sent. */
  trustSend(body: TrustSend): Promise<void>
  /** `POST /v1/fleet/wish` (RT-6.70 step 1): the wish's `until` in ms; a refusal is an AnswerRefused with the server's `state`. */
  wish(wish: RoleWish): Promise<number>
  /** `GET /v1/trust/own` (RT-6.52 step 10d): the person's own signed settings as the bus holds them, not judged;
   * null from a console before 0.134.0 (no route). */
  trustOwn(): Promise<TrustOwn | null>
  /** `POST /v1/trust/own/retry`: what "Try again" did; `later`: no more for now. */
  trustOwnRetry(): Promise<TrustRetry>
  /** The person's own passkeys (RT-6.55 step 4); throws KeysRefused with the login service's word. */
  keysList(): Promise<KeysView>
  /** Registers a key (an envelope the page signed, as base64url) or removes one; answers the list after it. */
  keysPut(envelope: string): Promise<KeysView>
  keysRemove(credentialId: string): Promise<KeysView>
}

/** What `POST /v1/trust/send` takes: the home and the envelope's canonical JSON text (at most
 * 8 KiB), an object for the person's own key or their follow record (RT-6.54). */
export interface TrustSend { home: string; envelope: string }

/** The records of the person's own trust subjects, the envelope as base64url; only `complete` has any. */
export interface TrustOwn { state: "reading" | "complete" | "unreadable"; records: { home: string; envelope: string }[] }
export type TrustRetry = "waiting" | "replaced" | "failed" | "later"

/** A key of a person's list as the login service states it (RT-6.55 step 4). */
export interface PersonKey { credential_id: string; alg: "ES256" | "EdDSA" | "RS256"; public_key: string; label: string; added: number; key_added?: string }
/** The person's own key list: `rp_id` and `origin` are "" before the first key. */
export interface KeysView { rp_id: string; origin: string; keys: PersonKey[]; removed: { credential_id: string; at: number }[]; published?: boolean }
/** A refusal of the keys routes: the login service's status, its word and its rule. */
export class KeysRefused extends Error {
  constructor(readonly status: number, text: string, readonly rule: string) {
    super(text)
    this.name = "KeysRefused"
  }
}

/** Why the server sent nothing (`login_stale`: a fresh login first, `login` names its path). */
export class TrustRefused extends Error {
  constructor(readonly state: string, readonly status: number, readonly login: string | null = null) {
    super(`nothing was sent: ${state}`)
    this.name = "TrustRefused"
  }
}

/** A NATS post id, `n1:<channel>:<n>` (the shape of `ids.NATS_POST` in the MCP
 * server, never a direct message's `n1:@dm:<n>`): an ask over NATS (plan B
 * piece 6, #380) is keyed by it. Held here once for the wire guard and the UI. */
export const NATS_POST_ID = /^n1:[a-z0-9][a-z0-9_-]{0,63}:[1-9][0-9]{0,17}$/

export function isNatsPostId(id: string): boolean {
  return NATS_POST_ID.test(id)
}
