import { Fragment, type ReactNode } from "react"
import "./gaps.css"

/* White space long enough to hide what comes after it is named and takes no room
 * (#1692): the characters stay in the text, at no size. Used by the decision's box
 * (Decision.tsx) and the code blocks of an ask's Markdown (markdown.tsx), where also a
 * stranger's text stands, which nothing normalised. So not only U+0020 and the tab count:
 * also a no-break or ideographic space, a line separator, the empty Braille pattern. */

/** Spaces or tabs within a line, a tab counted as 8, before they are named. */
export const GAP_MAX = 8
/** The same at a line's start, where code is indented. */
export const INDENT_MAX = 32
/** Blank lines in a row before they are named. */
export const BLANK_MAX = 2

export interface Gap { start: number; end: number; label: string; lines: boolean }

const SPACE = String.raw`[ \t\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\u2800]`
/* blank lines from a line's start, or else a run of spaces: linear, the first is tried there only */
const BLANKS_OR_SPACE = new RegExp(String.raw`(?<![^\n])(?:${SPACE}*\r?\n)+|${SPACE}+`, "g")

function blankGap(run: string): string | null {
  const n = run.split("\n").length - 1
  return n > BLANK_MAX ? `${n} blank lines` : null
}

function spaceGap(run: string, indent: boolean): string | null {
  const tabs = run.split("\t").length - 1
  if (run.length + 7 * tabs <= (indent ? INDENT_MAX : GAP_MAX)) return null
  if (tabs === 0) return `${run.length} spaces`
  return tabs === run.length ? `${tabs} tabs` : `${run.length} spaces and tabs`
}

/** The stretches of `body` to name, in order. */
export function gaps(body: string): Gap[] {
  return [...body.matchAll(BLANKS_OR_SPACE)].flatMap((m) => {
    const run = m[0]
    const lines = run.endsWith("\n")
    const label = lines ? blankGap(run) : spaceGap(run, m.index === 0 || body[m.index - 1] === "\n")
    return label === null ? [] : [{ start: m.index, end: m.index + run.length, label, lines }]
  })
}

/** `text` with its gaps named, the stretches between them drawn by `draw`. `scanned` is
 * `text`, or, where `text` lacks the line break of its last line, `text` with it. */
export function gapped(text: string, draw: (from: number, to: number) => ReactNode, scanned = text): ReactNode[] {
  let at = 0
  const out: ReactNode[] = []
  for (const gap of gaps(scanned)) {
    out.push(<Fragment key={`to${gap.start}`}>{draw(at, gap.start)}</Fragment>,
      <span key={gap.start} className={gap.lines ? "asks__gap asks__gap--lines" : "asks__gap"} data-gap={gap.label}>
        <span className="asks__ch">{text.slice(gap.start, gap.end)}</span>
      </span>)
    at = gap.end
  }
  out.push(<Fragment key="rest">{draw(at, text.length)}</Fragment>)
  return out
}
