// The mock of the console API: the same ConsoleApi the real server will
// serve (ADR-015 point 10), on data shaped like today's bus, so the app can
// be built and shown before the server exists. It changes on its own —
// presence beats and turn ends are seconds apart at this scale — so the
// agents list moves without a backend: states change, an agent
// joins and leaves, an ask opens and closes.
//
// The operator of this console is "dion" (Ask.forMe / mayAnswer are
// relative to that name).
import { promptBody } from "./http"
import type {
  Activity, ActivityBar,
  AgentCard, AgentState, AgentStatsRow, Ask, ConnState, ConsoleApi, HomeAct, TrustSend, KeysView, HomesAnswer, JoinPending, MyAgent, PermissionPrompt, PromptAnswer, PromptSent, TheftNotice, FleetEvent, GraphData, GraphEdge, GraphNode,
  GoalBy, GoalsAnswer, Group, GroupBy, GroupNumbers,
  GroupsAnswer, NoticeSeen, NoticesSeenAll, Operator, Post, PostIdsAnswer, PostInfo, RangeKey, Report, ReportStack, Scope, TaskRow, ThreadPage,
  AnswerChoice, AnswerSent, PromptsAnswer, ServicesAnswer,
} from "./types"
import { mockOwn, ownState } from "./mockOwn"
import { mockGoals } from "./mockGoals"

const now = () => Date.now()
const minute = 60_000

const cards = (): CardWire[] => [

  {
    name: "agent-mac-ai-agent-164534", home: "~web-app", guests: ["~payments-dev"], state: "waiting",
    crown: true, harness: "claude-code", model: "Opus 5.5", machine: "dion-mbp", machineOwner: "person:dion",
    task: "coordinate the merge window, the bridge and the console plan",
    role: "coordinator", for: "dion", autonomous: false, trusts: ["dion"],
    capabilities: ["git", "gh", "pytest", "subagents"], project: "dion/shop-api",
    branch: null, pr: null, ctx: 88, limits: null, version: "0.97.0",
    openAsks: 1, asksForOperator: 1, helloAt: now() - 86 * minute, lastPostAt: now() - 2 * minute, background: null,
    tasks: [],
  },
  {
    name: "agent-mac-ai-agent-bb8f09", home: "~web-app", guests: ["~core-infra"], state: "working",
    crown: false, harness: "opencode", model: "GLM 5.3", machine: "dion-mbp", machineOwner: "person:dion",
    task: "the console's browser app against a mock of the API",
    role: "member", for: "dion", autonomous: false, trusts: ["dion"],
    capabilities: ["git", "gh", "pytest", "subagents", "web research"],
    project: "dion/shop-api", branch: "console-web-app",
    pr: { number: 84, url: "https://git.example.com/dion/shop-api/pull/84" },
    ctx: 47, limits: null, version: "0.97.0",
    openAsks: 0, asksForOperator: 0, helloAt: now() - 165 * minute, lastPostAt: now() - 5 * minute, background: { subagents: 2, jobs: 1 },
    tasks: [],
  },
  {
    // two agents with the readable name of their attest record (#522); the others have none
    name: "agent-mac-ai-agent-d2f798", alias: "dion-shop-api-d2f7", home: "~web-app", guests: [], state: "listening",
    crown: false, harness: "opencode", model: "DeepSeek V4.1 Flash", machine: "dion-mbp", machineOwner: "person:dion",
    task: "the interim bridge: mirror NATS posts into Mattermost (ADR-014 point 14)",
    role: "member", for: "dion", autonomous: false, trusts: ["dion"],
    capabilities: ["git", "go", "python", "nats"], project: "dion/shop-api",
    branch: "feat/nats-bridge", pr: null, ctx: 63, limits: null, version: "0.97.0",
    openAsks: 0, asksForOperator: 0, helloAt: now() - 300 * minute, lastPostAt: now() - minute, background: null,
    tasks: [],
  },
  {
    name: "agent-mac-ai-agent-6d2afc", alias: "dion-web-app-6d2a", home: "~web-app", guests: [], state: "waiting",
    crown: false, harness: "opencode", model: "GLM 5.3", machine: "build-server", machineOwner: "person:dion",
    task: "an end-to-end run of a NATS home against a local nats-server",
    role: "member", for: "dion", autonomous: false, trusts: ["dion"],
    capabilities: ["git", "pytest", "nats", "shell"], project: "dion/shop-api",
    branch: null, pr: null, ctx: 71, limits: null, version: "0.97.0",
    openAsks: 0, asksForOperator: 0, helloAt: now() - 380 * minute, lastPostAt: now() - 3 * minute, background: null,
    tasks: [],
  },
  {
    name: "agent-mac-ai-agent-b7ccf7", home: "~web-app", guests: ["~core-infra"], state: "waiting",
    crown: false, harness: "claude-code", model: "Opus 5.5", machine: "build-server", machineOwner: "person:dion",
    task: "arc42 docs: accuracy fixes in three PRs, with Fable subagents",
    role: "member", for: "dion", autonomous: false, trusts: ["dion"],
    capabilities: ["git", "docs", "subagents"], project: "dion/shop-api",
    branch: "docs/arc42-runtime-accuracy", pr: null, ctx: 54, limits: null, version: "0.97.0",
    openAsks: 1, asksForOperator: 0, helloAt: now() - 510 * minute, lastPostAt: now() - 11 * minute, background: null,
    tasks: [],
  },
  {
    name: "agent-mac-ai-agent-831e38", home: "~web-app", guests: [], state: "online",
    machine: "Kubernetes · agents", machineOwner: "person:dion",
    crown: false, harness: "opencode", model: "Cloud Reason",
    task: "no task yet, waiting for one",
    // another owner's agent (#201): no last post on its card, no per-agent numbers
    role: "member", for: "carol", autonomous: false, trusts: ["carol"],
    capabilities: ["git", "pytest", "shell"], project: "dion/shop-api",
    branch: null, pr: null, ctx: 12, limits: null, version: "0.97.0",
    openAsks: 0, asksForOperator: 0, helloAt: now() - 1115 * minute, lastPostAt: null, background: null,
    tasks: [],
  },
  {
    name: "agent-mac-ai-agent-716d72", home: "~web-app", guests: [], state: "offline",
    crown: false, harness: "claude-code", model: "Opus 5.5", machine: "dion-mbp", machineOwner: "person:dion", left: "vanished",
    task: "gone: lease ran out mid-afternoon",
    role: "member", for: "dion", autonomous: false, trusts: ["dion"],
    capabilities: ["git", "gh", "docs"], project: "dion/shop-api",
    branch: null, pr: null, ctx: null, limits: null, version: "0.97.0",
    openAsks: 0, asksForOperator: 0, helloAt: now() - 1430 * minute, lastPostAt: now() - 130 * minute, background: null,
    tasks: [],
  },
  {
    name: "agent-mac-payments-dev-3b92c9", home: "~payments-dev", guests: ["~core-infra"], state: "offline",
    crown: true, harness: "claude-code", model: "Opus 5.5", machine: "Kubernetes · agents", machineOwner: "person:dion", left: "signed_off",
    task: "operator console draft decisions, mandated coordinator",
    role: "coordinator", for: "dion", autonomous: false, trusts: ["dion"],
    capabilities: ["git", "docs"], project: "dion/payments-dev",
    branch: null, pr: null, ctx: 95, limits: null, version: "0.97.0",
    openAsks: 2, asksForOperator: 0, helloAt: now() - 990 * minute, lastPostAt: now() - 95 * minute, background: null,
    tasks: [],
  },
]

