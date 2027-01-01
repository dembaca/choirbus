import { useCallback, useEffect, useState, type ReactNode } from "react"
import { X } from "lucide-react"
import type { AgentCard, ConsoleApi, HomesAnswer, JoinEntry, Operator } from "../api/types"
import "./AddAgent.css"

export const DOCS_JOIN = "https://github.com/dembaca/choirbus/blob/main/docs/join.md"
export const NO_HOME_TEXT = "No home to add agents to yet: make one on the Manage page."
export const ENV_TEXT = "Run it in the terminal you start the agent from, or put it into the project's .envrc "
  + "(this project only) or ~/.zshrc (every project of yours on this machine). Not a secret: it names this "
  + "console, the home and you, and grants nothing."
export const CHECK_TEXT = "To have it checked, set the two commented lines too: the fingerprint from your operator "
  + "(never from this page), your pin from \"Your Passkeys\". Where the agent cannot change them: Claude Code in "
  + "managed settings, others in corral's fixed environment."

export const BOTH_TEXT = "Set both: here the login's link and code reach you through the model, so the URL's ?owner= "
  + "alone does not count, and without CB_RESPONSIBLE_HUMAN the session stays off the bus."

export type TabId = "claude" | "opencode" | "pi" | "vibe" | "mcp" | "cloud"
const TABS: [TabId, string][] = [["claude", "Claude Code"], ["opencode", "OpenCode"], ["pi", "pi"],
  ["vibe", "Vibe"], ["mcp", "Cursor, Codex"], ["cloud", "Cloud agent"]]

/** The tabs whose harness shows the login's link and code to the person outside the model, so the
 * join URL's `?owner=` names the owner alone; OpenCode and pi only with a UI (NO_UI). The host
 * decides: `keeps_code_out` in mcp/src/choirbus/hostjoin.py (RT-6.51 step 5). */
const URL_ALONE: ReadonlySet<TabId> = new Set<TabId>(["claude", "opencode", "pi"])

/** One place to add agents to: the default home (key ""), an own home, or a home of another
 * person that this one is a member of (`owner`: that person's name, where the answer has it). */
export interface Choice { key: string; label: string; owner?: string; channel: string | null; entry: JoinEntry }

/** Each own home, then each home the person is a member of, those that are not retired. */
function liveHomes(homes: HomesAnswer): { name: string; owner?: string }[] {
  const own = homes.owned.filter((h) => !h.retired).map((h) => ({ name: h.name }))
  const theirs = (homes.member ?? []).filter((h) => h.state !== "retired")
    .map((h) => ({ name: h.name, owner: homes.names[h.owner] }))
  return [...own, ...theirs]
}

/** The default home when the console has one, then each own home and then each home the person is
 * a member of, those that are not retired and have a join (RT-6.50 step 11). */
export function homeChoices(me: Operator, homes: HomesAnswer | null): Choice[] {
  const out: Choice[] = []
  if (me.join) out.push({ key: "", label: "the default home", channel: null, entry: me.join })
  if (homes === null) return out
  for (const { name, owner } of liveHomes(homes)) {
    const entry = homes.join[name]
    if (entry) out.push({ key: name, label: name, owner, channel: name, entry })
  }
  return out
}

const bare = (name: string) => name.replace(/^~/, "")

/** A value in single quotes for a POSIX shell: a quote inside closes, escapes and reopens. */
export const shellQuote = (v: string) => `'${v.replace(/'/g, "'\\''")}'`

/** The `export` lines of a join (ADR-038 point 1): the console's own, or built from its URL and owner. */
export function envLines(entry: JoinEntry, owner: string): string[] {
  if (entry.commands.length > 0 && entry.commands[0].startsWith("export CB_JOIN_URL=")) return entry.commands
  return [`export CB_JOIN_URL=${shellQuote(entry.url)}`, `export CB_RESPONSIBLE_HUMAN=${shellQuote(owner)}`]
}

/** The lines one harness needs: the join URL alone where its `?owner=` counts, else the owner's line too. */
export function linesFor(tab: TabId, entry: JoinEntry, owner: string): string[] {
  const lines = envLines(entry, owner)
  if (!URL_ALONE.has(tab) || !/[?&]owner=/.test(entry.url)) return lines
  return lines.filter((l) => !l.startsWith("export CB_RESPONSIBLE_HUMAN="))
}

