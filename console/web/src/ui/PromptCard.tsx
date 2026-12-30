// One permission prompt's card on the Asks page (RT-6.43 step 15, #1680): the head and the call of an open one,
// the folded line of one that is over. The buttons and what a click comes to are PermissionPrompts.tsx's.
import { Fragment } from "react"
import type { PermissionPrompt } from "../api/types"
import { since } from "../clock"
import { Drawn } from "./Drawn"
import { CallLine, Parsed, RawFold, Says, Unparsed } from "./promptDraw"
import { toolOf, type Shown } from "./promptRecord"
import { outcomeWord } from "./promptSaid"

const Kind = () => <span className="chip">permission</span>

/** Claude Code's own tools, as letters alone. An MCP server names its tools as it likes. */
const BUILT_IN = new Set(["agent", "bash", "edit", "glob", "grep", "ls", "monitor", "multiedit", "notebookedit", "powershell", "read",
  "skill", "task", "webfetch", "websearch", "write"])
const likeBuiltIn = (name: string): boolean => !/^[a-z]/.test(name) || BUILT_IN.has(name.toLowerCase().replace(/[^a-z]/g, ""))

/** A tool of an MCP server by its own name, the whole one beside it: what follows the first `__` after the server's
 * name. The whole one alone where the short one could pass for a tool of Claude Code's, which all start with a
 * capital letter. */
function shortOf(tool: string): string {
  const own = /^mcp__.+?__(.+)$/.exec(tool)?.[1]
  return own === undefined || likeBuiltIn(own) ? tool : own
}

function Title({ tool }: { tool: string }) {
  const short = shortOf(tool)
  return (
    <span className="prompts__title">
      <strong className="prompts__tool"><Drawn text={short} /></strong>
      {short !== tool && <span className="prompts__small"><Drawn text={tool} /></span>}
    </span>
  )
}

const nameOf = (p: PermissionPrompt): string => p.name || p.agent

/** The id under which it is signed, always, and the home. */
function Where({ p, id }: { p: PermissionPrompt; id: boolean }) {
  return (<>
    {id && <span className="prompts__small"><Drawn text={p.agent} /></span>}
    {p.home && <span className="muted">in <Drawn text={p.home} /></span>}
  </>)
}

function Age({ p, nowMs }: { p: PermissionPrompt; nowMs: number }) {
  return <span className="prompts__age num muted">{since(p.asked * 1000, nowMs)}</span>
}

export const DOUBT = "answered at the terminal?"

/** The age; on a prompt that may already be answered, that question beside it. Both then stand in the line's
 * flow, so that neither covers the other however narrow the card is. */
function End({ p, nowMs }: { p: PermissionPrompt; nowMs: number }) {
  if (!p.doubt) return <Age p={p} nowMs={nowMs} />
  return (
    <span className="prompts__end">
      <span className="chip prompts__maybe">{DOUBT}</span>
      <Age p={p} nowMs={nowMs} />
    </span>
  )
}

/** The kind, the tool, the agent by its readable name with its id beside it, the home and the age. */
export function Head({ p, shown, nowMs }: { p: PermissionPrompt; shown: Shown | null; nowMs: number }) {
  const tool = toolOf(p, shown)
  return (
    <div className={p.doubt ? "prompts__head prompts__head--maybe" : "prompts__head"}>
      <Kind />
      {tool !== null && <Title tool={tool} />}
      <span className="prompts__who">
        <span className="prompts__name"><Drawn text={nameOf(p)} /></span>
        <Where p={p} id={nameOf(p) !== p.agent} />
      </span>
      <End p={p} nowMs={nowMs} />
    </div>
  )
}

/** What the prompt asks for: as arguments, else as the text it is, else the record's copy. `counted`: with the
 * number of marked characters, which stands where there is an "Allow". */
export function Body({ p, shown, counted }: { p: PermissionPrompt; shown: Shown | null; counted: boolean }) {
  if (shown === null) return <Copy p={p} />
  return (<>
    {shown.call === null ? <Unparsed shown={shown} counted={counted} />
      : <Parsed shown={shown} call={shown.call} counted={counted} />}
    {shown.cut && <CutShort />}
  </>)
}

/** The record's copy in no form the page knows. It is never signed, so its line breaks are breaks and the
 * zero-width space that defuses a mention in the DM is left out. */
function Copy({ p }: { p: PermissionPrompt }) {
  if (p.text === "") return null
  const lines = p.text.replaceAll("\u200b", "").split("\n")
  return (<>
    <pre className="prompts__text prompts__record">
      {lines.map((line, i) => <Fragment key={i}>{i > 0 && "\n"}<Drawn text={line} wrap marked={lines.length > 1} /></Fragment>)}
    </pre>
    {p.cut && <CutShort />}
  </>)
}

function CutShort() {
  return <p className="small muted" title="The whole text is in the DM">cut<span className="sr-only">: the whole text is in the DM</span></p>
}

const stateWord = (p: PermissionPrompt): string => (p.state === "closed" ? outcomeWord(p.outcome) : p.state)
const CHIP: Record<string, string> = { allowed: " chip--open", denied: " chip--danger" }

/** One that is over: one line, and the rest on demand. */
export function Over({ p, shown, nowMs }: { p: PermissionPrompt; shown: Shown | null; nowMs: number }) {
  const [state, tool] = [stateWord(p), toolOf(p, shown)]
  return (
    <details className="prompts__over">
      <summary>
        <Kind />
        <span className={"chip prompts__state" + (CHIP[state] ?? "")}>{state}</span>
        {tool !== null && <strong className="prompts__tool"><Drawn text={shortOf(tool)} /></strong>}
        <span className="prompts__line">{shown && <CallLine shown={shown} />}</span>
        <span className="prompts__name"><Drawn text={nameOf(p)} /></span>
        <Age p={p} nowMs={nowMs} />
      </summary>
      <OverMore p={p} shown={shown} tool={tool} />
    </details>
  )
}

function OverMore({ p, shown, tool }: { p: PermissionPrompt; shown: Shown | null; tool: string | null }) {
  const server = tool !== null && shortOf(tool) !== tool
  return (
    <div className="prompts__more">
      {shown && <Says shown={shown} />}
      <p className="prompts__who">
        {server && <span className="prompts__small"><Drawn text={tool} /></span>}
        <Where p={p} id />
      </p>
      {shown === null ? <Copy p={p} /> : <RawFold shown={shown} />}
      {shown?.cut && <CutShort />}
    </div>
  )
}