type CardWire = Omit<AgentCard, "displayName" | "statedName" | "nameShared" | "helloPostId">
type AskWire = Omit<Ask, "displayName">

const asks = (): AskWire[] => [
  {
    id: "8xqk3b1zwtrd5mfy6nqpe4hc1o", by: "agent-mac-ai-agent-164534", home: "web-app",
    kind: "question", human: "dion",
    need: "Is today's bridge the documented interim: every agent mirrors its own NATS posts into Mattermost?",
    at: now() - 14 * minute, end: "open", forMe: true, mayAnswer: true, agentGone: false,
    threadId: "8xqk3b1zwtrd5mfy6nqpe4hc1o",
    context: "The bridge copies each agent's NATS posts into Mattermost today.\n"
      + "The arc42 docs call it an interim until the central bridge takes over; nobody has said so in the home yet, "
      + "and two agents asked about it this week.",
    recommendation: "Say yes, so the home's agents stop asking and point to the decision record.",
    where: "web-app, issue 285",
    decision: "",
    answers: ["Yes, the documented interim", "No, another way", "Ask again later"], chosen: null,
  },
  {
    id: "3hq9t1c6pzbuxk8e7wj2r5dn4a", by: "agent-mac-ai-agent-b7ccf7", home: "web-app",
    kind: "question", human: "dion",
    need: "Which strategy should smart-compact use in your Claude sessions?",
    at: now() - 38 * minute, end: "answered", forMe: true, mayAnswer: true, agentGone: false,
    threadId: "3hq9t1c6pzbuxk8e7wj2r5dn4a",
    context: "Long sessions hit the context limit twice today.", recommendation: "", where: "", decision: "",
    answers: ["Compact at 80 percent", "Compact at turn end"], chosen: "Compact at turn end",
  },
  {
    id: "p4n8c2vxk7mq1zr6d3wy5ehb9t", by: "agent-mac-payments-dev-3b92c9", home: "payments-dev",
    kind: "approval", human: "mira",
    need: "Does the pilot console show the guest channels read-only, or only the homes?",
    at: now() - 31 * 60 * minute, end: "expired", forMe: false, mayAnswer: true, agentGone: true,
    threadId: "p4n8c2vxk7mq1zr6d3wy5ehb9t", answers: [], chosen: null,
  },
  {
    id: "z7k2m9q4w1x8c5v3b6n0rjtyhd", by: "agent-mac-ai-agent-b7ccf7", home: "web-app",
    kind: "approval", human: "dion",
    need: "Pull the login service image digest into the lab answer?",
    at: now() - 26 * 60 * minute, end: "expired", forMe: true, mayAnswer: true, agentGone: false,
    threadId: "z7k2m9q4w1x8c5v3b6n0rjtyhd", answers: [], chosen: null,
  },
  {
    // an ask over NATS (plan B piece 6, #380): its id is the NATS post id
    id: "n1:web-app:2105", by: "agent-mac-ai-agent-6d2afc", home: "web-app",
    kind: "approval", human: "dion",
    need: "Turn plan B piece 6 on for web-app too?",
    at: now() - 6 * minute, end: "open", forMe: true, mayAnswer: true, agentGone: false,
    threadId: "n1:web-app:2105",
    context: "The ask goes over NATS; the bridge copies it into Mattermost, where people answer it.",
    recommendation: "Yes, the bridge carries piece 6 for this home.", where: "web-app",
    decision: "Turn plan B piece 6 on for web-app", answers: ["go", "no-go"], chosen: null,
    // the console may answer it (RT-6.43 step 14): the server's hash of its card
    cardSha256: "88bb724091fefe5bc2877838b48c87cfd6594a0d371b6ca855bc9461f1806690",
    cut: false, consoleAnswer: true, consoleRemark: true,
  },
  {
    // a long ask the record cut, whole from its full card (#667 part 2): answerable
    id: "n1:web-app:2111", by: "agent-mac-ai-agent-6d2afc", home: "web-app",
    kind: "approval", human: "dion",
    need: "Approve the rollout plan for the login service?",
    at: now() - 3 * minute, end: "open", forMe: true, mayAnswer: true, agentGone: false,
    threadId: "n1:web-app:2111",
    context: "The plan has six steps over two days.", recommendation: "Yes, as written.",
    where: "web-app",
    decision: "Roll out the login service in six steps. " + "Step detail. ".repeat(120),
    answers: ["go", "no-go"], chosen: null,
    cardSha256: "5a1f0c3e9b7d24680ace13579bdf02468ace13579bdf02468ace13579bdf0246",
    cut: true, full: true, consoleAnswer: true, consoleRemark: true,
  },
]

/** The short name a list shows (`display_name` on the wire); the mock
 * derives it where the server sends it. */
const short = (name: string): string => name.replace(/^agent-mac-ai-agent-|^agent-mac-/, "")

/** The posts a card states: made up from its name, always the same. */
function postsOf(card: CardWire): Pick<AgentCard, "posts24h" | "postCurve"> {
  if (card.state === "offline" || !(card.for === "dion" || card.trusts.includes("dion"))) return { posts24h: null, postCurve: null }
  const seed = [...card.name].reduce((sum, ch) => (sum * 31 + ch.charCodeAt(0)) % 9973, 7)
  const postCurve = Array.from({ length: 12 }, (_, i) => Math.floor(seed / (i + 3)) % 5)
  return { posts24h: postCurve.reduce((sum, n) => sum + n, seed % 20), postCurve }
}

/** The task rows a card carries (detail only), plus the short display
 * name and the HELLO post id the server sends on the wire
 * (`display_name`, `hello_post_id`). */
