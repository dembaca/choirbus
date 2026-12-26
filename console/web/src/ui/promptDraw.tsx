// A tool call drawn as its arguments (RT-6.43 step 15; ADR-022's amendment of 2026-12-23, point 11, as added to
// on 2026-12-26; #1680). A wrong drawing lets a person allow a call they did not read, so two different calls
// never look the same (promptDraw.test.tsx reads each one back from what is drawn, and holds that):
// - names stand only in the name column, and no value leaves its own;
// - a text that reads as a number, `true`, `false` or `null`, or that starts with a quote, stands in quotes;
// - an empty text, list or object is a filled mark; the same words typed are plain;
// - what has no such form (`drawable`) is not drawn here but shown as the text it is.
// Only text nodes: nothing of a call is ever markup.
import { Fragment, type ReactNode } from "react"
import { commandOf, textsOf, write, type Call, type Value } from "../trust/promptCall"
import { CALM, Calm, Drawn, marksIn, RAW } from "./Drawn"
import type { Shown } from "./promptRecord"
import "./promptDraw.css"

export const NOTE = "Line breaks arrive here as spaces. What is sent or run may be laid out differently from what you see, "
  + "and what follows a # in a command may still run."
export const NOTE_SHORT = "Line breaks show as spaces."
export const NOTE_HASH = "What follows # may still run."

/** A text that could be taken for a value of another type, or for one in quotes. */
const AMBIGUOUS = /^(?:-?[0-9][0-9.eE+-]*$|(?:true|false|null)$|")/

const quote = <span className="prompts__quote">"</span>
const none = (what: string) => <span className="prompts__none">empty {what}</span>

function TextValue({ text }: { text: string }) {
  if (text === "") return none("text")
  return AMBIGUOUS.test(text) ? <>{quote}<Calm text={text} />{quote}</> : <Calm text={text} />
}

function ValueView({ value }: { value: Value }): ReactNode {
  switch (value.kind) {
    case "text": return <TextValue text={value.text} />
    case "literal": return <span className="prompts__literal">{value.text}</span>
    case "list": return value.items.length === 0 ? none("list") : <Rows pairs={value.items.map((v, i) => [String(i + 1), v])} />
    case "object": return value.pairs.length === 0 ? none("object") : <Rows pairs={value.pairs} />
  }
}

function Rows({ pairs, more = false }: { pairs: [string, Value][]; more?: boolean }) {
  return (
    <dl className={"prompts__args" + (more ? " prompts__args--more" : "")}>
      {pairs.map(([name, value], i) => (
        <div key={i} className="prompts__arg"><dt>{name}</dt><dd><ValueView value={value} /></dd></div>
      ))}
    </dl>
  )
}

/** The whole call: a `Bash` command on a line of its own, whatever stands beside it as rows; any other call as rows. */
export function CallView({ tool, call }: { tool: string | null; call: Call }) {
  const command = commandOf(tool, call)
  if (command === null) return <Rows pairs={call.pairs} />
  return (<>
    <div className="prompts__command">{command === "" ? none("text") : <Calm text={command} />}</div>
    {call.pairs.length > 1 && <Rows pairs={call.pairs.slice(1)} more />}
  </>)
}

const oneLine = (value: Value): string => (value.kind === "text" ? value.text : write(value))

/** An answered prompt's call on one line. Nothing is decided by it any more, so no types are told apart. */
export function CallLine({ shown }: { shown: Shown }) {
  if (shown.call === null) return <Calm text={shown.raw} flat />
  const command = commandOf(shown.tool, shown.call)
  if (command !== null) return <Calm text={command} flat />
  return (<>
    {shown.call.pairs.map(([name, value], i) => (
      <Fragment key={i}>{i > 0 && " "}<span className="prompts__name-of">{name}</span> <Calm text={oneLine(value)} flat /></Fragment>
    ))}
  </>)
}

const ofServer = (tool: string | null): boolean => tool?.startsWith("mcp__") === true

/** The description under the page's own words. For a tool of an MCP server it is the tool's help text, not the
 * agent's word; a host of 0.133.0 or later sends none. What is signed is shown, whoever wrote it. */
export function Says({ shown, raw = false }: { shown: Shown; raw?: boolean }) {
  if (shown.description === "") return null
  const server = ofServer(shown.tool)
  return (
    <p className={"prompts__says" + (server ? " prompts__says--tool" : "")}>
      <span className="muted">{server ? "Tool:" : "Agent intent:"}</span>{" "}
      {raw ? <Drawn text={shown.description} /> : <Calm text={shown.description} />}
    </p>
  )
}

const characters = (n: number): string => (n === 1 ? "character" : "characters")

/** The marks of these texts, each kind with its number in its own colour: the visible characters that are
 * marked, and those shown by their number. `raw`: as `Drawn` draws them, else as `Calm` does. */
function Counts({ texts, raw = false }: { texts: string[]; raw?: boolean }) {
  const { far, code } = marksIn(texts, raw ? RAW : CALM)
  return (<>
    {far > 0 && <p className="prompts__far small">{far} {characters(far)} {raw ? "outside ASCII" : "from another character set"}</p>}
    {code > 0 && <p className="prompts__hidden small">{code} hidden {characters(code)}</p>}
  </>)
}

/** The call and the description, each mark of them counted below (`counted`). */
export function Parsed({ shown, call, counted }: { shown: Shown; call: Call; counted: boolean }) {
  return (<>
    <CallView tool={shown.tool} call={call} />
    <Says shown={shown} />
    {counted && <Counts texts={[...textsOf(call), shown.description]} />}
  </>)
}

function CallText({ raw }: { raw: string }) {
  return raw === "" ? null : <pre className="prompts__text" aria-label="Call"><Drawn text={raw} /></pre>
}

/** What cannot be drawn as arguments: the text itself, at once. */
export function Unparsed({ shown, counted }: { shown: Shown; counted: boolean }) {
  return (<>
    <CallText raw={shown.raw} />
    <Says shown={shown} raw />
    {counted && <Counts texts={[shown.raw, shown.description]} raw />}
  </>)
}

/** The original, closed at first: a second look, never the only one. `onToggle`: it moves what stands below. */
export function RawFold({ shown, onToggle }: { shown: Shown; onToggle?: () => void }) {
  return (
    <details className="prompts__raw" onToggle={onToggle}>
      <summary>Raw</summary>
      <CallText raw={shown.raw} />
      {shown.description !== "" && <pre className="prompts__text" aria-label="Description"><Drawn text={shown.description} /></pre>}
      <Counts texts={[shown.raw, shown.description]} raw />
    </details>
  )
}

/** Beside the buttons, only where it can matter: a few words to see, the whole sentence in the tooltip and for a
 * screen reader. */
export function CallNote({ shown }: { shown: Shown }) {
  const texts = shown.call === null ? [shown.raw] : textsOf(shown.call)
  const has = (sign: string) => texts.some((t) => t.includes(sign))
  const words = [has(" ") && NOTE_SHORT, has("#") && NOTE_HASH].filter((w) => w !== false)
  if (words.length === 0) return null
  return (
    <span className="prompts__note" title={NOTE}>
      <span aria-hidden="true">{words.join(" ")}</span>
      <span className="sr-only">{NOTE}</span>
    </span>
  )
}
