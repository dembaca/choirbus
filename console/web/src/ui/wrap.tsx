// How a command, a code block of an ask's texts and a permission card's texts wrap (wrap.css): only at spaces, so never after a hyphen; only a
// word too long for a line breaks within. What wraps stands indented below its line's start; in a text of several
// lines each real line's start has a dot in the margin besides, so that a line without one always continues the
// line above, also where the text's own leading spaces look like the indent. No character is added, left out or
// changed.
import { Fragment, type ReactNode } from "react"
import "./wrap.css"

/** A browser breaks within letters, digits and `_` only where a word is too long for a line. */
const BREAKS_ITSELF = /[^\p{L}\p{M}\p{N}_]/u
/** A word, a line's end with the white space before it, or white space within a line. */
const RUNS = /[^ \t\r\n]+|[ \t\r]*\n|[ \t\r]+/g

/** Where `text`'s lines start: at its start and after each line break. */
export function lineStarts(text: string): Set<number> {
  return new Set([0, ...[...text.matchAll(/\n/g)].map((m) => m.index + 1).filter((at) => at < text.length)])
}

/** The lines of a box's `text`: a run of blank lines that is named (gaps.tsx) takes its own room, so no line
 * starts before it or within it. Several real lines take their dots also where such a run leaves one start. */
export function boxLines(text: string, gaps: readonly { start: number; end: number; lines: boolean }[]): Lines {
  const starts = lineStarts(text)
  const marked = starts.size > 1
  for (const gap of gaps.filter((g) => g.lines)) {
    for (let at = gap.start; at < gap.end; at++) starts.delete(at)
  }
  return { starts, marked }
}

/** Cuts a text made of `parts` into stretches, asked for in the text's order: `each` draws what of a part lies in
 * the stretch. All the calls together walk the parts once. */
export function cutter<T extends { text: string }>(parts: readonly T[]) {
  let [first, before] = [0, 0]
  return (from: number, to: number, each: (part: T, piece: string, i: number) => ReactNode): ReactNode[] => {
    while (first < parts.length && before + parts[first].text.length <= from) before += parts[first++].text.length
    const out: ReactNode[] = []
    for (let i = first, at = before; i < parts.length && at < to; at += parts[i++].text.length) {
      const piece = parts[i].text.slice(Math.max(from - at, 0), to - at)
      if (piece) out.push(each(parts[i], piece, i))
    }
    return out
  }
}

/** Where a text's lines start, and whether there are several, so that each start takes its dot. */
export interface Lines { starts: ReadonlySet<number>; marked: boolean }

/** The stretch of `text` from `from` to `to`, its words kept whole. `draw` draws any part of the text. */
export function words(text: string, from: number, to: number, { starts, marked }: Lines,
  draw: (from: number, to: number) => ReactNode): ReactNode[] {
  const mark = marked ? "wrap-start wrap-start--marked" : "wrap-start"
  const start = (at: number) => (starts.has(at) ? <span className={mark} /> : null)
  const out: ReactNode[] = []
  for (const { 0: run, index } of text.slice(from, to).matchAll(RUNS)) {
    const at = from + index
    const drawn = draw(at, at + run.length)
    const whole = run.trim() !== "" && BREAKS_ITSELF.test(run)
    out.push(<Fragment key={at}>{start(at)}{whole ? <span className="wrap-word">{drawn}</span> : drawn}</Fragment>)
  }
  out.push(<Fragment key="end">{start(to)}</Fragment>)
  return out
}