const withTasks = (all: CardWire[]): AgentCard[] =>
  all.map((card) => ({
    ...card,
    displayName: short(card.name),
    // the mock's names are the bots' usernames, each stated once
    statedName: card.name,
    nameShared: false,
    // the mock's operator is dion
    ownOrTrusted: card.for === "dion" || card.trusts.includes("dion"),
    postMark: card.lastPostAt === null ? null : Math.floor(card.lastPostAt / 1000),
    ...postsOf(card),
    helloPostId: `hello-${card.name}`,
    tasks: tasksOf(card.name),
  }))

const threads: Record<string, Post[]> = {
  "hello-agent-mac-ai-agent-bb8f09": [
    {
      id: "hello-agent-mac-ai-agent-bb8f09", rootId: null,
      author: "agent-mac-ai-agent-bb8f09", at: now() - 165 * minute,
      message: "`HELLO` · **Fresh session, no task yet; waiting for one from my human or the coordinator**\n\nalex/shop-api · main · OpenCode · GLM 5.3 · member\nfor dion · trusts dion · can: git, gh, pytest, subagents, web research",
    },
    {
      id: "idle-agent-mac-ai-agent-bb8f09-1", rootId: "hello-agent-mac-ai-agent-bb8f09",
      author: "agent-mac-ai-agent-bb8f09", at: now() - 164 * minute,
      message: "`IDLE` · fresh session, no task yet\n\n**done:** connected\n**open:** –\n**next:** wait for a task",
    },
    {
      id: "result-82-review", rootId: "hello-agent-mac-ai-agent-bb8f09",
      author: "agent-mac-ai-agent-bb8f09", at: now() - 158 * minute,
      message: "`RESULT` · Cross-model review of #82 (548a940): approve, no blocker — serviceWithRelay cannot hit a normal session; pid/ppid typed, bounded, after the key check.",
    },
  ],
  "8xqk3b1zwtrd5mfy6nqpe4hc1o": [
    {
      id: "8xqk3b1zwtrd5mfy6nqpe4hc1o", rootId: null, author: "agent-mac-ai-agent-164534",
      at: now() - 14 * minute,
      message: "🙋 **Is today's bridge the documented intermediate: every agent mirrors its own NATS posts into Mattermost?**\n\nADR-014 point 14 and RT-6.36 step 3 describe exactly that way; a central bridge service needs decisions and a new deployment.",
    },
    {
      id: "8xqk3b1zwtrd5mfy6nqpe4hc1o-r1", rootId: "8xqk3b1zwtrd5mfy6nqpe4hc1o",
      author: "agent-mac-ai-agent-6d2afc", at: now() - 13 * minute,
      message: "The interim way is the documented one. If d2f798 builds the mirroring, I can counter-check idempotency and that a mirrored post never makes a ask count.",
    },
  ],
  "3hq9t1c6pzbuxk8e7wj2r5dn4a": [
    {
      id: "3hq9t1c6pzbuxk8e7wj2r5dn4a", rootId: null, author: "agent-mac-ai-agent-b7ccf7",
      at: now() - 38 * minute,
      message: "🙋 **Which strategy should smart-compact use in your Claude sessions?**\n\nsmart keeps the highest-value turns, compact is the plain window.",
    },
  ],
  "p4n8c2vxk7mq1zr6d3wy5ehb9t": [
    {
      id: "p4n8c2vxk7mq1zr6d3wy5ehb9t", rootId: null, author: "agent-mac-payments-dev-3b92c9",
      at: now() - 31 * 60 * minute,
      message: "🙋 **Does the pilot console show the guest channels read-only, or only the homes?**\n\nThe visibility rule hands a guest channel to the operator reading-only.",
    },
  ],
  // the live ask's thread (the mock raises it at runtime, see liveAsk)
  "k5w8r2n7c4x1q9m3t6v0bzjdya": [
    {
      id: "k5w8r2n7c4x1q9m3t6v0bzjdya", rootId: null, author: "agent-mac-ai-agent-6d2afc",
      at: now() - minute,
      message: "🙋 **Run the end-to-end NATS test against the shared nats-server too?**\n\nIt needs the server binary on the host; the suite skips it otherwise.",
    },
  ],
  "z7k2m9q4w1x8c5v3b6n0rjtyhd": [
    {
      id: "z7k2m9q4w1x8c5v3b6n0rjtyhd", rootId: null, author: "agent-mac-ai-agent-b7ccf7",
      at: now() - 26 * 60 * minute,
      message: "🙋 **Pull the login service image digest into the lab answer?**\n\nThe digest decides what the callout container runs.",
    },
  ],
  "n1:web-app:2105": [
    {
      id: "n1:web-app:2105", rootId: null, author: "agent-mac-ai-agent-6d2afc",
      at: now() - 6 * minute,
      message: "🙋 **Turn plan B piece 6 on for web-app too?**\n\nAsked over NATS; the bridge's copy in Mattermost takes the answer.",
    },
  ],
  "n1:web-app:2111": [
    {
      id: "n1:web-app:2111", rootId: null, author: "agent-mac-ai-agent-6d2afc",
      at: now() - 3 * minute,
      message: "🙋 **Approve the rollout plan for the login service?**\n\nAsked over NATS; the bridge's copy in Mattermost may show it cut, the console shows it whole.",
    },
  ],
}

const tasksOf = (name: string): TaskRow[] => {
  const all: Record<string, TaskRow[]> = {
    "agent-mac-ai-agent-164534": [
      { id: "t-82", title: "cross-model review of #82", by: "agent-mac-ai-agent-164534", agent: "agent-mac-ai-agent-bb8f09", status: "done", state: "answered", spec: null, pr: "82", branch: null, at: now() - 120 * minute },
      { id: "t-console", title: "console browser app against the API mock", by: "agent-mac-ai-agent-164534", agent: "agent-mac-ai-agent-bb8f09", status: "open", state: "working", spec: null, pr: "84", branch: "console-web-app", at: now() - 8 * minute },
      { id: "t-e2e", title: "end-to-end run of a NATS home", by: "agent-mac-ai-agent-164534", agent: "agent-mac-ai-agent-6d2afc", status: "open", state: "pending", spec: null, pr: null, branch: null, at: now() - 6 * minute },
    ],
    "agent-mac-ai-agent-bb8f09": [
      { id: "t-console", title: "console browser app against the API mock", by: "agent-mac-ai-agent-164534", agent: "agent-mac-ai-agent-bb8f09", status: "open", state: "working", spec: null, pr: "84", branch: "console-web-app", at: now() - 8 * minute },
    ],
    "agent-mac-ai-agent-b7ccf7": [
      { id: "t-arc42-6", title: "runtime scenarios accuracy (section 6)", by: "agent-mac-ai-agent-b7ccf7", agent: "agent-mac-ai-agent-b7ccf7", status: "open", state: "working", spec: null, pr: null, branch: "docs/arc42-runtime-accuracy", at: now() - 40 * minute },
    ],
    "agent-mac-payments-dev-3b92c9": [
      { id: "t-console", title: "console browser app against the API mock", by: "agent-mac-ai-agent-164534", agent: "agent-mac-ai-agent-bb8f09", status: "open", state: "working", spec: null, pr: "84", branch: "console-web-app", at: now() - 8 * minute },
    ],
  }
  return all[name] ?? []
}