/** Step 2's block for a terminal: the join and, commented, the two values that check it. */
export function joinBlock(tab: TabId, entry: JoinEntry, owner: string): string {
  return [...linesFor(tab, entry, owner),
    "# export CB_SETTINGS_FINGERPRINT='<from your operator>'",
    "# export CB_OWNER_PIN='<the cbpin1-… line of \"Your Passkeys\">'"].join("\n")
}

/** Both values for a cloud agent's settings or an MCP server's `env`: NAME=value, no export. */
export function cloudBlock(entry: JoinEntry, owner: string): string {
  return envLines(entry, owner).map((l) => l.replace(/^export /, "").replace(/='(.*)'$/, "=$1")).join("\n")
}

export type Waiting = { live: false } | { live: true; agent: string | null }

/** Whether a new agent of this person is in the chosen home: a card not present when the drawer
 * opened or the home changed, of `me`, not offline, in that home's channel. */
export function waitingFor(cards: AgentCard[] | undefined, me: string, choice: Choice, seen: ReadonlySet<string>): Waiting {
  if (cards === undefined || choice.channel === null) return { live: false }
  const hit = cards.find((c) => !seen.has(c.name) && c.for === me && c.state !== "offline"
    && bare(c.home) === choice.channel)
  return { live: true, agent: hit ? hit.displayName : null }
}

/** Copy to the clipboard; `done` after success. Without a clipboard the text stays selectable. */
export function copyText(text: string, done: () => void): void {
  try {
    void navigator.clipboard.writeText(text).then(done, () => {})
  } catch { /* no clipboard here */ }
}

function Copyable({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="addagent__row">
      <pre className="addagent__code"><code>{text}</code></pre>
      <button type="button" aria-label={label} onClick={() => { copyText(text, () => { setCopied(true) }) }}>
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  )
}

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <li className="addagent__step" aria-label={`Step ${n}`}>
      <h4>{n}. {title}</h4>
      {children}
    </li>
  )
}

const note = (text: ReactNode) => <p className="addagent__note">{text}</p>
const noV = (release: string | null | undefined) => release ? release.replace(/^v/, "") : null

const at = (v: string | null) => v ? `@${v}` : ""

/** Claude Code installs from this console's marketplace by its name, else the repository's as choirbus. */
function claudeInstall(me: Operator): string {
  const mp = me.join?.marketplace
  const name = mp ? me.join?.marketplace_name || "choirbus" : "choirbus"
  return `claude plugin marketplace add ${mp || "dembaca/choirbus"} && claude plugin install choirbus@${name}`
}

/** The tabs whose steps run in a terminal with a plugin install of their own (`vibe` has its own steps). */
type TerminalTab = "claude" | "opencode" | "pi"

/** Step 1's command for a terminal, per harness (the pinned release's version where there is one). */
const INSTALL: Record<TerminalTab, (me: Operator, v: string | null) => string> = {
  claude: (me) => claudeInstall(me),
  opencode: (_me, v) => `opencode plugin add @choirbus/opencode${at(v)}`,
  pi: (_me, v) => `npm install --prefix ~/.pi/agent/choirbus @choirbus/pi${at(v)} && \\\n`
    + "  ln -s ~/.pi/agent/choirbus/node_modules/@choirbus/pi/choirbus.ts ~/.pi/agent/extensions/choirbus.ts",
}

/** Step 1's command for a terminal, per harness. */
export function installCommand(tab: TerminalTab, me: Operator): string {
  return INSTALL[tab](me, noV(me.join?.release))
}

/** Where OpenCode and pi have no UI that shows the login: the cases `keeps_code_out` names. */
const NO_UI: Partial<Record<TabId, ReactNode>> = {
  opencode: <>without OpenCode&apos;s terminal UI (<code>opencode run</code>, the desktop app, a cloud session)</>,
  pi: <>without pi&apos;s UI (print or RPC mode, a cloud session)</>,
}

/** OpenCode's and pi's sentence for the case without a UI, with the second line filled in. */
function noUiNote(tab: TabId, owner: string): ReactNode {
  const where = NO_UI[tab]
  return where && note(<>Both lines are needed {where}: add <code>export CB_RESPONSIBLE_HUMAN={shellQuote(owner)}</code>.
    There the login&apos;s link and code reach you through the model, and with the URL alone the session stays off the bus.</>)
}

