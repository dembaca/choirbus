import { Fragment, type ReactNode } from "react"
import { closesFence, fenceOf } from "./markdown"

/* The decision's wording an approval counts for (RT-6.43 step 6, ADR-015): plain text,
 * never Markdown. Only its look knows one thing, a fenced block (#1691): that stretch of
 * the text stands in a monospaced box, its fence lines small and muted. Nothing is added,
 * dropped or changed: the element's text is the decision, character for character. */

/** A fenced block's lines, each with its own line break; `close` is "" for a fence
 * that is never closed, whose box runs to the end. */
export interface CommandBlock { open: string; body: string; close: string }

/** The decision cut into plain stretches and fenced blocks, which joined in order are
 * the decision again. A fence is what the card's Markdown takes for one (markdown.tsx). */
export function decisionParts(text: string): (string | CommandBlock)[] {
  const lines = text.split(/(?<=\n)/)
  const out: (string | CommandBlock)[] = []
  let plain = ""
  for (let i = 0; i < lines.length; i++) {
    const open = lines[i]
    const fence = fenceOf(open)
    if (!fence) { plain += open; continue }
    let end = i + 1
    while (end < lines.length && !closesFence(lines[end], fence)) end++
    if (plain) out.push(plain)
    plain = ""
    out.push({ open, body: lines.slice(i + 1, end).join(""), close: lines[end] ?? "" })
    i = end
  }
  if (plain) out.push(plain)
  return out
}

/** A fence line is drawn small and muted only while it says nothing but a language name:
 * words after the backticks are part of what is approved and keep the text's size. */
const BARE_FENCE = /^\s*(`{3,}|~{3,})\s*[\w+-]{0,20}\s*$/

function fenceLine(line: string): ReactNode {
  return BARE_FENCE.test(line) ? <span className="asks__fence">{line}</span> : line
}

export function Decision({ text }: { text: string }) {
  return (
    <div className="asks__text asks__decision">
      {decisionParts(text).map((part, i) => typeof part === "string"
        ? <Fragment key={i}>{part}</Fragment>
        : <div key={i} className="asks__cmd">{fenceLine(part.open)}{part.body}{part.close && fenceLine(part.close)}</div>)}
    </div>
  )
}