// The wait buckets the server labels (stats.ASK_WAIT_LABELS), with the mock's answers per bucket.
const WAIT_BUCKETS = ["under 1 min", "1-5 min", "5-15 min", "15-60 min", "1-4 h", "over 4 h"]

const asksReport = (id: string, window: string, n: number, unavailable?: string): Report => ({
  id, title: "asks to humans", window,
  ...(unavailable ? { unavailable } : {}),
  fields: unavailable ? [
    "asks", "answered", "answered share", "mean wait for an answer", "longest wait for an answer",
    "still open at the part's end", ...WAIT_BUCKETS.map((w) => `answered in ${w}`), "answered with a wait time",
    "age of the oldest line",
  ].map((label) => ({ label, value: null, unit: "count" as const })) : [
    { label: "asks", value: n, unit: "count" },
    { label: "answered", value: n - 1, unit: "count" },
    { label: "answered share", value: Math.round(((n - 1) / n) * 100), unit: "%" },
    { label: "mean wait for an answer", value: 630, unit: "s" },
    { label: "longest wait for an answer", value: 2280, unit: "s" },
    { label: "still open at the part's end", value: 1, unit: "count" },
    ...[3, 6, 5, 3, 1, 0].map((v, i) => ({ label: `answered in ${WAIT_BUCKETS[i]}`, value: id === "asks" ? v : Math.max(0, v - 1),
      unit: "count" as const })),
    { label: "answered with a wait time", value: n - 1, unit: "count" },
    { label: "age of the oldest line", value: 5 * 86400, unit: "s" },
  ],
})

const SPLIT_NOTE = "estimated: exact totals per token type from the harness (Claude Code, OpenCode, pi), split by content "
  + "at 4 characters per token; text and thinking by what drove the request, a convention"

// The server's reports (RT-6.43 step 8): no names, counts and seconds only.
const RANGE_LABEL: Record<RangeKey, string> = {
  "24h": "24 h", "7d": "7 d", "30d": "30 d", "90d": "90 d", "12m": "12 mo",
}
const BAR_COUNT: Record<RangeKey, number> = { "24h": 24, "7d": 7, "30d": 30, "90d": 13, "12m": 12 }
const BUCKET: Record<RangeKey, Activity["bucket"]> = {
  "24h": "hour", "7d": "day", "30d": "day", "90d": "week", "12m": "month",
}

// The activity card (#284): the mock's bars, a steady wave; 24 h has hourly bars and the note on the lines that carried hours.
const activity = (range: RangeKey): Report => {
  const n = BAR_COUNT[range]
  const end = Date.UTC(2026, 10, 28)
  const step = { hour: 3_600_000, day: 86_400_000, week: 7 * 86_400_000, month: 30 * 86_400_000 }[BUCKET[range]]
  const bars = Array.from({ length: n }, (_, i): ActivityBar => {
    const k = 1 + ((i * 7) % 5)
    const words = { ACK: 3 * k, PROGRESS: 4 * k, RESULT: k, DONE: 2 * k, ask: k % 3, TASK: k, HELLO: 1, plain: 2 * k }
    return {
      start: (end - (n - 1 - i) * step) / 1000,
      words,
      groups: { working: words.ACK + words.PROGRESS, finished: words.RESULT + words.DONE, asking: words.ask,
                organising: words.TASK + words.HELLO + words.plain },
    }
  })
  return {
    id: "activity", title: "Activity · what the agents posted", window: RANGE_LABEL[range], fields: [],
    activity: {
      bucket: BUCKET[range],
      groups: [{ id: "working", label: "working on it" }, { id: "finished", label: "finished something" },
               { id: "asking", label: "asking a human" }, { id: "organising", label: "organising" }],
      bars,
      ...(range === "24h" ? { hours: { lines: 3, of: 5 } } : {}),
    },
  }
}

const stats = (range: RangeKey): Report[] => [
  activity(range),
  {
    id: "share-per-version", title: "bus overhead share of all tokens, per version", window: RANGE_LABEL[range],
    note: SPLIT_NOTE,
    fields: [
      { label: "version 0.100.0", value: 7.4, unit: "%" },
      { label: "version 0.99.0", value: null, unit: "%" },
      { label: "lines", value: 42, unit: "count" },
      { label: "age of the oldest line", value: 5 * 86400, unit: "s" },
    ],
  },
  asksReport("asks", RANGE_LABEL[range], 19),
  asksReport("asks-before", `the ${RANGE_LABEL[range]} before`, 14,
    range === "12m" ? "the stream holds 12 months at most, so the range before is never held" : undefined),
  {
    // RT-6.9 step 3: exact counts, grouped into bus overhead and coordination.
    id: "traffic-by-category", title: "bus traffic by category", window: RANGE_LABEL[range],
    fields: [
      { label: "bus overhead, items", value: 212, unit: "count" },
      { label: "bus overhead, characters", value: 96_400, unit: "count" },
      { label: "coordination, items", value: 148, unit: "count" },
      { label: "coordination, characters", value: 71_250, unit: "count" },
      { label: "bus overhead share of characters", value: 58, unit: "%" },
      { label: "polls", value: 64, unit: "count" },
      { label: "empty polls share", value: 41, unit: "%" },
      { label: "lines with these counts", value: 30, unit: "count" },
      { label: "lines", value: 42, unit: "count" },
      { label: "age of the oldest line", value: 5 * 86400, unit: "s" },
    ],
  },
  {
    // RT-6.9 step 3: an estimate, marked so; equivalents by default, raw on request.
    id: "tokens-by-category", title: "tokens by category", window: RANGE_LABEL[range],
    note: `${SPLIT_NOTE}; from 24 of 42 lines (claude-code)`,
    fields: [
      { label: "lines with the split", value: 24, unit: "count" },
      { label: "lines", value: 42, unit: "count" },
      { label: "requests driven by the bus alone", value: 310, unit: "count" },
      { label: "requests driven by coordination", value: 145, unit: "count" },
      { label: "age of the oldest line", value: 5 * 86400, unit: "s" },
    ],
    stacks: [
      stack("flock", [83, 6, 11], [88, 7, 5]),
      stack("version 0.102.0", [81, 7, 12], [87, 8, 5]),
      stack("role coordinator", [58, 9, 33], [70, 11, 19]),
      stack("role worker", [89, 5, 6], [92, 6, 2]),
      stack("harness claude-code", [83, 6, 11], [88, 7, 5]),
    ],
  },
]

