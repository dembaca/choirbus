// What the record's copy of a permission prompt's direct message holds (RT-6.43 step 15, #1680). Once a prompt
// is over, the console has nothing else of it: the bridge has overwritten the call and the description. The copy
// is Markdown in one fixed form, the host's own (`permission.prompt`), cut to 500 characters. It is read by that
// form alone; a text that differs in anything is no copy, and the page shows it as plain text, as before. A `Bash`
// command stands by itself since 0.134.0 (promptCommand.ts, #1804); the blocks below are the older form, which
// today's host still writes for every other tool and where it shows a `Bash` call as JSON.
import type { PermissionPrompt } from "../api/types"
import { drawable, parseCall, textAt, type Call } from "../trust/promptCall"
import { block, ended, HOW, NOTHING, startsHow, widthNote, type Block } from "./promptBlock"
import { commandCopy, LABELLED } from "./promptCommand"

/** What is shown of a prompt. `raw`: the call's text; `call`: the same as arguments, null where it can only be
 * shown as text; `cut`: the copy ended before the call did. */
export interface Shown { tool: string | null; call: Call | null; raw: string; description: string; cut: boolean }

const HEAD = /^\S{1,8} \*\*Permission for `([A-Za-z0-9_.:-]{1,128})`\?\*\* · id `([a-km-z]{5})`$/u
const COMMAND = /^\{"command": ("(?:[^"\\\u0000-\u001f]|\\(?:["\\bfnrt]|u[0-9a-f]{4}))+)/

/** The call's block without the host's line of `widthNote`, which a `Bash` call may have under it (0.134.0). */
function unnoted(call: Block): Block {
  const note = call.whole ? widthNote(call.text) : ""
  const found = note !== "" && `${call.rest}\n`.startsWith(`${note}\n`)
  return found ? { ...call, rest: call.rest.slice(note.length + 1) } : call
}

/** The two blocks under the head: the description, then the call. */
function bothBlocks(tool: string, text: string, cut: boolean): [Block, Block] | null {
  const said = block(text)
  if (said === null) return null
  const found = block(said.rest)
  const call = found && tool === "Bash" ? unnoted(found) : found
  if (cut) return [said, call ?? NOTHING]
  return call !== null && ended(call) ? [said, call] : null
}

/** Whether the first block of a cut copy is the call: the line on how to answer follows it, or it was cut in a
 * text that starts as a call does. An older host's help text may start so too; it is shown as text only. */
const isCall = (first: Block): boolean => first.whole ? startsHow(first.rest) : first.text.startsWith("{\"")

/** The blocks of an MCP server's tool: the call alone, and from a host before 0.133.0 the tool's help text above
 * it. A copy cut right after its first block does not tell which of the two that is: null. */
function serverBlocks(text: string, cut: boolean): [Block, Block] | null {
  const first = block(text)
  if (first === null || (cut && first.whole && first.rest === "")) return null
  return (cut ? isCall(first) : ended(first)) ? [NOTHING, first] : bothBlocks("", text, cut)
}

const blocks = (tool: string, text: string, cut: boolean): [Block, Block] | null =>
  tool.startsWith("mcp__") ? serverBlocks(text, cut) : bothBlocks(tool, text, cut)

/** A command as far as the cut copy holds it. */
function commandStart(tool: string, text: string): Call | null {
  const found = tool === "Bash" ? COMMAND.exec(text) : null
  if (found === null) return null
  return { kind: "object", pairs: [["command", { kind: "text", text: JSON.parse(found[1] + "\"") as string }]] }
}

/** A `Bash` call holds the agent's words too; where they are the description's, they are shown once. */
function withoutWords(call: Call, tool: string, description: string): Call {
  const rest = call.pairs.filter((_, at) => textAt(call, at, "description") !== description)
  return tool === "Bash" && rest.length > 0 ? { kind: "object", pairs: rest } : call
}

function argumentsOf(tool: string, call: Block, description: string): Call | null {
  const read = call.whole ? parseCall(call.text, " ") : commandStart(tool, call.text)
  return read !== null && drawable(read) ? withoutWords(read, tool, description) : null
}

/** The prompt as the record's copy tells it, null when the copy is not in the host's form or names another id.
 * The zero-width space is the bridge's, which defuses a mention with it. */
export function recordOf(p: Pick<PermissionPrompt, "id" | "text" | "cut">): Shown | null {
  const text = p.text.replaceAll("\u200b", "")
  const line = text.indexOf("\n")
  const head = HEAD.exec(text.slice(0, Math.max(line, 0)))
  if (head?.[2] !== p.id) return null
  const [tool, body] = [head[1]!, text.slice(line + 1)]
  if (tool === "Bash" && LABELLED.test(body)) return commandCopy(body, p.cut)
  const two = blocks(tool, body, p.cut)
  if (two === null) return null
  const [said, call] = two
  return { tool, call: argumentsOf(tool, call, said.text), raw: call.text, description: said.text, cut: !call.whole }
}

/** The tool of a prompt, null where neither the row nor the record's copy names it. */
export const toolOf = (p: PermissionPrompt, shown: Shown | null): string | null => shown?.tool ?? p.tool

/** What the page shows of a prompt: the two texts as the host sent them where the row has them, else the
 * record's copy, else null. */
export function shownOf(p: PermissionPrompt): Shown | null {
  if (p.call === null || p.description === null) {
    const copy = recordOf(p)
    return copy && { ...copy, tool: p.tool ?? copy.tool }
  }
  const call = parseCall(p.call)
  return { tool: p.tool, call: call !== null && drawable(call) ? call : null, raw: p.call, description: p.description,
           cut: false }
}