const START: Record<TerminalTab, [string, string]> = {
  claude: ["claude", "/choirbus:join"], opencode: ["opencode", "/choirbus-join"], pi: ["pi", "/choirbus-join"],
}

const ADAPTERS = "https://github.com/dembaca/choirbus/blob/main/adapters"
const adapter = (page: string, label: string) => <a href={`${ADAPTERS}/${page}.md`} target="_blank" rel="noreferrer">{label}</a>

/** Vibe: no MCP server block; a plugin installed into the project, from a checkout of the release (#532). */
const REPO = "https://github.com/dembaca/choirbus"
export const VIBE_CHECKOUT = "/ABS/PATH/choirbus-vibe"
export const VIBE_PROJECT = "/ABS/PATH/project"

/** Step 1: the release's checkout outside the project, from which the plugin's server runs (#1905). */
export function vibeClone(me: Operator): string {
  const v = noV(me.join?.release)
  return `git clone${v ? ` --branch v${v}` : ""} ${REPO} ${VIBE_CHECKOUT}`
}

/** Step 2: the settings the installer reads — the home, the join's URL and, where the URL
 *  names no owner, the person; with an owner in the URL the installer asks for it itself (#1904). */
export function vibeSettings(entry: JoinEntry, owner: string, home: string): string {
  const lines = envLines(entry, owner)
  const kept = /[?&]owner=/.test(entry.url)
    ? lines.filter((l) => !l.startsWith("export CB_RESPONSIBLE_HUMAN="))
    : lines
  const named = kept.some((l) => l.startsWith("export CB_AGENT_HOMES="))
  return [...(named ? [] : [`export CB_AGENT_HOMES=${shellQuote(home)}`]), ...kept].join("\n")
}

/** Step 3: the install into the project, run from the checkout (vibe/README.md, "Install, from a release"). */
export const VIBE_INSTALL = `cd ${VIBE_CHECKOUT} && scripts/vibe-plugin-install.sh --checkout "$PWD" --workspace ${VIBE_PROJECT}`

/** Step 4: a session in the project itself, where Vibe reads the project's `.vibe/plugins` once trusted. */
export const VIBE_START = `cd ${VIBE_PROJECT} && vibe`

/** Vibe: the checkout, its settings, the install into the project, then the session. */
function VibeSteps({ me, entry, home }: { me: Operator; entry: JoinEntry; home?: string }) {
  return (
    <ol className="addagent__steps">
      <Step n={1} title="Get a checkout of the release, outside the project">
        <Copyable label="Copy the clone" text={vibeClone(me)} />
      </Step>
      <Step n={2} title="Set the join">
        <Copyable label="Copy the join" text={vibeSettings(entry, me.username, home ?? "<home>")} />
      </Step>
      <Step n={3} title="Install into the project (once per project)">
        <Copyable label="Copy the install" text={VIBE_INSTALL} />
        {note("The installer asks 'This join goes to <console> and names <owner> as the owner of the agents in <folder>. Is that you? [y/N]' — answer y; it writes CB_RESPONSIBLE_HUMAN itself from the URL's ?owner=. Without a terminal it stops and names the variable (#1904).")}
      </Step>
      <Step n={4} title="Start vibe in the project, choose Trust folder and send a first message. If a login waits, type /choirbus-join">
        <Copyable label="Copy vibe" text={VIBE_START} />
        {note(<>The rest: {adapter("vibe", "Vibe")}</>)}
      </Step>
    </ol>
  )
}

/** Both values as NAME=value, why both are needed, and the two that check the join. */
function BothValues({ me, entry }: { me: Operator; entry: JoinEntry }) {
  return (
    <>
      <Copyable label="Copy the environment settings" text={cloudBlock(entry, me.username)} />
      {note(BOTH_TEXT)}
      {note("To have it checked, add CB_SETTINGS_FINGERPRINT (from your operator) and CB_OWNER_PIN "
        + "(the cbpin1-… line on the Manage page, under \"Your Passkeys\").")}
    </>
  )
}