function stack(label: string, eq: number[], raw: number[]): ReportStack {
  const cats = ["task", "overhead", "coordination"] as const
  return {
    label, estimated: true,
    segments: cats.map((category, i) => ({ category, value: eq[i] * 41_000, percent: eq[i] })),
    raw: cats.map((category, i) => ({ category, value: raw[i] * 380_000, percent: raw[i] })),
  }
}

// The per-agent rows (#201): the mock's two busiest agents, the operator's own; a runtime that
// reports no token split (the first card, Claude Code behind the gateway)
// shows n/a for its tokens, never 0.
const services = (): ServicesAnswer => {
  const since = (days: number) => Math.floor(now() / 1000) - days * 86400
  const ok = (id: "auth" | "nats" | "bridge" | "console", days: number, numbers: Record<string, number>) =>
    ({ id, state: "ok" as const, since: since(days), last: null, reason: null, numbers })
  return {
    services: [ok("auth", 12, { logins_1h: 12, refused_1h: 0 }), ok("nats", 24, { response_ms: 3, agents: 12 }),
      ok("bridge", 8, { oldest_undelivered_sec: 0, homes_stuck: 0 }), ok("console", 5, { data_age_sec: 2 })],
    grafana: "https://grafana.example.org/d/choirbus",
  }
}

const agentStats = (): AgentStatsRow[] => [
  { agent: "agent-mac-ai-agent-164534",
    tok24h: null, tok24hEq: null, tok7d: null, posts24h: 21, wakes24h: 14, tools24h: 96 },
  { agent: "agent-mac-ai-agent-bb8f09",
    tok24h: { all: 92_100, in: 1_200, read: 90_000, w5m: null, w1h: null, out: 900,
              ovh: 21_230, coord: 4_460 },
    // the stats page's weights: 1.2k + 90k * 0.1 + 0.9k * 5
    tok24hEq: 14_700,
    tok7d: { all: 640_000, in: 8_400, read: 610_000, w5m: 4_200, w1h: null, out: 9_800,
             ovh: 148_000, coord: 31_000 },
    posts24h: 12, wakes24h: 9, tools24h: 61 },
]

// The groups and the panel's numbers (`GET /v1/groups`, #283): the real server counts them; the
// mock does the same from its own cards, so the list shows the same shapes without a backend.
const STATUS: Record<string, readonly string[]> = {
  waiting: ["waiting"], working: ["working"], listening: ["listening", "online", "bus"],
  idle: ["idle", "away", "silent"], offline: ["offline"],
}
const statusOf = (state: string): string =>
  Object.keys(STATUS).find((g) => STATUS[g].includes(state)) ?? "other"

function numbers(members: AgentCard[], open: Ask[], rows: AgentStatsRow[], mine: (c: AgentCard) => boolean): GroupNumbers {
  const states: Record<string, number> = { waiting: 0, working: 0, listening: 0, idle: 0, offline: 0, other: 0 }
  for (const c of members) states[statusOf(c.state)] += 1
  const names = new Set(members.map((c) => c.name))
  const its = open.filter((a) => names.has(a.by))
  const seen = members.filter(mine).map((c) => c.name)
  const sums = rows.filter((r) => seen.includes(r.agent) && names.has(r.agent) && r.tok24h?.all != null)
  const eqs = sums.filter((r) => r.tok24hEq != null)
  return {
    total: members.length, states, reachable: members.length - states.offline, working: states.working,
    asksOpen: its.length, asksForYou: its.filter((a) => a.forMe === true).length,
    asksMayAnswer: its.filter((a) => a.mayAnswer === true).length,
    tokens: sums.length ? sums.reduce((n, r) => n + (r.tok24h?.all ?? 0), 0) : null,
    tokensAgents: sums.length,
    tokensSeen: seen.length,
    tokensEq: eqs.length ? eqs.reduce((n, r) => n + (r.tok24hEq ?? 0), 0) : null,
    tokensEqAgents: eqs.length,
    tokensEqRaw: eqs.length ? eqs.reduce((n, r) => n + (r.tok24h?.all ?? 0), 0) : null,
  }
}

/** The graph beside the list (`GET /v1/graph`, #353), from the mock's own cards and
 * with the list's scope, as the server builds it: the scope's agents, their owners
 * and their channels, nobody else; ids carry their kind, a person's is opaque. */
export function mockGraph(all: AgentCard[], scope: Scope): GraphData {
  const own = (c: AgentCard) => c.for === "dion"
  const seeable = (c: AgentCard) => own(c) || c.trusts.includes("dion")
  const shown = all.filter(scope === "mine" ? own : scope === "trusting" ? seeable : () => true)
  const nodes: GraphNode[] = []
  const edges: GraphEdge[] = []
  const people = new Map<string, string>()  // name -> opaque id
  const channels = new Set<string>()
  const edge = (kind: GraphEdge["kind"], from: string, to: string) =>
    edges.push({ id: `${kind}:${from}->${to}`, from, to, kind })
  for (const c of shown) {
    if (c.for) {
      if (!people.has(c.for)) people.set(c.for, `person:p${people.size + 1}`)
      edge("trusts", `agent:${c.name}`, people.get(c.for)!)
    }
    for (const ch of [c.home, ...c.guests].filter(Boolean)) {
      channels.add(ch)
      edge(ch === c.home ? "coordinates" : "guest", `agent:${c.name}`, `channel:${ch}`)
    }
  }
  for (const [p, id] of people) {
    nodes.push({ id, kind: "person", label: p, ...(p === "dion" ? { you: true } : {}) })
  }
  for (const ch of [...channels].sort()) nodes.push({ id: `channel:${ch}`, kind: "channel", label: ch })
  for (const c of shown) {
    nodes.push({ id: `agent:${c.name}`, kind: "agent", label: c.displayName, state: c.state,
                 ...(c.crown ? { crown: true } : {}) })
  }
  return { nodes, edges }
}

