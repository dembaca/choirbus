import { Fragment, type ReactNode } from "react"
import { BLANK_MAX, gapped, gaps } from "./gaps"
import { marksIn, WRITTEN, WRITTEN_RAW, written } from "./Drawn"
import { Fold } from "./Fold"
import { closesFence, fenceOf } from "./markdown"
import { shellTokens } from "./shell"
import { cutter, lineStarts, words } from "./wrap"

/* The decision's wording an approval counts for (RT-6.43 step 6, ADR-015): plain text,
 * never Markdown. Only its look knows one thing, a fenced block (#1691): its body
 * stands in a monospaced box, the language name small above it instead of the fence lines,
 * bash and sh coloured (shell.ts). "Raw" below holds the whole decision as it is signed.
 * From a fence that is never closed on, the box holds the text as written, fence line and
 * all. A fence line that says more than a language name stays as written. Long white space is named
 * instead of shown (gaps.tsx). A character that is not seen
 * keeps its place in the text and is shown by its number (CSS), and no character is ever
 * replaced. */

/** A closed fenced block's lines, each with its own line break; for a fence never closed,
 * `body` is all from its line on and `open` and `close` are "". */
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
    // never closed: the rest stands in the box as written, its fence line with it
    if (end === lines.length) { out.push({ open: "", body: lines.slice(i).join(""), close: "" }); break }
    out.push({ open, body: lines.slice(i + 1, end).join(""), close: lines[end] })
    i = end
  }
  if (plain) out.push(plain)
  return out
}

/** The language names a fence line may be tidied away for. A list, not a pattern: any other
 * word after the backticks (`approved`, `DROP`) is part of what is approved. */
const LANGUAGES = "bash|sh|shell|zsh|console|sql|json|yaml|yml|toml|ini|python|py|javascript|js|typescript|ts|go|rust|diff|text|txt|html|css|xml|hcl|dockerfile|makefile"
const BARE_FENCE = new RegExp(`^ {0,3}(?:\`{3,}|~{3,})[ \\t]*(${LANGUAGES})?[ \\t]*\\r?\\n?$`)

/** The language of a fence line that says no more than that ("" for none), null for one
 * that says anything else: it stays as written. */
export function languageOf(open: string): string | null {
  const m = BARE_FENCE.exec(open)
  return m ? m[1] ?? "" : null
}

/** `boxed`: in a box, where words stay whole (wrap.tsx). */
function code(body: string, language: string | null, boxed = false, style = WRITTEN): ReactNode {
  const tokens = language === "bash" || language === "sh" ? shellTokens(body) : [{ kind: "plain", text: body }]
  const cut = cutter(tokens)
  const part = (from: number, to: number): ReactNode => cut(from, to, (t, piece, i) => t.kind === "plain"
    ? <Fragment key={i}>{written(piece, style)}</Fragment>
    : <span key={i} className={`asks__t-${t.kind}`}>{written(piece, style)}</span>)
  if (!boxed) return gapped(body, part)
  const starts = lineStarts(body)
  const marked = starts.size > 1
  // a run of blank lines that is named takes its own room: no line starts before it or within it
  for (const gap of gaps(body).filter((g) => g.lines)) {
    for (let at = gap.start; at < gap.end; at++) starts.delete(at)
  }
  return gapped(body, (from, to) => words(body, from, to, { starts, marked }, part))
}

/** A plain stretch before a box without the blank lines at its end, which stay in the text at no size: the box
 * stands right under the words. A longer run is named as white space, as everywhere (gaps.tsx). */
function beforeBox(text: string): ReactNode {
  // from the end: a pattern anchored there would try every blank line of a long run again
  let end = text.length
  while (end > 0 && " \t\r\n".includes(text[end - 1])) end--
  const at = text.indexOf("\n", end)
  const tail = at < 0 || !text.endsWith("\n") ? "" : text.slice(at + 1)
  const blank = tail.split("\n").length - 1
  if (blank === 0 || blank > BLANK_MAX) return code(text, null)
  return <>{code(text.slice(0, -tail.length), null)}<span className="asks__blank">{tail}</span></>
}

function Block({ block }: { block: CommandBlock }) {
  const language = languageOf(block.open)
  return (<>
    {language === null && code(block.open, null)}
    {language && <div className="asks__lang">{language}</div>}
    <div className="asks__cmd">{code(block.body, language, true)}</div>
    {language === null && code(block.close, null)}
  </>)
}

function Count({ n, what }: { n: number; what: string }) {
  if (n === 0) return null
  return <p className="asks__count small">{n} {n === 1 ? "character" : "characters"} {what}</p>
}

/** Whether a part is a block whose fence lines are tidied away. */
const tidiedAt = (p: string | CommandBlock | undefined): boolean => typeof p === "object" && languageOf(p.open) !== null

export function Decision({ text }: { text: string }) {
  const parts = decisionParts(text)
  // "Raw" stands where the view above is not the text itself
  const tidied = parts.some(tidiedAt)
  return (<>
    <div className="asks__text asks__decision">
      {parts.map((part, i) => typeof part === "string"
        ? <Fragment key={i}>{tidiedAt(parts[i + 1]) ? beforeBox(part) : code(part, null)}</Fragment>
        : <Block key={i} block={part} />)}
    </div>
    <Count n={marksIn([text], WRITTEN).far} what="from another character set" />
    {tidied && (
      <Fold>
        <div className="asks__text asks__rawtext">{code(text, null, false, WRITTEN_RAW)}</div>
        <Count n={[...text].filter((ch) => ch.codePointAt(0)! > 0x7f).length} what="outside ASCII" />
      </Fold>
    )}
  </>)
}
