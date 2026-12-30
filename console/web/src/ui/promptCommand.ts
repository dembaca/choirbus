// The record's copy of a `Bash` prompt whose command stands by itself (RT-6.43 step 15, #1804): under the head
// "Command:", the command as inline code or a block, then "Other arguments:" (JSON) and "Agent intent:", each a
// block, and the line on how to answer. A copy that was cut never gives a part for the whole, and no words of the
// agent's for its command: each part is known by the label and the code around it.
import { drawable, parseCall, type Call } from "../trust/promptCall"
import { block, HOW, NOTHING, past, startsHow, widthNote, type Block } from "./promptBlock"
import type { Shown } from "./promptRecord"

/** The first line under the head that is not blank is the label. */
export const LABELLED = /^\n*Command:(?:\n|$)/
const START = "\nCommand:\n\n"
const HASH_NOTE = "What follows # may still run."
const BLANK = /[\p{Default_Ignorable_Code_Point}\u2424\u2800\ufffc]/u
const VISIBLE = /^[\p{L}\p{M}\p{N}\p{P}\p{S} ]+$/u

/** The host's test of what it writes as inline code (`permission._inline`). */
const inline = (command: string): boolean => VISIBLE.test(command) && !BLANK.test(command)
  && !command.startsWith(" ") && !command.endsWith(" ") && !command.includes(" ".repeat(10))

/** The approval shows whether the whole command is in view (RT-6.13). */
const UNUSUAL = /(?! )[\t\p{Zs}]/u

/** The host's inline code (`permission._spanned`). */
function spanned(command: string): string {
  const fence = "`".repeat(Math.max(0, ...[...command.matchAll(/`+/g)].map(([run]) => run.length)) + 1)
  const pad = command.startsWith("`") || command.endsWith("`") ? " " : ""
  return `${fence}${pad}${command}${pad}${fence}`
}

/** The command of a line that is wholly the host's inline code, else null. */
function inlineOf(line: string): string | null {
  const fence = /^`+/.exec(line)?.[0].length ?? 0
  let inner = line.slice(fence, line.length - fence)
  if (/^ `|` $/.test(inner)) inner = inner.slice(1, -1)
  return fence > 0 && inner !== "" && inline(inner) && spanned(inner) === line ? inner : null
}

/** The text a block holds; of a cut one without the start of its closing fence. */
const heldIn = (part: Block): string => (part.whole ? part.text : part.text.replace(/\n`*$/, ""))

/** The command and what follows its line or block ("" or the text from the line break on). */
function fencedCommand(text: string, cut: boolean): Block | null {
  const found = block(text)
  if (found === null || (!found.whole && !cut) || UNUSUAL.test(found.text)) return null
  return found.whole && inline(found.text) ? null : found
}

/** What a cut line of inline code holds of the command: without the delimiter, its padding and what may be a start
 * of the closing one. */
function inlineStart(line: string): string {
  const [opening = "", pad = ""] = /^`*( ?)/.exec(line) ?? []
  return line.slice(opening.length).replace(pad === "" ? /`+$/ : / `*$/, "")
}

function inlineCommand(text: string, cut: boolean): Block | null {
  const end = text.indexOf("\n")
  const line = end < 0 ? text : text.slice(0, end)
  const command = inlineOf(line)
  if (command !== null) return { text: command, whole: true, rest: text.slice(line.length + 1) }
  if (!cut || end >= 0) return null
  return { text: inlineStart(line), whole: false, rest: "" }
}

const commandIn = (text: string, cut: boolean): Block | null =>
  (/^`{3,}\n/.test(text) ? fencedCommand : inlineCommand)(text, cut)

/** A labelled block at the start of a text; `NOTHING` where there is none or a cut copy ends before it, null
 * where the text is in no form of the host's. */
function section(label: string, text: string, cut: boolean): Block | null {
  const head = `${label}\n`
  if (!text.startsWith(head)) return NOTHING
  const inner = text.slice(head.length)
  if (cut && /^`*$/.test(inner)) return NOTHING
  const found = block(inner)
  return found !== null && (found.whole || cut) ? found : null
}

/** What is left of a text once a section is read. */
const after = (part: Block, text: string): string => (part === NOTHING ? text : part.rest)

/** The end of a copy: nothing, or the line on how to answer; of a cut one also a start of it or of a label. */
function atEnd(rest: string, cut: boolean): boolean {
  if (rest === "" || HOW.test(rest)) return true
  return cut && (startsHow(rest) || "Other arguments:".startsWith(rest) || "Agent intent:".startsWith(rest))
}

/** The text after the command, from the blank line on, without the host's line `width` ("" for none) and its note
 * on a `#`. */
function tailOf(rest: string, cut: boolean, width: string): string | null {
  if (rest === "") return cut || width === "" ? "" : null
  if (!rest.startsWith("\n")) return null
  const tail = width === "" ? rest.slice(1) : past(rest.slice(1), width, cut)
  if (tail === null) return null
  if (!tail.startsWith(HASH_NOTE)) return cut && HASH_NOTE.startsWith(tail) ? "" : tail
  return past(tail, HASH_NOTE, cut)
}

interface Tail { others: Block; said: Block; how: boolean }

function tailParts(rest: string, cut: boolean, width: string): Tail | null {
  const tail = tailOf(rest, cut, width)
  if (tail === null) return null
  const others = section("Other arguments:", tail, cut)
  if (others === null) return null
  const said = section("Agent intent:", after(others, tail), cut)
  if (said === null) return null
  const left = after(said, after(others, tail))
  return atEnd(left, cut) ? { others, said, how: left !== "" && startsHow(left) } : null
}

/** The other arguments as the pairs beside the command: none where the block is not whole or cannot be drawn;
 * null: what the host never writes there. */
function othersOf(others: Block): Call["pairs"] | null | "text" {
  if (!others.whole) return []
  const read = parseCall(others.text, " ")
  if (read === null) return "text"
  return read.pairs.some(([name]) => name === "command") ? null : read.pairs
}

function callOf(command: string, pairs: Call["pairs"]): Call | null {
  const call: Call = { kind: "object", pairs: [["command", { kind: "text", text: command }], ...pairs] }
  return drawable(call) ? call : null
}

/** Whether the copy holds the whole call and the whole description. */
function complete(command: Block, { others, said, how }: Tail, cut: boolean): boolean {
  if (!command.whole || (others !== NOTHING && !others.whole)) return false
  return !cut || said.whole || (how && said === NOTHING)
}

/** The prompt as a copy in this form tells it, `text` being what stands under the head; null: in none. */
export function commandCopy(text: string, cut: boolean): Shown | null {
  if (!text.startsWith(START)) return null
  const body = text.slice(START.length)
  const command = commandIn(body, cut)
  const fenced = command?.whole === true && /^`{3,}\n/.test(body)
  const tail = command && tailParts(command.rest, cut, fenced ? widthNote(command.text) : "")
  if (command === null || tail === null || heldIn(command) === "") return null
  const pairs = othersOf(tail.others)
  if (pairs === null) return null
  const held = heldIn(command)
  const raw = tail.others === NOTHING ? held : `${held}\nOther arguments:\n${heldIn(tail.others)}`
  return { tool: "Bash", call: pairs === "text" ? null : callOf(held, pairs), raw,
           description: heldIn(tail.said), cut: !complete(command, tail, cut) }
}