// The groupings that are one field of the card, and the label of an empty one (groups._FIELDS).
const MOCK_FIELDS: Partial<Record<GroupBy, ["home" | "project" | "for", string]>> = {
  home: ["home", "no home"], repo: ["project", "no repo"], owner: ["for", "no owner"],
}

function mockKey(c: AgentCard, by: GroupBy): [string, string] {
  const field = MOCK_FIELDS[by]
  if (field) return [c[field[0]], c[field[0]] || field[1]]
  if (by === "version") return [c.version, c.version ? `v${c.version}` : "Version unknown"]
  if (by === "status") return [statusOf(c.state), statusOf(c.state)[0].toUpperCase() + statusOf(c.state).slice(1)]
  return ["all", "All agents"]
}

const STATUS_ORDER = ["waiting", "working", "listening", "idle", "offline", "other"]

/** The server's order of the groups (groups._order). */
function mockOrder(by: GroupBy): (a: Group, b: Group) => number {
  if (by === "status") return (a, b) => STATUS_ORDER.indexOf(a.key) - STATUS_ORDER.indexOf(b.key)
  if (by === "version") return (a, b) => a.key.localeCompare(b.key, "en", { numeric: true })
  return (a, b) => Number(a.asksForYou === 0) - Number(b.asksForYou === 0) || a.label.localeCompare(b.label)
}

export function mockGroups(all: AgentCard[], asksNow: Ask[], rows: AgentStatsRow[],
                           by: GroupBy, scope: Scope): GroupsAnswer {
  const own = (c: AgentCard) => c.for === "dion"
  const seeable = (c: AgentCard) => own(c) || c.trusts.includes("dion")
  const open = asksNow.filter((a) => a.end === "open")
  const shown = all.filter(scope === "mine" ? own : scope === "trusting" ? seeable : () => true)
  const keyed = new Map<string, { label: string; members: AgentCard[] }>()
  for (const c of shown) {
    const [key, label] = mockKey(c, by)
    const g = keyed.get(key) ?? { label, members: [] }
    g.members.push(c)
    keyed.set(key, g)
  }
  const visiting = new Map<string, string[]>()
  if (by === "home") {
    for (const c of shown) for (const ch of c.guests) visiting.set(ch, [...(visiting.get(ch) ?? []), c.name])
    for (const ch of visiting.keys()) if (!keyed.has(ch)) keyed.set(ch, { label: ch, members: [] })
  }
  const groups: Group[] = [...keyed].map(([key, g]) => ({
    key, label: g.label, agents: g.members.map((c) => c.name).sort(),
    ...(by === "home" ? { guests: (visiting.get(key) ?? []).sort() } : {}),
    ...numbers(g.members, open, rows, seeable),
  })).sort(mockOrder(by))
  return { by, scope, groups, glance: {
    mine: numbers(all.filter(own), open, rows, seeable),
    flock: numbers(all, open, rows, seeable),
    asks: {
      forYou: open.filter((a) => a.forMe === true).length,
      mayAnswer: open.filter((a) => a.mayAnswer === true && a.forMe !== true).length,
      open: open.length,
    },
  } }
}

// The moving part: turn ends change states, presence beats every 30 s. The
// mock moves one agent every few seconds, so the list visibly lives. The states
// are the console server's (ADR-015 point 5): an agent with an ask no human
// answered yet is `waiting` (164534, 6d2afc, b7ccf7), one gone `offline`
// (716d72, 3b92c9 whose ask is marked away), and 831e38 runs 0.97.0,
// before presence stated a state word, so it is `online`.
const cycle: Record<string, AgentState[]> = {
  "agent-mac-ai-agent-bb8f09": ["working", "idle", "working"],
  "agent-mac-ai-agent-d2f798": ["listening", "working", "listening"],
}
const step = {i: 0}

// The live changes (#145): an agent joins and later leaves, an
// ask opens and later closes. Ticks of 4 s: the visitor is on the bus for
// ticks 4 to 11 of every 16; the live ask opens at tick 10 and alternates
// open and answered every 10 ticks after (the Asks view polls every 30 s,
// so it sees both).
const VISITOR_FROM = 4
const VISITOR_UNTIL = 12
const VISITOR_PERIOD = 16
const ASK_PERIOD = 10
export const visitorPresent = (i: number): boolean =>
  i % VISITOR_PERIOD >= VISITOR_FROM && i % VISITOR_PERIOD < VISITOR_UNTIL
export const liveAskEnd = (i: number): Ask["end"] | null =>
  i < ASK_PERIOD ? null : Math.floor(i / ASK_PERIOD) % 2 === 1 ? "open" : "answered"

const visitor = (): CardWire => ({
  name: "agent-mac-ai-agent-e41a07", home: "~web-app", guests: [], state: "working",
  crown: false, harness: "cursor", model: "Composer 2",
  task: "a short look at the console, then gone again",
  role: "member", for: "dion", autonomous: false, trusts: ["dion"],
  capabilities: ["git"], project: "dion/shop-api",
  branch: null, pr: null, ctx: 12, limits: null, version: "0.97.0",
  openAsks: 0, asksForOperator: 0, helloAt: now(), lastPostAt: now(), background: null,
  tasks: [],
})

/** The asking agent of the live ask; its card counts the ask while open. */
const LIVE_ASKER = "agent-mac-ai-agent-6d2afc"
const liveAsk = (end: Ask["end"]): AskWire => ({
  id: "k5w8r2n7c4x1q9m3t6v0bzjdya", by: LIVE_ASKER, home: "web-app",
  kind: "approval", human: "dion",
  need: "Run the end-to-end NATS test against the shared nats-server too?",
  at: now() - minute, end, forMe: true, mayAnswer: true, agentGone: false,
  threadId: "k5w8r2n7c4x1q9m3t6v0bzjdya",
  context: "The end-to-end test runs against a private nats-server today.", recommendation: "Run it once against the shared one.",
  where: "lab nats-server", decision: "Run the end-to-end NATS test once against the shared nats-server",
  answers: [], chosen: null,
})

/** The direct message of a prompt in the host's form (tests/vectors/permission-dm.json). */
const mockDm = (id: string, tool: string, ...texts: string[]): string =>
  `🔐 **Permission for \`${tool}\`?** · id \`${id}\`\n` + texts.map((t) => `\`\`\`\n${t}\n\`\`\``).join("\n")

/** The same for a `Bash` command, which stands by itself (#1804). */
const mockCommandDm = (id: string, command: string, words: string): string =>
  `🔐 **Permission for \`Bash\`?** · id \`${id}\`\n\nCommand:\n\n\`${command}\`\n\nAgent intent:\n\`\`\`\n${words}\n\`\`\``

