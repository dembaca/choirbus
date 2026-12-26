import { Fragment, type ReactNode } from "react"
import { HIDDEN } from "./Drawn"
import { gapped } from "./gaps"
import { closesFence, fenceOf } from "./markdown"
import { shellTokens } from "./shell"

/* The decision's wording an approval counts for (RT-6.43 step 6, ADR-015): plain text,
 * never Markdown. Only its look knows one thing, a fenced block (#1691): its body
 * stands in a monospaced box, the language name small above it instead of the fence lines,
 * bash and sh coloured (shell.ts). "Raw" below holds the whole decision as it is signed.
 * From a fence that is never closed on, the box holds the text as written, fence line and
 * all. A fence line that says more than a language name stays as written. In a box and in such
 * a line long white space is named instead of shown (gaps.tsx). A character that is not seen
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

/** Letters of Latin-1 and · … § € °, which the permission cards leave unmarked too. */
const KNOWN = /[\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u00ff\u00b7\u2026\u00a7\u20ac\u00b0]/
const isHidden = (ch: string): boolean => ch !== " " && ch !== "\n" && ch !== "\t" && HIDDEN.test(ch)
const outsideAscii = (ch: string): boolean => ch.codePointAt(0)! > 0x7e
const foreign = (ch: string): boolean => outsideAscii(ch) && !KNOWN.test(ch) && !isHidden(ch)

/** Printable ASCII, tabs and line breaks: nothing of it is ever marked. */
const UNMARKED = /([^\t\n -~])/u

/** `text` with its hidden characters and those `far` names each in an element of its own. */
function marked(text: string, far: (ch: string) => boolean): ReactNode[] {
  return text.split(UNMARKED).map((piece, i) => {
    if (i % 2 === 0) return piece
    const code = piece.codePointAt(0)!.toString(16).toUpperCase().padStart(4, "0")
    if (isHidden(piece)) return <span key={i} className="asks__hid" data-cp={code}><span className="asks__ch">{piece}</span></span>
    return far(piece) ? <span key={i} className="asks__far" title={`U+${code}`}>{piece}</span> : piece
  })
}

function code(body: string, language: string | null): ReactNode {
  const tokens = language === "bash" || language === "sh" ? shellTokens(body) : [{ kind: "plain", text: body }]
  const part = (from: number, to: number): ReactNode => {
    let at = 0
    return tokens.map((t, i) => {
      const piece = t.text.slice(Math.max(from - at, 0), Math.max(to - at, 0))
      at += t.text.length
      if (!piece) return null
      return t.kind === "plain"
        ? <Fragment key={i}>{marked(piece, foreign)}</Fragment>
        : <span key={i} className={`asks__t-${t.kind}`}>{marked(piece, foreign)}</span>
    })
  }
  return gapped(body, part)
}

function Block({ block }: { block: CommandBlock }) {
  const language = languageOf(block.open)
  return (<>
    {language === null && code(block.open, null)}
    {language && <div className="asks__lang">{language}</div>}
    <div className="asks__cmd">{code(block.body, language)}</div>
    {language === null && code(block.close, null)}
  </>)
}

function Count({ text, counts, what }: { text: string; counts: (ch: string) => boolean; what: string }) {
  const n = [...text].filter(counts).length
  if (n === 0) return null
  return <p className="asks__count small">{n} {n === 1 ? "character" : "characters"} {what}</p>
}

export function Decision({ text }: { text: string }) {
  const parts = decisionParts(text)
  // "Raw" stands where the view above is not the text itself
  const tidied = parts.some((p) => typeof p !== "string" && languageOf(p.open) !== null)
  return (<>
    <div className="asks__text asks__decision">
      {parts.map((part, i) => typeof part === "string"
        ? <Fragment key={i}>{marked(part, foreign)}</Fragment>
        : <Block key={i} block={part} />)}
    </div>
    <Count text={text} counts={foreign} what="from another character set" />
    {tidied && (
      <details className="asks__raw">
        <summary>Raw</summary>
        <div className="asks__text asks__rawtext">{marked(text, outsideAscii)}</div>
        <Count text={text} counts={(ch) => ch.codePointAt(0)! > 0x7f} what="outside ASCII" />
      </details>
    )}
  </>)
}
