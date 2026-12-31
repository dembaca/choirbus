import { Fragment, type ReactNode } from "react"
import { NATS_POST_ID } from "../api/types"
import { clock } from "../clock"
import { codeLines, codeText, running, unseen } from "./gaps"
import { homeOf, type PostRefs } from "./postRefs"
import { authorShown, authorTitle } from "./agents"
import { LockIcon, PersonIcon, SpeechBubbleIcon } from "./icons"
import "./markdown.css"

/* Markdown rendered inert, for an ask (#519, RT-6.43 step 6, ADR-015's addition of
 * 2026-12-03) and for a post in a thread (#1464). The console shows an ask's need,
 * context, recommendation and where with it, and a post's text; the decision a human
 * approves is never Markdown, it stays plain text.
 *
 * Both are written by agents, so the text is untrusted. This renderer turns it
 * straight into React nodes and never parses HTML: `<script>`, `<img onerror=…>` and
 * every other tag stay escaped text, and nothing here uses dangerouslySetInnerHTML.
 * It knows paragraphs (the written line breaks kept), fenced code blocks (kept whole,
 * verbatim, the info string shown above), ordered and unordered lists with nesting
 * (the written numbers kept), ATX headings (`#` to `######` and a space, also right
 * after a line of text, as in CommonMark), block quotes, GFM pipe tables, `**bold**`,
 * `*italics*`, `~~strikethrough~~`, `` `code` `` and links; setext headings and
 * underscores (`__init__`) stay literal text.
 *
 * A block quote is lines that start (at most three spaces in) with `>` and then a
 * space, a tab, nothing or more `>` before one of those: `>= 3` stays text. A line
 * without the marker ends the quote (no lazy lines), and a quote with nothing in it
 * stays as written. Italics and strikethrough are stricter than CommonMark, since
 * a `*` is often a glob or a pointer: they open only at the start, after white space,
 * a bracket or a quote, and close only before white space, punctuation or the end
 * (opensAt, closesAt).
 *
 * A table (#1463) is a header row, a delimiter row with as many cells (`---`, `:` for
 * the alignment), each with a `|` and at most MAX_COLUMNS columns, then every line with
 * a `|` up to a blank line or another block. As in GFM it may follow a line of text with
 * no blank line between (Mattermost wants one), and a `\|` is a `|` in a cell, in code
 * too. Unlike GFM, a row with more cells than the header is not cut: it spans the table
 * as its text, as written. Anything else stays text.
 *
 * Nothing written may vanish. A link becomes an anchor only for a plain `https://`
 * target (safeHref), and its full target is printed beside its label; every other
 * link and every image shows its whole source as text, so nothing loads and no
 * target is hidden. A long run of characters that are not seen, in running text too, and
 * a stretch of lines holding only such, is named and takes no room (gaps.tsx, #1692).
 * What is dropped is markup alone (DROPPED in the ADR): white
 * space at a line's ends, the fence lines' backticks or tildes, a code span's
 * backticks, a heading's opening `#`s and its closing ones, a quote's `>` and the
 * space after it, the `**` of bold, the `*` of italics, the `~~` of strikethrough,
 * an escaping backslash, a link's `[`, `]` and its target's parentheses (printed
 * again around it), a list marker (the browser draws the number), a table's cell `|`,
 * its delimiter row and the white space at a cell's ends, and invisible or direction
 * characters in a link's label. The parser is linear: no regular expression that can
 * backtrack, every search either consumes the text it read, stops at the next place
 * that could open the same mark, or is cached. */

type Block =
  | { t: "p"; lines: string[] }
  | { t: "code"; info: string; text: string }
  | { t: "h"; level: number; text: string }
  | { t: "quote"; blocks: Block[] }
  | { t: "list"; ordered: boolean; nums: number[]; items: Block[][] }
  | Table
  | { t: "blank"; text: string }

type Align = "left" | "center" | "right" | null
/** A row is its cells, or, with more cells than the header has, its line as written. */
type Table = { t: "table"; head: string[]; align: Align[]; rows: (string[] | string)[] }

/** Lists and quotes nested deeper than this are shown as their text. */
const MAX_DEPTH = 8
/** A table with more columns than this is shown as its text. */
const MAX_COLUMNS = 50
/** A link's label and target longer than these are no link: plain text. */
const MAX_LABEL = 500
const MAX_TARGET = 2048

/** The text as blocks: paragraphs, code blocks, headings, quotes, lists and tables.
 * With `refs` (#796, #1624), every post id the text names becomes a link to its
 * thread — in text and in code spans, never in a code block or a link. */
export function Markdown({ text, className, refs = null }: {
  text: string; className?: string; refs?: PostRefs | null
}) {
  const blocks = parseBlocks(splitLines(text), 0)
  return <div className={className ? `md ${className}` : "md"}>{renderBlocks(blocks, refs)}</div>
}

/** One line, such as an ask's need: emphasis, code and links, no blocks. */
export function MarkdownInline({ text, refs = null }: { text: string; refs?: PostRefs | null }) {
  return <>{inline(text, [], refs)}</>
}

/** An anchor's authority: ASCII letters, digits, hyphens and dots between
 * non-empty labels, with an optional port. */