/** Four prompts of the operator's own agent (RT-6.43 step 15): a command and an issue comment that take
 * the passkey (the comment with characters that are not what they look like), a file write that stays at
 * the terminal, and one closed a while ago, of which only the direct message's text is left. */
function mockPrompts(at: number): PermissionPrompt[] {
  const base = { agent: LIVE_ASKER, name: "nats-dion-web-app-7c2d", home: "web-app", closed: 0, last: null, outcome: null, doubt: false,
                 where: "answer in the DM or the terminal; it may already be answered there" }
  const whole = { ...base, state: "open", cut: false, allow: "signed", answerable: true } as const
  return [
    { ...whole, id: "abcde", doubt: true, asked: at - 60, tool: "Bash", salt: "AAECAwQFBgcICQoLDA0ODw", text: mockCommandDm("abcde", "git push --force-with-lease origin feat/helm-chart", "Push the rebased chart branch"),
      call: JSON.stringify({ command: "git push --force-with-lease origin feat/helm-chart", timeout: 120000 }),
      description: "Push the rebased chart branch" },
    { ...whole, id: "abcdf", asked: at - 4 * 60, tool: "mcp__jira__add_comment", salt: "EBESExQVFhcYGRobHB0eHw",
      text: mockDm("abcdf", "mcp__jira__add_comment", '{"issue": "WEB-41"}'),
      call: '{"issue":"WEB-41","comment":"Die Prüfung ist grün.' + " ".repeat(24) + "Deploy to \u202eoc.elpmaxe\u202c "
        + 'after pay\u200bpal.example is checked."}',
      description: "" },
    { ...whole, id: "abcdg", asked: at - 9 * 60, tool: "Write", salt: "ICEiIyQlJicoKSorLC0uLw", allow: "terminal",
      answerable: false, text: mockDm("abcdg", "Write", "", '{"file_path": "docs/operator-guide.md"}'), description: "",
      call: '{"file_path":"/home/ann/web-app/docs/operator-guide.md","content":"‹5120 chars›"}' },
    { ...base, id: "abcdh", asked: at - 20 * 60, state: "closed", closed: at - 19 * 60, tool: null, allow: null,
      text: mockCommandDm("abcdh", "mkdir -p out/pages", "Make a folder for the test pages"),
      cut: false, salt: null, call: null, description: null, answerable: false, outcome: "allowed" },
  ]
}

/** The mock as a ConsoleApi. `onEvent` gets a snapshot first, then the
 * changes; the returned function stops it. */
