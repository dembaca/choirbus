import { Fragment, type ReactNode } from "react"
import { boxLines, words } from "./wrap"
import "./gaps.css"

/* White space long enough to hide what comes after it is named and takes no room
 * (#1692): the characters stay in the text, at no size. Used by the decision's box
 * (Decision.tsx), an ask's Markdown (markdown.tsx), where also a stranger's text stands,
 * which nothing normalised, and its need. So not only U+0020 and the tab count: also a
 * no-break or ideographic space, a line separator, the empty Braille pattern and the Hangul
 * fillers, and where no character is shown by its number every default-ignorable one. */

/** Spaces or tabs within a line, a tab counted as 8, before they are named. */
export const GAP_MAX = 8
/** The same at a line's start, where code is indented. */
export const INDENT_MAX = 32
/** Blank lines in a row before they are named. */
export const BLANK_MAX = 2

export interface Gap { start: number; end: number; label: string; lines: boolean }

const SPACES = String.raw` \t\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\u2800\u115f\u1160\u3164\uffa0`
/* blank lines from a line's start, or else a run of spaces: linear, the first is tried there only */
const runsOf = (set: string): RegExp => new RegExp(String.raw`(?<![^\n])(?:[${set}]*\r?\n)+|[${set}]+`, "gu")
/** The blank characters of the decision, where a hidden one is shown by its number. */
const SPACE_RUNS = runsOf(SPACES)
/** The same with every character that is then not seen at all. */
const UNSEEN_RUNS = runsOf(String.raw`${SPACES}\p{Default_Ignorable_Code_Point}`)
const UNSEEN = new RegExp(String.raw`^[${SPACES}\r\n\p{Default_Ignorable_Code_Point}]*$`, "u")
/** A character the browser does not collapse in running text. */
const KEPT = /[^ \t\r\n]/

/** Whether nothing of `text` is seen. */
export const unseen = (text: string): boolean => UNSEEN.test(text)

function blankGap(run: string): string | null {
  const n = run.split("\n").length - 1
  // few lines, each of which may still be long
  return n > BLANK_MAX ? `${n} blank lines` : spaceGap(run.replace(/[\r\n]/g, ""), true)
}

function spaceGap(run: string, indent: boolean): string | null {
  const tabs = run.split("\t").length - 1
  if (run.length + 7 * tabs <= (indent ? INDENT_MAX : GAP_MAX)) return null
  if (tabs === 0) return `${run.length} spaces`
  return tabs === run.length ? `${tabs} tabs` : `${run.length} spaces and tabs`
}

/** The stretches of `body` to name, in order. */
export function gaps(body: string, runs: RegExp = SPACE_RUNS): Gap[] {
  return [...body.matchAll(runs)].flatMap((m) => {
    const run = m[0]
    const lines = run.endsWith("\n")
    const label = lines ? blankGap(run) : spaceGap(run, m.index === 0 || body[m.index - 1] === "\n")
    return label === null ? [] : [{ start: m.index, end: m.index + run.length, label, lines }]
  })
}

function drawn(text: string, found: Gap[], draw: (from: number, to: number) => ReactNode,
  from = 0, to = text.length): ReactNode[] {
  let at = from
  const out: ReactNode[] = []
  for (const gap of found.filter((g) => g.start >= from && g.end <= to)) {
    out.push(<Fragment key={`to${gap.start}`}>{draw(at, gap.start)}</Fragment>,
      <span key={gap.start} className={gap.lines ? "asks__gap asks__gap--lines" : "asks__gap"} data-gap={gap.label}>
        <span className="asks__ch">{text.slice(gap.start, gap.end)}</span>
      </span>)
    at = gap.end
  }
  out.push(<Fragment key="rest">{draw(at, to)}</Fragment>)
  return out
}

/** `text` with its gaps named, the stretches between them drawn by `draw`. */
export const gapped = (text: string, draw: (from: number, to: number) => ReactNode): ReactNode[] =>
  drawn(text, gaps(text), draw)

/** The stretch of `text` from `from` to `to`, with those of the whole text's gaps `found` that lie in it named. */
export const gappedPart = (text: string, found: Gap[], from: number, to: number,
  draw: (from: number, to: number) => ReactNode): ReactNode[] => drawn(text, found, draw, from, to)

/** A code block's info `text` in the Markdown. */
export const codeText = (text: string): ReactNode[] =>
  drawn(text, gaps(text, UNSEEN_RUNS), (a, b) => text.slice(a, b))

/** A code block's `text` in the Markdown, which lacks the line break of its last line: its words stay
 * whole and its lines hang indented as in the decision's box (wrap.tsx, #1815). */
export function codeLines(text: string): ReactNode[] {
  const found = gaps(`${text}\n`, UNSEEN_RUNS)
  const lines = boxLines(text, found)
  return drawn(text, found, (from, to) => words(text, from, to, lines, (a, b) => text.slice(a, b)))
}

/** Running text, where the browser collapses ASCII white space itself: only a run that
 * holds another character is named. A text without one stays the string it is. */
export function running(text: string): ReactNode {
  const found = gaps(text, UNSEEN_RUNS).filter((g) => KEPT.test(text.slice(g.start, g.end)))
  return found.length === 0 ? text : drawn(text, found, (a, b) => text.slice(a, b))
}