const AUTHORITY = /^([A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*)(:([0-9]{1,5}))?$/

/** The target as an anchor's href, or null when it may not be one: only
 * `https://`, every character printable ASCII (no space, control, invisible or
 * non-ASCII character) and no backslash, and an authority that is a plain host
 * (validHost) with an optional port up to 65535: no userinfo `@`, no `%`. */
export function safeHref(target: string): string | null {
  if (!target.startsWith("https://")) return null
  for (let i = 0; i < target.length; i++) {
    const c = target.charCodeAt(i)
    if (c < 0x21 || c > 0x7e || c === 0x5c) return null
  }
  const m = AUTHORITY.exec(authorityOf(target))
  if (!m || (m[4] !== undefined && Number(m[4]) > 65535)) return null
  return validHost(m[1]) ? target : null
}

/** A name with a letter, or a dotted-quad IPv4 (four decimal octets 0 to 255, no
 * leading zero). A host whose last label is a number (`2130706433`, `0x7f.1`) is
 * one a browser reads as an IPv4 address in another form: refused. Loopback
 * (`localhost`, `127.0.0.1`) passes; the target printed beside the label shows it. */
function validHost(host: string): boolean {
  const last = host.slice(host.lastIndexOf(".") + 1)
  if (/^[0-9]+$/.test(last) || /^0x[0-9a-f]*$/i.test(last)) return isDottedQuad(host)
  return /[A-Za-z]/.test(host)
}

function isDottedQuad(host: string): boolean {
  const parts = host.split(".")
  return parts.length === 4 && parts.every((p) => /^(0|[1-9][0-9]{0,2})$/.test(p) && Number(p) <= 255)
}

/** The authority of an `https://` target: up to its first `/`, `?` or `#`. */
function authorityOf(href: string): string {
  const rest = href.slice("https://".length)
  for (let i = 0; i < rest.length; i++) {
    const ch = rest[i]
    if (ch === "/" || ch === "?" || ch === "#") return rest.slice(0, i)
  }
  return rest
}

/* ---- blocks ---- */

function splitLines(text: string): string[] {
  return text.replace(/\r\n?/g, "\n").split("\n").map(expandIndent)
}

/** Leading tabs count as four spaces, so indentation compares by spaces. */
function expandIndent(line: string): string {
  let i = 0
  while (i < line.length && (line[i] === " " || line[i] === "\t")) i++
  return i === 0 ? line : line.slice(0, i).replace(/\t/g, "    ") + line.slice(i)
}

function indentOf(line: string): number {
  let i = 0
  while (i < line.length && line[i] === " ") i++
  return i
}

/** Whether nothing of the line is seen: also a line of fillers or empty Braille patterns. */
function isBlank(line: string): boolean {
  return unseen(line)
}

function parseBlocks(lines: string[], depth: number): Block[] {
  const out: Block[] = []
  let i = 0
  while (i < lines.length) i = parseOne(lines, i, depth, out)
  return out
}

function parseOne(lines: string[], i: number, depth: number, out: Block[]): number {
  const line = lines[i]
  if (isBlank(line)) return parseBlank(lines, i, out)
  const fence = fenceOf(line)
  if (fence) return parseFence(lines, i, fence, out)
  const heading = headingOf(line)
  if (heading) {
    out.push(heading)
    return i + 1
  }
  if (depth < MAX_DEPTH && quoted(line) !== null) return parseQuote(lines, i, depth, out)
  if (depth < MAX_DEPTH && markerOf(line)) return parseList(lines, i, depth, out)
  const table = tableAt(lines, i)
  if (table) return parseTable(lines, i, depth, table, out)
  return parsePara(lines, i, depth, out)
}

/** A character other than a space, a tab or a line end. */
const WRITTEN = /[^ \t\r\n]/

/** The blank lines from line i on: nothing, unless they hold such a character, which is then
 * kept, and named where it is one of a long run (running). */
function parseBlank(lines: string[], i: number, out: Block[]): number {
  let j = i + 1
  while (j < lines.length && isBlank(lines[j])) j++
  const text = `${lines.slice(i, j).join("\n")}\n`
  if (WRITTEN.test(text)) out.push({ t: "blank", text })
  return j
}

type Fence = { marker: string; info: string }

/** The opening fence (three or more backticks or tildes, at most three spaces in)
 * and its info string. A backtick fence whose info string holds a backtick is no
 * fence (```` ```x``` rest ```` is a line of text, as in CommonMark). */
export function fenceOf(line: string): Fence | null {
  const ind = indentOf(line)
  if (ind > 3) return null
  const ch = line[ind]
  if (ch !== "`" && ch !== "~") return null
  let n = ind
  while (n < line.length && line[n] === ch) n++
  const info = line.slice(n).trim()
  if (n - ind < 3 || (ch === "`" && info.includes("`"))) return null
  return { marker: line.slice(ind, n), info }
}

/** An ATX heading: at most three spaces in, one to six `#`, then a space or a tab and
 * some text; a closing run of `#` after a space is markup and goes, as in CommonMark.
 * `#566 is open` (no space) and `####### x` (seven) are no heading, and a heading with
 * no text (`#`, `## ##`) stays its line of text, so nothing written vanishes. */
function headingOf(line: string): Block | null {
  const ind = indentOf(line)
  if (ind > 3) return null
  let n = ind
  while (n < line.length && line[n] === "#") n++
  const level = n - ind
  if (level < 1 || level > 6 || (line[n] !== " " && line[n] !== "\t")) return null
  const text = withoutClosing(line.slice(n).trim())
  // a heading of nothing seen would be empty room: it stays its line of text
  return unseen(text) ? null : { t: "h", level, text }
}

/** The heading's text without its closing run of `#`: the run goes only when a space or
 * tab stands before it (`# C#` keeps its `#`), or when the text is the run alone. */
function withoutClosing(text: string): string {
  let end = text.length
  while (end > 0 && text[end - 1] === "#") end--
  if (end === text.length) return text
  if (end === 0) return ""
  return text[end - 1] === " " || text[end - 1] === "\t" ? text.slice(0, end).trimEnd() : text
}

export function closesFence(line: string, fence: Fence): boolean {
  const own = fenceOf(line)
  return own !== null && own.marker[0] === fence.marker[0] && own.marker.length >= fence.marker.length &&
    own.info === ""
}

/** A fenced code block, kept whole and verbatim up to its closing fence or the
 * end, with its info string. */
function parseFence(lines: string[], i: number, fence: Fence, out: Block[]): number {
  let j = i + 1
  while (j < lines.length && !closesFence(lines[j], fence)) j++
  out.push({ t: "code", info: fence.info, text: lines.slice(i + 1, j).join("\n") })
  return j + 1
}

/** A quote line's text behind its `>` and one space, or null when the line is none:
 * the run of `>` must end at a space, a tab or the line's end (`>= 3` is text). */
function quoted(line: string): string | null {
  const ind = indentOf(line)
  if (ind > 3 || line[ind] !== ">") return null
  let n = ind
  while (line[n] === ">") n++
  if (n < line.length && line[n] !== " " && line[n] !== "\t") return null
  return expandIndent(line.slice(line[ind + 1] === " " ? ind + 2 : ind + 1))
}

/** A block quote: its lines without the marker, parsed again as blocks one level
 * deeper. With nothing inside, it stays its text, so nothing written vanishes. */
function parseQuote(lines: string[], i: number, depth: number, out: Block[]): number {
  const inner: string[] = []
  let j = i
  for (; j < lines.length; j++) {
    const body = quoted(lines[j])
    if (body === null) break
    inner.push(body)
  }
  if (inner.every(isBlank)) out.push({ t: "p", lines: lines.slice(i, j).map((l) => l.trim()) })
  else out.push({ t: "quote", blocks: parseBlocks(inner, depth + 1) })
  return j
}

function parsePara(lines: string[], i: number, depth: number, out: Block[]): number {
  const para = [lines[i].trim()]
  let j = i + 1
  while (j < lines.length && !endsPara(lines[j], depth) && !tableAt(lines, j)) para.push(lines[j++].trim())
  out.push({ t: "p", lines: para })
  return j
}

function endsPara(line: string, depth: number): boolean {
  return isBlank(line) || fenceOf(line) !== null || headingOf(line) !== null ||
    (depth < MAX_DEPTH && (quoted(line) !== null || interruptsPara(line)))
}

/** A table line's cells, or null when it has no `|` that splits it. The `|` a line may
 * start and end with make no cell. */
function cellsOf(line: string): string[] | null {
  const cells = splitAtPipes(line)
  if (cells.length === 1) return null
  if (cells[cells.length - 1] === "") cells.pop()
  return cells[0] === "" ? cells.slice(1) : cells
}

/** The line's parts between the `|` that split it, trimmed. A `\|` is a `|` in its
 * part; a `\\` stays a pair, so the `|` after it splits. */
function splitAtPipes(line: string): string[] {
  const parts: string[] = []
  let part = ""
  for (let i = 0; i < line.length; i++) {
    const c = line[i]
    if (c === "\\" && escapesInCell(line[i + 1])) {
      part += line[++i] === "|" ? "|" : "\\\\"
    } else if (c === "|") {
      parts.push(part.trim())
      part = ""
    } else part += c
  }
  parts.push(part.trim())
  return parts
}

/** Whether a backslash before `ch` is read as a pair while a row is split. */
function escapesInCell(ch: string | undefined): boolean {
  return ch === "|" || ch === "\\"
}

const DELIMITER = /^:?-+:?$/

function alignOf(cell: string): Align {
  const right = cell.endsWith(":")
  if (cell.startsWith(":")) return right ? "center" : "left"
  return right ? "right" : null
}

/** The delimiter row's alignments, or null when the line is none. */
function delimiterOf(line: string): Align[] | null {
  if (indentOf(line) > 3 || markerOf(line)) return null
  const cells = cellsOf(line)
  if (!cells || cells.length === 0 || cells.length > MAX_COLUMNS) return null
  return cells.every((c) => DELIMITER.test(c)) ? cells.map(alignOf) : null
}

/** The table whose header row is line i, still without rows, or null. */
function tableAt(lines: string[], i: number): Table | null {
  if (i + 1 >= lines.length || indentOf(lines[i]) > 3) return null
  const align = delimiterOf(lines[i + 1])
  const head = align && cellsOf(lines[i])
  return head && head.length === align.length ? { t: "table", head, align, rows: [] } : null
}

/** The table's rows: each line with a `|` up to a blank line or another block. */
function parseTable(lines: string[], i: number, depth: number, table: Table, out: Block[]): number {
  let j = i + 2
  for (; j < lines.length && !endsPara(lines[j], depth); j++) {
    const cells = cellsOf(lines[j])
    if (!cells) break
    table.rows.push(cells.length > table.head.length ? lines[j].trim() : cells)
  }
  out.push(table)
  return j
}

/** As in CommonMark, an ordered item interrupts a paragraph only when it starts at 1,
 * so a wrapped line such as `2026. weiter` stays in its paragraph. */
function interruptsPara(line: string): boolean {
  const m = markerOf(line)
  return m !== null && (!m.ordered || m.start === 1)
}

type Marker = { indent: number; ordered: boolean; start: number; col: number; text: string }

/** A list item's marker: `-`, `*` or `+`, or one to nine digits with `.` or `)`,
 * followed by a space and some content (a line that is only `-` or `2026.` is
 * no item). */
function markerOf(line: string): Marker | null {
  const indent = indentOf(line)
  const end = markEnd(line, indent)
  if (end < 0 || line[end] !== " " || isBlank(line.slice(end))) return null
  const ordered = isDigit(line[indent])
  const spaces = indentOf(line.slice(end))
  const col = end + (spaces <= 4 ? spaces : 1)
  const start = ordered ? Number(line.slice(indent, end - 1)) : 1
  return { indent, ordered, start, col, text: line.slice(col) }
}

function isDigit(ch: string | undefined): boolean {
  return ch !== undefined && ch >= "0" && ch <= "9"
}

/** The index just past the marker at `indent`, or -1 when there is none. */
function markEnd(line: string, indent: number): number {
  const c = line[indent]
  if (c === "-" || c === "*" || c === "+") return indent + 1
  let end = indent
  while (end - indent < 9 && isDigit(line[end])) end++
  return end > indent && (line[end] === "." || line[end] === ")") ? end + 1 : -1
}

/** A list: its items, each item's lines (dedented) parsed again as blocks one
 * level deeper. A line indented at least two past the marker (or at the item's
 * text) belongs to the item, so a nested list or a second paragraph goes in it. */
function parseList(lines: string[], i: number, depth: number, out: Block[]): number {
  const head = markerOf(lines[i])!
  const items: string[][] = []
  const nums: number[] = []
  let col = head.col
  let j = i
  while (j < lines.length) {
    const m = markerOf(lines[j])
    if (m && isSibling(m, head)) {
      items.push([m.text])
      nums.push(m.start)
      col = m.col
      j++
      continue
    }
    const next = continueItem(lines, j, head, col, items[items.length - 1])
    if (next === j) break
    j = next
  }
  out.push({ t: "list", ordered: head.ordered, nums, items: items.map((it) => parseBlocks(it, depth + 1)) })
  return j
}

function innerOf(head: Marker, col: number): number {
  return Math.min(col, head.indent + 2)
}

function isSibling(m: Marker, head: Marker): boolean {
  return m.ordered === head.ordered && m.indent >= head.indent && m.indent < head.indent + 2
}

/** Adds line j (and blank lines before an item's further content) to the item;
 * returns the next line, or j when the list ends there. */
function continueItem(lines: string[], j: number, head: Marker, col: number, item: string[]): number {
  const line = lines[j]
  const inner = innerOf(head, col)
  if (isBlank(line)) {
    let k = j
    while (k < lines.length && isBlank(lines[k])) k++
    if (k === lines.length || !staysInList(lines[k], head, inner)) return j
    for (; j < k; j++) item.push(WRITTEN.test(lines[j]) ? lines[j] : "")
    return k
  }
  const ind = indentOf(line)
  if (ind >= inner) {
    item.push(line.slice(Math.min(ind, col)))
    return j + 1
  }
  const lazy = !isBlank(item[item.length - 1]) && continuesText(lines, j)
  if (!lazy) return j
  item.push(line.trim())
  return j + 1
}

/** Whether an unindented line j goes on the item's text: it starts no block of its own. */
function continuesText(lines: string[], j: number): boolean {
  const line = lines[j]
  return markerOf(line) === null && fenceOf(line) === null && headingOf(line) === null && quoted(line) === null &&
    !tableAt(lines, j)
}

function staysInList(line: string, head: Marker, inner: number): boolean {
  if (indentOf(line) >= inner) return true
  const m = markerOf(line)
  return m !== null && isSibling(m, head)
}

function renderBlocks(blocks: Block[], refs: PostRefs | null = null): ReactNode[] {
  return blocks.map((b, key) => renderBlock(b, key, refs))
}

function renderBlock(b: Block, key: number, refs: PostRefs | null): ReactNode {
  if (b.t === "code") return renderCode(b.info, b.text, key)
  if (b.t === "p") return <p key={key}>{withBreaks(b.lines, refs)}</p>
  if (b.t === "h") return renderHeading(b.level, b.text, key, refs)
  if (b.t === "table") return renderTable(b, key, refs)
  if (b.t === "blank") return <div key={key}>{running(b.text)}</div>
  if (b.t === "quote") return <blockquote key={key}>{renderBlocks(b.blocks, refs)}</blockquote>
  if (!b.ordered) return <ul key={key}>{b.items.map((it, i) => <li key={i}>{renderBlocks(it, refs)}</li>)}</ul>
  // each item keeps the number written for it (`1.` then `5.` reads 1 and 5)
  return <ol key={key}>{b.items.map((it, i) => <li key={i} value={b.nums[i]}>{renderBlocks(it, refs)}</li>)}</ol>
}

/** A table in a box of its own, which scrolls sideways when the table is wider than
 * the card. A short row ends in one empty cell over the columns it has no text for, so
 * the elements stay linear in the text however many columns the header has. */
function renderTable({ head, align, rows }: Table, key: number, refs: PostRefs | null): ReactNode {
  const cls = (i: number) => (align[i] ? `md__${align[i]}` : undefined)
  return (
    <div key={key} className="md__table" role="group" aria-label="Table" tabIndex={0}>
      <table>
        <thead>
          <tr>{head.map((c, i) => <th key={i} className={cls(i)}>{inline(c, [], refs)}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={r}>
              {typeof row === "string" ? <td colSpan={head.length}>{running(row)}</td> : (
                <>
                  {row.map((c, i) => <td key={i} className={cls(i)}>{inline(c, [], refs)}</td>)}
                  {row.length < head.length && <td colSpan={head.length - row.length} />}
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** A code block with its info string (```` ```sh ````) shown as its first line. Its lines
 * wrap as the decision's box does (wrap.tsx, #1815) and long white space in it is named (gaps.tsx, #1692), so that
 * nothing after it is pushed out of sight. */
function renderCode(info: string, text: string, key: number): ReactNode {
  return (
    <pre key={key}>
      {info && <span className="md__info">{codeText(info)}{"\n"}</span>}
      <code>{codeLines(text)}</code>
    </pre>
  )
}

/** A heading inside an ask card or a post, below the page's own `h1` and the captions:
 * `#` is an `h3`, `##` an `h4`, `###` an `h5`, deeper ones `h6`; the written level stays
 * in the class, so the card's sizes follow it. Its text is inline Markdown. */
function renderHeading(level: number, text: string, key: number, refs: PostRefs | null): ReactNode {
  const className = `md__h md__h${level}`
  const body = inline(text, [], refs)
  if (level === 1) return <h3 key={key} className={className}>{body}</h3>
  if (level === 2) return <h4 key={key} className={className}>{body}</h4>
  if (level === 3) return <h5 key={key} className={className}>{body}</h5>
  return <h6 key={key} className={className}>{body}</h6>
}

/** The paragraph's lines, the written line breaks kept as `<br>`. */
function withBreaks(lines: string[], refs: PostRefs | null): ReactNode[] {
  return lines.map((line, i) => (
    <Fragment key={i}>{i > 0 && <br />}{inline(line, [], refs)}</Fragment>
  ))
}

/* ---- inline ---- */

type Found = { from: number; at: number }

type Mark = "**" | "*" | "~~"

const TAG = { "**": "strong", "*": "em", "~~": "del" } as const

type Scan = {
  s: string
  i: number
  text: string
  out: ReactNode[]
  inside: Mark[]            // the marks this text already stands in: none nests in itself
  noRun: Set<number>        // backtick run lengths that have no closing run left
  noClose: Set<Mark>        // marks with no closing delimiter left
  found: Map<string, Found> // the nearest `]` last found, and from where
  target: Found             // the last `](`'s position (from) and its target's closing `)` (at)
  refs: PostRefs | null     // the posts behind the ids this text may link (#1624)
}

/** One line's inline Markdown: escapes, code spans, emphasis, links and images. */
function inline(s: string, inside: Mark[] = [], refs: PostRefs | null = null): ReactNode[] {
  const sc: Scan = { s, i: 0, text: "", out: [], inside, noRun: new Set(), noClose: new Set(), found: new Map(), target: { from: -1, at: -1 }, refs }
  while (sc.i < s.length) {
    if (!step(sc)) sc.text += s[sc.i++]
  }
  flush(sc)
  return sc.out
}

function step(sc: Scan): boolean {
  const c = sc.s[sc.i]
  if (c === "\\") return escaped(sc)
  if (c === "`") return codeSpan(sc)
  if (c === "[") return link(sc, sc.i)
  if (c === "!" && sc.s[sc.i + 1] === "[") return link(sc, sc.i + 1)
  const mark = markAt(sc.s, sc.i)
  return mark !== null && !sc.inside.includes(mark) && emphasis(sc, mark)
}

/** The mark that could start at `j`: `**`, `~~` or one `*`. */
function markAt(s: string, j: number): Mark | null {
  if (s[j] === "*") return s[j + 1] === "*" ? "**" : "*"
  return s[j] === "~" && s[j + 1] === "~" ? "~~" : null
}

function flush(sc: Scan) {
  if (sc.text) emitText(sc, sc.text)
  sc.text = ""
}

/** A stretch of plain text, its post ids linked when the scan carries refs
 * (#1624): the id itself where the server named neither its post nor its lock. */
function emitText(sc: Scan, text: string): void {
  if (!sc.refs) {
    sc.out.push(<Fragment key={sc.out.length}>{running(text)}</Fragment>)
    return
  }
  const ids = new RegExp(NATS_POST_ID.source.slice(1, -1), "g")
  let last = 0
  let m: RegExpExecArray | null
  while ((m = ids.exec(text)) !== null) {
    if (m.index > last) sc.out.push(<Fragment key={sc.out.length}>{running(text.slice(last, m.index))}</Fragment>)
    sc.out.push(postLink(m[0], sc.refs, sc.out.length))
    last = m.index + m[0].length
  }
  if (last < text.length) sc.out.push(<Fragment key={sc.out.length}>{running(text.slice(last))}</Fragment>)
}

/** One post id as the console shows it (#1624): the speech bubble and
 * "robin, 12:58" of a post the reader may open, a click opens its thread —
 * the root's when the post is a reply, its own when it heads one; the
 * lock and `~home` of one they may not read, not clickable; a post the stream
 * no longer holds, a disturbance or a page past its bound stays the plain id.
 * `asWritten` is the decision's wording (ADR-015: "plain text exactly as
 * written, so what is approved is what was written"): the id stays word for
 * word and is itself the link, author and time only in the tooltip, the
 * locked one keeps its id beside the lock — nothing is ever replaced. */
function postLink(id: string, refs: PostRefs, key: number, asWritten = false): ReactNode {
  const info = refs.posts.get(id)
  if (info) {
    const name = authorShown(info.author, refs.cards)
    if (asWritten) return (
      <button type="button" key={key} className="md__post"
        title={`${authorTitle(info.author, refs.cards)}, ${clock(info.at)} · ${id}`}
        onClick={(e) => { e.stopPropagation(); refs.onOpen(info.rootId ?? id) }}>
        {id}
      </button>
    )
    return (
      <button type="button" key={key} className="md__post"
        title={`${id} · ${authorTitle(info.author, refs.cards)}`}
        onClick={(e) => { e.stopPropagation(); refs.onOpen(info.rootId ?? id) }}>
        {info.author.startsWith("hu:") && <PersonIcon label="person" />}
        <SpeechBubbleIcon size={11} label={`Thread, ${name.text}`} />
        {name.text}, {clock(info.at)}
      </button>
    )
  }
  const home = homeOf(id)
  if (home !== null && refs.locked.has(home)) return (
    <span key={key} className="md__post md__post--locked" title={`Members of ~${home} may read this post`}>
      <LockIcon />{asWritten ? id : `~${home}`}
    </span>
  )
  return <Fragment key={key}>{id}</Fragment>
}

/** One post id as the reader may open it (#796, #1624): the link with the
 * author's name and the time, the lock of a home the reader may not read, or
 * the plain id — `asWritten` keeps the id itself, for a decision's wording
 * (ADR-015). A click opens the thread and nothing around it: the ask's row
 * stays as it was. */
export function PostRef({ id, refs, asWritten = false }: { id: string; refs: PostRefs; asWritten?: boolean }) {
  return <>{postLink(id, refs, 0, asWritten)}</>
}

/** A text that is no Markdown — an ask's row (#796): its words as written,
 * only the post ids it names become links (#1624), never emphasis, code or a
 * link of their own. Every stretch of text goes through the gap marker
 * (running, #1692): a long run of spaces is named and takes no room, so a
 * title cannot push the row's own text out of sight. */
export function TextWithRefs({ text, refs = null }: { text: string; refs?: PostRefs | null }) {
  if (refs === null) return <>{running(text)}</>      // nothing resolved yet: the row stays text
  const out: ReactNode[] = []
  const ids = new RegExp(NATS_POST_ID.source.slice(1, -1), "g")
  let at = 0
  let m: RegExpExecArray | null
  while ((m = ids.exec(text)) !== null) {
    if (m.index > at) out.push(<Fragment key={out.length}>{running(text.slice(at, m.index))}</Fragment>)
    out.push(postLink(m[0], refs, out.length))
    at = m.index + m[0].length
  }
  if (out.length === 0) return <>{running(text)}</>      // no id named: the row stays text
  if (at < text.length) out.push(<Fragment key={out.length}>{running(text.slice(at))}</Fragment>)
  return <>{out}</>
}

function emit(sc: Scan, node: ReactNode) {
  flush(sc)
  sc.out.push(node)
}

/** A backslash before a character that would otherwise be markup here (a
 * backslash, backtick, `*`, `[`, `]` or `!`) makes it plain; every other
 * backslash stays, so `C:\_tmp` keeps its own. */
function escaped(sc: Scan): boolean {
  const ch = sc.s[sc.i + 1]
  if (ch === undefined || !"\\`*[]!".includes(ch)) return false
  sc.text += ch
  sc.i += 2
  return true
}

function runLength(s: string, at: number): number {
  let n = at
  while (n < s.length && s[n] === "`") n++
  return n - at
}

/** The next run of exactly k backticks at or after `from`, or -1. */
function findRun(s: string, from: number, k: number): number {
  let j = s.indexOf("`", from)
  while (j >= 0) {
    const n = runLength(s, j)
    if (n === k) return j
    j = s.indexOf("`", j + n)
  }
  return -1
}

/** Just past the code span whose opening run starts at j, or just past that run
 * when it has no closing run (then the run is plain text). */
function pastCode(sc: Scan, j: number): number {
  const k = runLength(sc.s, j)
  const close = sc.noRun.has(k) ? -1 : findRun(sc.s, j + k, k)
  if (close >= 0) return close + k
  sc.noRun.add(k)
  return j + k
}

/** `code`: its content verbatim, nothing inside it is markup. */
function codeSpan(sc: Scan): boolean {
  const k = runLength(sc.s, sc.i)
  const end = pastCode(sc, sc.i)
  if (end === sc.i + k) {
    sc.text += sc.s.slice(sc.i, end)
    sc.i = end
    return true
  }
  let body = sc.s.slice(sc.i + k, end - k)
  if (body.length > 2 && body.startsWith(" ") && body.endsWith(" ") && body.trim() !== "") body = body.slice(1, -1)
  if (!sc.refs) emit(sc, <code key={sc.out.length}>{running(body)}</code>)
  else {
    // a code span's ids link like the text's (#1624) — a code block's never do
    flush(sc)
    const ids = new RegExp(NATS_POST_ID.source.slice(1, -1), "g")
    let last = 0
    let m: RegExpExecArray | null
    while ((m = ids.exec(body)) !== null) {
      if (m.index > last) sc.out.push(<code key={sc.out.length}>{running(body.slice(last, m.index))}</code>)
      sc.out.push(postLink(m[0], sc.refs, sc.out.length))
      last = m.index + m[0].length
    }
    if (last < body.length) sc.out.push(<code key={sc.out.length}>{running(body.slice(last))}</code>)
  }
  sc.i = end
  return true
}

const SPACE = /\s/u
const PUNCT = /[\p{P}\p{S}]/u

/** CommonMark's left-flanking delimiter run, by the characters just before and
 * after it (undefined: the line's start or end, which counts as white space):
 * not followed by white space, and not followed by punctuation unless preceded
 * by white space or punctuation. Right-flanking is its mirror image. */
function leftFlanking(before: string | undefined, after: string | undefined): boolean {
  if (after === undefined || SPACE.test(after)) return false
  return !PUNCT.test(after) || before === undefined || SPACE.test(before) || PUNCT.test(before)
}

/** The whole character (code point) starting at `at`, or undefined past the end. */
function charAt(s: string, at: number): string | undefined {
  const cp = s.codePointAt(at)
  return cp === undefined ? undefined : String.fromCodePoint(cp)
}

/** The whole character (code point) ending just before `at`, or undefined at the
 * start: a surrogate pair (an emoji) is read as one character, not its low half. */
function charBefore(s: string, at: number): string | undefined {
  const pair = at >= 2 ? s.codePointAt(at - 2) : undefined
  return pair !== undefined && pair > 0xffff ? String.fromCodePoint(pair) : s[at - 1]
}

// Where `*` and `~~` may open (the character before) and close (the one after).
const BEFORE = /[\s([{"'„“‚‘«»—–]/u
const AFTER = /[\s.,;:!?)\]}"'…“”‘’«»—–]/u
// What never follows an opening `*`: a glob (`*.py`, `*/`, `*_test.go`), `count(*)`.
const GLOB = /[\s*./\\_\-,;:)\]}]/u

/** Whether the mark at `j` may open. `**` by CommonMark's left-flanking rule; `*` and
 * `~~` only at a word's start, and not as `"*"`. */
function opensAt(s: string, j: number, mark: Mark): boolean {
  if (mark === "**") return leftFlanking(charBefore(s, j), charAt(s, j + 2))
  const before = charBefore(s, j)
  const after = charAt(s, j + mark.length)
  if (after === undefined || (before !== undefined && !BEFORE.test(before))) return false
  if (mark === "~~") return after !== "~" && !SPACE.test(after)
  return after !== before && !GLOB.test(after)
}

/** Whether the mark at `j` may close: right-flanking for `**`; `*` and `~~` only at a
 * word's end. */
function closesAt(s: string, j: number, mark: Mark): boolean {
  if (mark === "**") return leftFlanking(charAt(s, j + 2), charBefore(s, j))
  const before = charBefore(s, j)
  const after = charAt(s, j + mark.length)
  if (before === undefined || SPACE.test(before) || before === mark[0]) return false
  if (mark === "*" && before === "/") return false
  return after === undefined || AFTER.test(after)
}

/** Just past what starts at `j`: an escape, a code span, a whole link, else one
 * character. A mark inside any of them closes nothing, so no code and no link's
 * target is cut apart. */
function past(sc: Scan, j: number): number {
  const c = sc.s[j]
  if (c === "\\") return j + 2
  if (c === "`") return pastCode(sc, j)
  const paren = c === "[" ? linkEnd(sc, j) : -1
  return paren < 0 ? j + 1 : paren + 1
}

/** The closing mark at or after `from`; -1 when there is none left, -2 when another
 * opening of the same mark comes first (it pairs instead, as in CommonMark). */
function closeOf(sc: Scan, mark: Mark, from: number): number {
  for (let j = from; j < sc.s.length; j = past(sc, j)) {
    if (!sc.s.startsWith(mark, j) || (mark === "*" && !single(sc.s, j))) continue
    if (closesAt(sc.s, j, mark)) return j
    if (opensAt(sc.s, j, mark)) return -2
  }
  return -1
}

/** A `*` that is no part of a longer run. */
const single = (s: string, j: number) => s[j - 1] !== "*" && s[j + 1] !== "*"

/** **bold**, *italics* and ~~strikethrough~~: the content parsed again, without the
 * same mark. `rm logs/** but keep data/**`, `2 ** 10` and `*.py` stay text. */
function emphasis(sc: Scan, mark: Mark): boolean {
  if (sc.noClose.has(mark) || (mark === "*" && !single(sc.s, sc.i)) || !opensAt(sc.s, sc.i, mark)) return false
  const from = sc.i + mark.length
  const close = closeOf(sc, mark, from)
  if (close === -1) sc.noClose.add(mark)
  if (close <= from || unseen(sc.s.slice(from, close))) return false
  const Tag = TAG[mark]
  emit(sc, <Tag key={sc.out.length}>{inline(sc.s.slice(from, close), [...sc.inside, mark], sc.refs)}</Tag>)
  sc.i = close + mark.length
  return true
}

/** The nearest `ch` at or after `from`, cached so repeated searches stay linear. */
function nearest(sc: Scan, ch: string, from: number): number {
  const f = sc.found.get(ch)
  if (f && f.from <= from && (f.at < 0 || f.at >= from)) return f.at
  const at = sc.s.indexOf(ch, from)
  sc.found.set(ch, { from, at })
  return at
}

/** The `)` that closes the target after `](` at `close`, parentheses inside it
 * balanced, at most MAX_TARGET characters on; -1 for none. Kept for the last
 * `close`, since many `[` before one `](` all reach the same one. */
function targetEnd(sc: Scan, close: number): number {
  if (sc.target.from === close) return sc.target.at
  const end = Math.min(sc.s.length, close + 2 + MAX_TARGET)
  let depth = 0
  let at = -1
  for (let j = close + 2; j < end && at < 0; j++) {
    const ch = sc.s[j]
    if (ch === "(") depth++
    else if (ch === ")" && depth-- === 0) at = j
  }
  sc.target = { from: close, at }
  return at
}


/** The `)` that ends the link whose `[` is at `open`, or -1 when it is none. A label
 * holding a `[` is no link: a linked image stays its source. */
function linkEnd(sc: Scan, open: number): number {
  const close = nearest(sc, "]", open + 1)
  if (close < 0 || close - open > MAX_LABEL || sc.s[close + 1] !== "(") return -1
  if (sc.s.slice(open + 1, close).includes("[")) return -1
  return targetEnd(sc, close)
}

/** [label](target) and ![alt](src), with `open` at the `[`. A link becomes an
 * anchor only for a safe target (safeHref). A refused link and every image show
 * their whole source as text, so no target is hidden from the reader. */
function link(sc: Scan, open: number): boolean {
  const paren = linkEnd(sc, open)
  if (paren < 0) return false
  const close = nearest(sc, "]", open + 1)
  const href = open === sc.i ? safeHref(sc.s.slice(close + 2, paren).trim()) : null
  if (href) emit(sc, anchor(sc.s.slice(open + 1, close), href, sc.out.length))
  else sc.text += sc.s.slice(sc.i, paren + 1)
  sc.i = paren + 1
  return true
}

/** The server's set of control, invisible and direction characters, range for
 * range: `natsbus._CARD_CONTROL` in mcp/src/choirbus/natsbus.py.
 * A change to one is a change to both (markdown.test.tsx compares them). */
export const CARD_CONTROL = String.raw`\u0000-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\ufff9-\ufffb\ud800-\udfff\u{e0000}-\u{e007f}`

/** Invisible and direction characters dropped from a label, so it cannot turn
 * the target printed beside it around: the server's set (CARD_CONTROL) and the
 * other format characters, fillers and selectors (combining grapheme joiner,
 * Hangul fillers, Khmer inherent vowels, Mongolian variation selectors, the rest
 * of U+2060-206F, variation selectors, musical format characters, and the
 * variation selectors supplement with the rest of the tag plane to U+E0FFF). */
const INVISIBLE = new RegExp(`[${CARD_CONTROL}` +
  String.raw`\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2060-\u206f\u3164\ufe00-\ufe0f\uffa0\u{1d173}-\u{1d17a}\u{e0080}-\u{e0fff}]`, "gu")

/** The anchor always shows where it goes: the label, then the full target in
 * parentheses; an empty label is the target itself. Label and target are each
 * isolated from the text around them (markdown.css), and the target is the
 * anchor's title too. */
function anchor(label: string, href: string, key: number): ReactNode {
  const shown = label.replace(INVISIBLE, "").trim()
  return (
    <Fragment key={key}>
      <a href={href} title={href} rel="noopener noreferrer" target="_blank" className="md__label">{running(shown || href)}</a>
      {shown && <span className="md__target"> (<span className="md__url">{href}</span>)</span>}
    </Fragment>
  )
}
