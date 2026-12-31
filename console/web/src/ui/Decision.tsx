import { Fragment, type ReactNode } from "react"
import { BLANK_MAX, gapped, gaps } from "./gaps"
import { marksIn, WRITTEN, WRITTEN_RAW, written } from "./Drawn"
import { Fold } from "./Fold"
import { closesFence, fenceOf, PostRef } from "./markdown"
import type { PostRefs } from "./postRefs"
import { NATS_POST_ID } from "../api/types"
import { shellTokens } from "./shell"
import { boxLines, cutter, words } from "./wrap"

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
  const lines = boxLines(body, gaps(body))
  return gapped(body, (from, to) => words(body, from, to, lines, part))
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

/** A plain stretch of the decision, with the ids it names as links (#1624)
 * when the refs name them: the decision itself stays plain, never Markdown —
 * and its wording is what is approved (ADR-015), so an id stays word for word
 * and is itself the link, never replaced by a name or a time. */
function plainPart(text: string, before: boolean, refs: PostRefs | null): ReactNode {
  const plain = (t: string, last: boolean): ReactNode => (last && before ? beforeBox(t) : code(t, null))
  if (refs === null) return plain(text, true)
  const out: ReactNode[] = []
  const ids = new RegExp(NATS_POST_ID.source.slice(1, -1), "g")
  let at = 0
  let m: RegExpExecArray | null
  while ((m = ids.exec(text)) !== null) {
    if (m.index > at) out.push(<Fragment key={out.length}>{plain(text.slice(at, m.index), false)}</Fragment>)
    out.push(<Fragment key={out.length}><PostRef id={m[0]} refs={refs} asWritten /></Fragment>)
    at = m.index + m[0].length
  }
  if (out.length === 0) return plain(text, true)      // no id named: the decision stays as it was
  if (at < text.length) out.push(<Fragment key={out.length}>{plain(text.slice(at), true)}</Fragment>)
  return <>{out}</>
}

export function Decision({ text, refs = null }: { text: string; refs?: PostRefs | null }) {
  const parts = decisionParts(text)
  // "Raw" stands where the view above is not the text itself
  const tidied = parts.some(tidiedAt)
  return (<>
    <div className="asks__text asks__decision">
      {parts.map((part, i) => typeof part === "string"
        ? <Fragment key={i}>{plainPart(part, tidiedAt(parts[i + 1]), refs)}</Fragment>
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