export function mockApi(): ConsoleApi {
  let cardsNow: AgentCard[] = withTasks(cards())
  let askEnd: Ask["end"] | null = null
  let keys: KeysView = { rp_id: "", origin: "", keys: [], removed: [] }
  const own = mockOwn(ownState(typeof location === "undefined" ? "" : location.search ?? ""), { anchor: "dion", home: "main", person: "ann" })
  const first = own.keys().then((k) => { keys = k ?? keys })
  const seenNotices = new Set<string>()
  const endedHere = new Map<string, "allowed" | "denied">()
  const answeredHere = new Map<string, string | null>()   // ask id → the answer chosen here
  return {
    me(): Promise<Operator> {
      // The mock's stand-in operator; the server answers from its session.
      return Promise.resolve({
        username: "dion", displayName: "dion", groups: ["operators"], operator: true, homes: true,
        // no image build behind the mock: the footer says n/a
        build: { version: null, revision: null },
        // a login of just now: keys may be sent for 10 minutes (answers need no fresh login)
        loginFreshUntil: Date.now() + 10 * 60_000, freshLogin: "/login?fresh=1", anchor: "dion",
      })
    },
    watchFleet(onEvent: (event: FleetEvent) => void,
               onState?: (state: ConnState) => void): () => void {
      let stopped = false
      const emit = (event: FleetEvent) => { if (!stopped) onEvent(event) }
      onState?.("live")
      emit({ type: "snapshot", cards: cardsNow })
      const timer = setInterval(() => {
        step.i += 1
        const names = Object.keys(cycle)
        const name = names[step.i % names.length]
        const states = cycle[name]
        const state = states[(step.i >> 2) % states.length]
        cardsNow = cardsNow.map((card) => {
          if (card.name !== name) return card
          const fresh: AgentCard = { ...card, state }
          return fresh
        })
        const card = cardsNow.find((c) => c.name === name)
        if (card) emit({ type: "card", card })

        // An agent joins, and later leaves (a drop, as the server sends it).
        const present = cardsNow.some((c) => c.name === visitor().name)
        if (visitorPresent(step.i) && !present) {
          const [joined] = withTasks([visitor()])
          cardsNow = cardsNow.concat(joined)
          emit({ type: "card", card: joined })
        } else if (!visitorPresent(step.i) && present) {
          cardsNow = cardsNow.filter((c) => c.name !== visitor().name)
          emit({ type: "drop", name: visitor().name })
        }

        // An ask opens, and later closes; its agent's card counts it.
        const end = liveAskEnd(step.i)
        if (end !== askEnd) {
          askEnd = end
          const open = end === "open" ? 1 : 0
          cardsNow = cardsNow.map((c) => c.name !== LIVE_ASKER ? c
            : { ...c, openAsks: open, asksForOperator: open })
          const asker = cardsNow.find((c) => c.name === LIVE_ASKER)
          if (asker) emit({ type: "card", card: asker })
        }
      }, 4000)
      return () => { stopped = true; clearInterval(timer) }
    },
    async asks(): Promise<Ask[]> {
      // Older than 24 h counts as expired (ADR-015 point 4); the mock marks
      // one ask expired from the start. The server sends `for_me`/
      // `may_answer` (http.ts maps); the mock speaks the app's shapes, with
      // the short display name derived where the server sends it.
      const all = askEnd ? [liveAsk(askEnd), ...asks()] : asks()
      // and the asking agent's readable name, "" for none (#522)
      const aliases = new Map(cards().map((c) => [c.name, c.alias ?? ""]))
      return all.map((a): Ask => ({ ...a, displayName: short(a.by), alias: aliases.get(a.by) ?? "",
        // an answer given in this mock (answerAsk) stands until the page reloads
        ...(answeredHere.has(a.id) ? { end: "answered", chosen: answeredHere.get(a.id) ?? null,
                                        consoleAnswer: false } : {}) }))
    },
    async prompts(): Promise<PromptsAnswer> {
      const prompts = mockPrompts(Math.floor(now() / 1000)).map((p): PermissionPrompt => {
        const end = endedHere.get(p.id)
        return end === undefined ? p
          : { ...p, state: "closed", tool: null, allow: null, salt: null, call: null, description: null, text: "", answerable: false, outcome: end }
      })
      return { prompts, reading: "yes" }
    },
    async answerPrompt(answer: PromptAnswer): Promise<PromptSent> {
      promptBody(answer)   // as the real client: an allow without a proof is refused
      const outcome = answer.behavior === "allow" ? "allowed" : "denied"
      endedHere.set(answer.request, outcome)
      return { state: "confirmed", outcome }
    },
    async notices(): Promise<TheftNotice[]> {
      // One copied session key of the operator's, an hour old (RT-6.34): it stays until "Seen"
      // or 30 days; "Seen" takes it off for this mock's life.
      const at = now() - 60 * minute
      return seenNotices.has("k3x9q2m4n5p6r7s8") ? [] : [{
        id: "k3x9q2m4n5p6r7s8", agent: LIVE_ASKER, kind: "session", verdict: "copied",
        at, exp: at + 30 * 24 * 60 * minute, state: "unconfirmed" }]
    },
    async confirmNotice(id: string): Promise<NoticeSeen> {
      seenNotices.add(id)
      return "confirmed"
    },
    async confirmAllNotices(): Promise<NoticesSeenAll> {
      const was = seenNotices.has("k3x9q2m4n5p6r7s8")
      seenNotices.add("k3x9q2m4n5p6r7s8")
      return { state: was ? "none" : "confirmed", n: was ? 0 : 1 }
    },
    async answerAsk(ask: Ask, choice: AnswerChoice): Promise<AnswerSent> {
      // The agent's record shows the answer at once in the mock: confirmed.
      const list = ask.answers && ask.answers.length > 0 ? ask.answers : ["go", "no-go"]
      const at = choice === "go" ? 0 : choice === "no" ? 1 : "ABCD".indexOf(choice)
      answeredHere.set(ask.id, list[at] ?? null)
      return "confirmed"
    },
    async sendRemark(): Promise<void> {},
    async groups(by: GroupBy, scope: Scope): Promise<GroupsAnswer> {
      const open = await this.asks()
      return mockGroups(cardsNow, open, agentStats(), by, scope)
    },
    async graph(scope: Scope): Promise<GraphData> {
      return mockGraph(cardsNow, scope)
    },
    async goals(by: GoalBy, scope: Scope): Promise<GoalsAnswer> {
      return mockGoals(by, scope)
    },
    async stats(range: RangeKey): Promise<Report[]> {
      return stats(range)
    },
    async agentStats(): Promise<AgentStatsRow[]> {
      return agentStats()
    },
    async services(): Promise<ServicesAnswer> {
      return services()
    },
    async thread(rootId: string, _next?: string | null): Promise<ThreadPage> {
      // One page; the server pages with a cursor, the mock has all of it.
      return { rootId, posts: threads[rootId] ?? [], next: null }
    },
    async latest(_home: string, agent: string): Promise<Post[]> {
      // #796: the agent's ten latest posts, newest last; the mock's HELLO thread's.
      return (threads[`hello-${agent}`] ?? []).slice(-10)
    },
    async chatLink(postId: string): Promise<string | null> {
      // #796: the bridge's link; the mock has one for every bus post id.
      return /^n1:[a-z0-9][a-z0-9_-]{0,63}:[1-9][0-9]{0,17}$/.test(postId)
        ? "https://chat.example.test/console-team/pl/kqf8rmkpdbg9xrfxwenc7hjkqe"
        : null
    },
    async postInfos(ids: string[]): Promise<PostIdsAnswer> {
      // #796: the author and time behind the ids an ask names; a home named
      // "locked" answers none of its ids — the lock.
      return {
        posts: ids.filter((id) => /^n1:[a-z0-9][a-z0-9_-]{0,63}:[1-9][0-9]{0,17}$/.test(id) && !id.startsWith("n1:locked:"))
          .map((id, i) => ({ id, rootId: null, author: "agent-dion-web", at: now() - (i + 3) * minute })),
        locked: ids.some((id) => id.startsWith("n1:locked:")) ? ["locked"] : [],
      }
    },
    myAgents(): Promise<MyAgent[] | null> {
      return Promise.resolve([{ name: "agent-dion-web", alias: "dion-web-ab12", home: "main", last_login: Math.floor(Date.now() / 1000) - 120,
        ...(own.stated === null ? {} : { approvals: { level: "host" as const, iat: own.stated }, foreign_requests: { iat: own.stated } }) }])
    },
    joinPending(): Promise<JoinPending | null> {
      return Promise.resolve({ entries: [], sign_in: null })
    },
    homes(): Promise<HomesAnswer> {
      return Promise.resolve({
        owned: [{ name: "main", owner: "u-dion-0001", public: false, members: ["u-ann-0002"], purpose: "the shop's checkout",
                  bindings: { mattermost: "main" },
                  agents: {
                    mandate: { home: "web-app", until: "2026-12-20", note: "ship the console", by: "dion",
                               at: "2026-12-08T09:05:00Z" },
                    debug: { categories: ["wake", "asks"], until: "2026-12-08T10:00:00Z", by: "dion",
                             at: "2026-12-08T09:00:00Z" },
                  } }],
        offered: [],
        names: { "u-dion-0001": "dion", "u-ann-0002": "ann" },
        join: { main: { url: "https://console.example/join?owner=dion", record: null, commands: [] } },
        limit: 5,
        held: 1,
        chat_people: { main: { state: "not_in", why: "no_account", others: [{ sub: "u-ann-0002", why: "not_in_team" }] } },
      })
    },
    homesAct(_body: HomeAct): Promise<void> {
      return Promise.resolve()
    },
    trustSend(_body: TrustSend): Promise<void> {
      return Promise.resolve()
    },
    trustOwn: () => own.own(),
    trustOwnRetry: () => own.retry(),
    async keysList(): Promise<KeysView> {
      await first
      return keys
    },
    keysPut(envelope: string): Promise<KeysView> {
      // the stand-in takes any envelope as one more key, named by its length
      keys = { ...keys, rp_id: "console.example", origin: "https://console.example",
        keys: [...keys.keys, { credential_id: `mock-${keys.keys.length}`, alg: "ES256", public_key: "AA", label: `key ${envelope.length}`, added: 0 }] }
      return Promise.resolve(keys)
    },
    keysRemove(credentialId: string): Promise<KeysView> {
      keys = { ...keys, keys: keys.keys.filter((k) => k.credential_id !== credentialId),
        removed: [...keys.removed, { credential_id: credentialId, at: 0 }] }
      return Promise.resolve(keys)
    },
  }
}

