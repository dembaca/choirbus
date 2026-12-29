// The code blocks of a permission prompt's direct message and its line on how to answer, as the host writes them
// (`permission.prompt`), for the two forms the record's copy is read in (promptRecord.ts, promptCommand.ts).

export const HOW = /^(?:Reply `yes |To deny it, reply `no )[^\n]*$/

export interface Block { text: string; whole: boolean; rest: string }
export const NOTHING: Block = { text: "", whole: false, rest: "" }

/** The host's fence is one backtick longer than any run inside, and at least three. */
const fenceOf = (text: string): number => Math.max(3, ...[...text.matchAll(/`+/g)].map(([run]) => run.length + 1))

/** The code block a text starts with, and what follows it; null: none in the host's form. */
export function block(text: string): Block | null {
  const fence = /^(`{3,})\n/.exec(text)?.[1]
  if (fence === undefined) return null
  const inner = text.slice(fence.length + 1)
  const at = `${inner}\n`.indexOf(`\n${fence}\n`)
  if (at < 0) return { text: inner, whole: false, rest: "" }
  const held = inner.slice(0, at)
  return fenceOf(held) === fence.length ? { text: held, whole: true, rest: inner.slice(at + fence.length + 2) } : null
}

export const ended = (last: Block): boolean => last.whole && (last.rest === "" || HOW.test(last.rest))

const HOW_STARTS = ["Reply `yes ", "To deny it, reply `no "]
export const startsHow = (rest: string): boolean => HOW_STARTS.some((how) => how.startsWith(rest.slice(0, how.length)))
