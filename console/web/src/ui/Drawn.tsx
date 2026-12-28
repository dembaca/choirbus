// Untrusted text of a permission prompt, drawn so that the person reads what is there (ADR-022's amendment of
// 2026-12-23, point 11): every control, format and direction character, every unusual space and everything else
// that is not seen or lies over its neighbour is an element of its own that shows its number, never the
// character; a run of more than 8 spaces shows its count. Nothing is left out: the drawn pieces of a text,
// joined, are that text (PermissionPrompts.test.tsx holds it). Two styles: `RAW` marks every other character
// outside ASCII; `CALM`, for a call drawn as its arguments (2026-12-26, #1680), leaves the letters of Latin-1 and
// a few signs unmarked, and shows spaces at a text's start and end by their count. `WRITTEN` and `WRITTEN_RAW`, for
// an ask's decision (#1691), mark the same characters and keep the text as written (`written`).
import { Fragment, type ReactNode } from "react"
import { cutter, lineStarts, words, type Lines } from "./wrap"

/** Never drawn as itself: controls, format and direction characters, surrogates, private and unassigned ones,
 * line and paragraph separators, spaces other than U+0020, combining marks (they lie over the letter before),
 * what a browser may draw as nothing, the blank braille pattern, U+2424 and U+FFFC. */
export const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}\p{M}\p{Default_Ignorable_Code_Point}\u2424\u2800\ufffc]/u
export const SPACES_MAX = 8

export type Piece =
  | { kind: "plain"; text: string }
  | { kind: "far"; text: string }      // one visible character the style marks
  | { kind: "code"; text: string }     // one character shown by its number
  | { kind: "spaces"; text: string }   // spaces shown by their count

/** Not marked in `CALM`: the letters of Latin-1, and · … § € ° */
const KNOWN = /[\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u00ff\u00b7\u2026\u00a7\u20ac\u00b0]/

const farFromAscii = (ch: string): boolean => ch.codePointAt(0)! > 0x7e
const foreign = (ch: string): boolean => farFromAscii(ch) && !KNOWN.test(ch)

/** `asWritten`: tabs and line breaks stay as they are and no run of spaces is counted. */
export interface Style { far: (ch: string) => boolean; edges: boolean; asWritten?: boolean }
export const RAW: Style = { far: farFromAscii, edges: false }
export const CALM: Style = { far: foreign, edges: true }
export const WRITTEN: Style = { far: foreign, edges: false, asWritten: true }
export const WRITTEN_RAW: Style = { far: farFromAscii, edges: false, asWritten: true }

const kindOf = (ch: string, style: Style): "plain" | "far" | "code" => {
  if (style.asWritten && (ch === "\n" || ch === "\t")) return "plain"
  if (HIDDEN.test(ch)) return "code"
  return style.far(ch) ? "far" : "plain"
}

/** Whether a run of spaces shows as its count: a long one, and where the style says so one at either end. */
function counted(run: string, at: number, text: string, style: Style): boolean {
  if (style.asWritten || !run.startsWith(" ")) return false
  if (run.length > SPACES_MAX) return true
  return style.edges && [0, text.length - run.length].includes(at)
}

export function pieces(text: string, style: Style = RAW): Piece[] {
  const out: Piece[] = []
  let plain = ""
  const flush = () => {
    if (plain) out.push({ kind: "plain", text: plain })
    plain = ""
  }
  for (const { 0: run, index } of text.matchAll(/ +|[^ ]/gu)) {
    if (counted(run, index, text, style)) {
      flush()
      out.push({ kind: "spaces", text: run })
      continue
    }
    const kind = run.startsWith(" ") ? "plain" : kindOf(run, style)
    if (kind === "plain") plain += run
    else {
      flush()
      out.push({ kind, text: run })
    }
  }
  flush()
  return out
}

/** How many marks of each kind these texts are drawn with, counted from the pieces drawn, so that no number
 * says other than its marks. */
export function marksIn(texts: string[], style: Style): { far: number; code: number } {
  const drawn = texts.flatMap((text) => pieces(text, style))
  const count = (kind: Piece["kind"]) => drawn.filter((p) => p.kind === kind).length
  return { far: count("far"), code: count("code") }
}

const hex = (ch: string): string => ch.codePointAt(0)!.toString(16).toUpperCase().padStart(4, "0")

function drawn(p: Piece, i: number): ReactNode {
  switch (p.kind) {
    case "plain": return p.text
    case "far": return <span key={i} className="drawn__far" title={`U+${hex(p.text)}`}>{p.text}</span>
    case "code": return <span key={i} className="drawn__code" data-cp={hex(p.text)}>U+{hex(p.text)}</span>
    case "spaces": return <span key={i} className="drawn__spaces" data-spaces={p.text.length}>{p.text.length} {p.text.length === 1 ? "space" : "spaces"}</span>
  }
}

/** The marks of a text a person approves and may copy (#1691): every character stays in the text. One that is
 * not seen has its number drawn by CSS and stands itself in a box without size, where a direction character can
 * turn nothing around. */
export function written(text: string, style: Style = WRITTEN): ReactNode[] {
  return pieces(text, style).map((p, i) => p.kind === "code"
    ? <span key={i} className="drawn__kept" data-cp={hex(p.text)}><span className="asks__ch">{p.text}</span></span>
    : <Fragment key={i}>{drawn(p, i)}</Fragment>)
}

/** The pieces with their words kept whole (wrap.tsx): `each` draws one, `lines` says where lines start. */
function wrapped(all: Piece[], lines: (text: string) => Lines, each: (p: Piece, i: number) => ReactNode): ReactNode[] {
  const text = all.map((p) => p.text).join("")
  const cut = cutter(all)
  // only a plain piece is ever cut: any other is one character or a run of spaces
  const part = (from: number, to: number): ReactNode[] => cut(from, to,
    (p, piece, i) => <Fragment key={i}>{each(p.kind === "plain" ? { kind: "plain", text: piece } : p, i)}</Fragment>)
  return words(text, 0, text.length, lines(text), part)
}

/** A text drawn on one line. `marked`: it is one of several in its box. */
const oneLine = (marked: boolean) => (): Lines => ({ starts: new Set([0]), marked })
const broken = (text: string): Lines => {
  const starts = lineStarts(text)
  return { starts, marked: starts.size > 1 }
}

/** The text, in the order of its characters: no direction rule reorders it (`bdo` overrides them, so that
 * letters of a right-to-left script cannot move what stands beside them). `wrap`: its words stay whole. `marked`:
 * the text is one line of several in its box. */
export function Drawn({ text, wrap = false, marked = false }: { text: string; wrap?: boolean; marked?: boolean }) {
  const all = pieces(text)
  return <bdo dir="ltr" className="drawn">{wrap ? wrapped(all, oneLine(marked), drawn) : all.map(drawn)}</bdo>
}

/** The same for a value or a description, with fewer marks (`CALM`). A real line break is its number and then a
 * break; `flat`, for a text on one line: its number alone. */
export function Calm({ text, flat = false, wrap = false }: { text: string; flat?: boolean; wrap?: boolean }) {
  const breaks = flat ? null : "\n"
  const each = (p: Piece, i: number) => <Fragment key={i}>{drawn(p, i)}{p.text === breaks && <br />}</Fragment>
  const all = pieces(text, CALM)
  return (
    <bdo dir="ltr" className="drawn">
      {wrap ? wrapped(all, flat ? oneLine(false) : broken, each) : all.map(each)}
    </bdo>
  )
}