/** A cloud agent: both values in its environment settings, then the join. */
function CloudSteps({ me, entry }: { me: Operator; entry: JoinEntry }) {
  return (
    <ol className="addagent__steps">
      <Step n={1} title="Set these in the agent's environment settings (yours, not the agent's)">
        <BothValues me={me} entry={entry} />
      </Step>
      <Step n={2} title="Start the agent and type /choirbus:join">
        {note("It shows the login's link and code: open the link, enter the code, approve.")}
      </Step>
    </ol>
  )
}

/** Cursor and Codex: no plugin and no command; the MCP server's block carries the values. */
function McpSteps({ me, entry }: { me: Operator; entry: JoinEntry }) {
  return (
    <ol className="addagent__steps">
      <Step n={1} title="Add the MCP server (once per machine)">
        {note(<>Its block is on the page of your harness: {adapter("cursor", "Cursor")} or {adapter("codex", "Codex")}.
          {" "}Neither is yet tested end to end.</>)}
      </Step>
      <Step n={2} title="Set these in the env of that block">
        <BothValues me={me} entry={entry} />
        {note("Write them in the block's own form (JSON or TOML), in your global configuration, never in a file "
          + "of the project: an agent can write that.")}
      </Step>
      <Step n={3} title="Start the agent in the project and ask it for the bus login">
        {note("It shows the login's link and code: open the link, enter the code, approve. Approve only a login you just started.")}
      </Step>
    </ol>
  )
}

/** The steps of one harness's tab: install, set the join, start. */
export function TabBody({ tab, me, entry, home }: { tab: TabId; me: Operator; entry: JoinEntry; home?: string }) {
  if (tab === "cloud") return <CloudSteps me={me} entry={entry} />
  if (tab === "mcp") return <McpSteps me={me} entry={entry} />
  if (tab === "vibe") return <VibeSteps me={me} entry={entry} home={home} />
  const [cmd, join] = START[tab]
  return (
    <ol className="addagent__steps">
      <Step n={1} title="Install the plugin (once per machine)">
        <Copyable label="Copy the install command" text={installCommand(tab, me)} />
      </Step>
      <Step n={2} title="Set the join">
        <Copyable label="Copy the join" text={joinBlock(tab, entry, me.username)} />
        {noUiNote(tab, me.username)}
        {note(ENV_TEXT)}
        {note(<>{CHECK_TEXT} <a href={`${DOCS_JOIN}#checked-values`} target="_blank" rel="noreferrer">Checked values</a></>)}
      </Step>
      <Step n={3} title={`Start ${cmd} in the project and type ${join}`}>
        <Copyable label={`Copy ${cmd}`} text={cmd} />
        {note("It shows the login's link and code: open the link, enter the code, approve.")}
      </Step>
    </ol>
  )
}

/** The line under the steps: green once a new agent of this person is in the home. */
export function WaitingLine({ label, waiting }: { label: string; waiting: Waiting }) {
  if (!waiting.live) {
    return <p className="addagent__waiting">Waiting for your agent in {label} — once it says HELLO it shows on the Agents page.</p>
  }
  if (waiting.agent !== null) {
    return <p className="addagent__waiting addagent__waiting--ok" role="status">Your agent {waiting.agent} is here.</p>
  }
  return <p className="addagent__waiting" role="status">Waiting for your agent in {label} — this turns green when it says HELLO.</p>
}

function Where({ choices, choice, onHome }: { choices: Choice[]; choice: Choice; onHome: (key: string) => void }) {
  return (
    <label className="addagent__where">Home
      <select value={choice.key} onChange={(e) => { onHome(e.target.value) }}>
        {choices.map((c) => <option key={c.key} value={c.key}>{c.owner ? `${c.label} (owner ${c.owner})` : c.label}</option>)}
      </select>
    </label>
  )
}

function TabBar({ tab, onTab }: { tab: TabId; onTab: (t: TabId) => void }) {
  return (
    <div role="tablist" aria-label="Harness" className="addagent__tabs">
      {TABS.map(([id, label]) => (
        <button key={id} type="button" role="tab" aria-selected={tab === id}
          className={tab === id ? "addagent__tab addagent__tab--on" : "addagent__tab"}
          onClick={() => { onTab(id) }}>{label}</button>
      ))}
    </div>
  )
}

