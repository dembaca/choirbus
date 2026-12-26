// What the record's copy of a permission prompt's direct message holds (RT-6.43 step 15, #1680). Once a prompt
// is over, the console has nothing else of it: the bridge has overwritten the call and the description. The copy
// is Markdown in one fixed form, the host's own (`permission.prompt`), cut to 500 characters. It is read by that
// form alone; a text that differs in anything is no copy, and the page shows it as plain text, as before.
import type { PermissionPrompt } from "../api/types"
import { drawable, parseCall, textAt, type Call } from "../trust/promptCall"

/** What is shown of a prompt. `raw`: the call's text; `call`: the same as arguments, null where it can only be
 * shown as text; `cut`: the copy ended before the call did. */
export interface Shown { tool: string | null; call: Call | null; raw: string; description: string; cut: boolean }

const HEAD = /^\S{1,8} \*\*Permission for `([A-Za-z0-9_.:-]{1,128})`\?\*\* · id `([a-km-z]{5})`$/u
const HOW = /^(?:Reply `yes |To deny it, reply `no )[^\n]*$/
const COMMAND = /^\{"command": ("(?:[^"\\\u0000-\u001f]|\\(?:["\\bfnrt]|u[0-9a-f]{4}))+)/

interface Block { text: string; whole: boolean; rest: string }
const NOTHING: Block = { text: "", whole: false, rest: "" }

/** The host's fence is one backtick longer than any run inside, and at least three. */
const fenceOf = (text: string): number => Math.max(3, ...[...text.matchAll(/`+/g)].map(([run]) => run.length + 1))

/** The code block a text starts with, and what follows it; null: none in the host's form. */
function block(text: string): Block | null {
  const fence = /^(`{3,})\n/.exec(text)?.[1]
  if (fence === undefined) return null
  const inner = text.slice(fence.length + 1)
  const at = `${inner}\n`.indexOf(`\n${fence}\n`)
  if (at < 0) return { text: inner, whole: false, rest: "" }
  const held = inner.slice(0, at)
  return fenceOf(held) === fence.length ? { text: held, whole: true, rest: inner.slice(at + fence.length + 2) } : null
}

/** The two blocks under the head: the description, then the call. */
function bothBlocks(text: string, cut: boolean): [Block, Block] | null {
  const said = block(text)
  if (said === null) return null
  const call = block(said.rest)
  if (cut) return [said, call ?? NOTHING]
  return call !== null && ended(call) ? [said, call] : null
}

const ended = (last: Block): boolean => last.whole && (last.rest === "" || HOW.test(last.rest))

const HOW_STARTS = ["Reply `yes ", "To deny it, reply `no "]
const startsHow = (rest: string): boolean => HOW_STARTS.some((how) => how.startsWith(rest.slice(0, how.length)))

/** Whether the first block of a cut copy is the call: the line on how to answer follows it, or it was cut in a
 * text that starts as a call does. An older host's help text may start so too; it is shown as text only. */
const isCall = (first: Block): boolean => first.whole ? startsHow(first.rest) : first.text.startsWith("{\"")

/** The blocks of an MCP server's tool: the call alone, and from a host before 0.133.0 the tool's help text above
 * it. A copy cut right after its first block does not tell which of the two that is: null. */
function serverBlocks(text: string, cut: boolean): [Block, Block] | null {
  const first = block(text)
  if (first === null || (cut && first.whole && first.rest === "")) return null
  return (cut ? isCall(first) : ended(first)) ? [NOTHING, first] : bothBlocks(text, cut)
}

const blocks = (tool: string, text: string, cut: boolean): [Block, Block] | null =>
  tool.startsWith("mcp__") ? serverBlocks(text, cut) : bothBlocks(text, cut)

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
  const two = blocks(head[1]!, text.slice(line + 1), p.cut)
  if (two === null) return null
  const [tool, [said, call]] = [head[1]!, two]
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
