// How a command and a permission card's texts wrap (wrap.css): only at spaces, so never after a hyphen; only a
// word too long for a line breaks within. A line's start is marked, and what wraps below it stands indented, so
// that it does not look like a command of its own. No character is added, left out or changed.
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

/** The stretch of `text` from `from` to `to`, its words kept whole. `draw` draws any part of the text, `starts`
 * holds where its lines start. */
export function words(text: string, from: number, to: number, starts: ReadonlySet<number>,
  draw: (from: number, to: number) => ReactNode): ReactNode[] {
  const start = (at: number) => (starts.has(at) ? <span className="wrap-start" /> : null)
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