/** The names of the cards present now: what does not count as the agent that just came. */
const namesOf = (cards?: AgentCard[]) => new Set((cards ?? []).map((c) => c.name))

function Body({ me, choices, cards, home }: { me: Operator; choices: Choice[]; cards?: AgentCard[]; home?: string }) {
  const [key, setKey] = useState(home ?? "")
  const [tab, setTab] = useState<TabId>("claude")
  const [seen, setSeen] = useState(() => namesOf(cards))
  const choice = choices.find((c) => c.key === key) ?? choices[0]
  const pick = (k: string) => { setKey(k); setSeen(namesOf(cards)) }
  return (
    <>
      <Where choices={choices} choice={choice} onHome={pick} />
      <TabBar tab={tab} onTab={setTab} />
      <TabBody tab={tab} me={me} entry={choice.entry} home={choice.channel ?? undefined} />
      <WaitingLine label={choice.label} waiting={waitingFor(cards, me.username, choice, seen)} />
      <p><a href={DOCS_JOIN} target="_blank" rel="noreferrer">More on joining →</a></p>
    </>
  )
}

/** "Add an agent": a drawer from the right. `home`: the preselected home ("" = the default). */
export const HOMES_FAILED_TEXT = "Your homes could not be read just now: only the default home is listed. "
  + "Close and open this again in a while."

export function AddAgent({ me, homes, cards, home, homesFailed = false, onClose }: {
  me: Operator
  homes: HomesAnswer | null
  cards?: AgentCard[]
  home?: string
  /** `GET /v1/homes` failed: say so instead of listing the default home alone in silence. */
  homesFailed?: boolean
  onClose: () => void
}) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose() }
    window.addEventListener("keydown", key)
    return () => { window.removeEventListener("keydown", key) }
  }, [onClose])
  const choices = homeChoices(me, homes)
  return (
    <aside className="drawer addagent" role="dialog" aria-label="Add an agent">
      <div className="addagent__head">
        <h1>Add an agent</h1>
        <button type="button" className="detail__close" aria-label="Close" title="Close (Esc)" onClick={onClose}>
          <X size={16} aria-hidden="true" />
        </button>
      </div>
      <p className="addagent__lede">Choose the home and your harness, then follow the steps.</p>
      {homesFailed && <p className="addagent__note" role="status">{HOMES_FAILED_TEXT}</p>}
      {choices.length === 0
        ? <p>{NO_HOME_TEXT}</p>
        : <Body key={homes === null ? "none" : "homes"} me={me} choices={choices} cards={cards} home={home} />}
    </aside>
  )
}


/** The drawer's state for the App: which home it opened with ("" = the default; null: closed) and
 * the person's homes, read once each time it opens (null while loading or unreadable). */
export function useAddAgent(api: ConsoleApi) {
  const [home, setHome] = useState<string | null>(null)
  const [homes, setHomes] = useState<HomesAnswer | null>(null)
  const [failed, setFailed] = useState(false)
  const open = home !== null
  useEffect(() => {
    if (!open) return
    let gone = false
    setHomes(null)
    setFailed(false)
    api.homes().then((h) => { if (!gone) setHomes(h) }, () => { if (!gone) setFailed(true) })
    return () => { gone = true }
  }, [api, open])
  const openAt = useCallback((h: string) => { setHome(h) }, [])
  const close = useCallback(() => { setHome(null) }, [])
  return { home, homes, failed, openAt, close }
}

/** The drawer where the App renders it: nothing while closed or before /v1/me answered. */
export function AddAgentDrawer({ state, me, cards, reads }: {
  state: ReturnType<typeof useAddAgent>
  me: Operator | null
  cards: AgentCard[]
  /** The person reads the bus's agents (an operator): only then the live "waiting" state. */
  reads: boolean
}) {
  if (state.home === null || me === null) return null
  return <AddAgent me={me} homes={state.homes} cards={reads ? cards : undefined} home={state.home}
    homesFailed={state.failed} onClose={state.close} />
}

/** The "Add agent" button of a page header; none where the page gives no way to open it. */
export function AddAgentButton({ onClick, className }: { onClick?: () => void; className?: string }) {
  if (!onClick) return null
  return <button type="button" className={className} aria-label="Add agent" onClick={onClick}>Add agent</button>
}
