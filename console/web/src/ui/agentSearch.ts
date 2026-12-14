// The Agents page's search box: plain words, plus three kinds of term (0.120.0, RT-6.43).
//   version<=0.119.0   a numeric x.y.z comparison (<, <=, =, >=, >); an agent whose version
//                      is not stated or not x.y.z never matches one
//   harness:claude     the harness id or its label, as a substring
//   model:sonnet*      the model, case-insensitive; the pieces between `*` in this order, anywhere in it
//                      (no `*`: a substring)
// Every term and every word must hold (AND). A malformed term counts as a plain word, so it
// filters; it never raises an error.
import type { AgentCard } from "../api/types"
import { harnessLabel } from "./agents"

type Triple = [number, number, number]
type Cmp = "<" | "<=" | "=" | ">=" | ">"

const VERSION_TERM = /^version(<=|>=|<|>|=)v?(\d+)\.(\d+)\.(\d+)$/
const VERSION_IN = /(\d+)\.(\d+)\.(\d+)/

function versionOf(text: string): Triple | null {
  const m = VERSION_IN.exec(text)
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null
}

function compare(a: Triple, b: Triple): number {
  for (let i = 0; i < 3; i++) if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1
  return 0
}

function holds(op: Cmp, c: number): boolean {
  return op === "<" ? c < 0 : op === "<=" ? c <= 0 : op === "=" ? c === 0 : op === ">=" ? c >= 0 : c > 0
}

/** `pattern` against `text`, both lower case: the pieces between the `*` must occur in this order,
 * anywhere in the text (so `sonnet*` and `sonnet` alike hold for "claude-sonnet-5"); no `*` is a
 * substring. Linear: no regular expression, so a long pattern cannot hang the page. */
export function wildcard(pattern: string, text: string): boolean {
  let at = 0
  for (const part of pattern.split("*")) {
    if (part === "") continue
    const i = text.indexOf(part, at)
    if (i < 0) return false
    at = i + part.length
  }
  return true
}

/** Whether one term of the search holds for the card; `plain` judges a plain word. */
export function termHolds(card: AgentCard, term: string, plain: (word: string) => boolean): boolean {
  const v = VERSION_TERM.exec(term)
  if (v) {
    const have = versionOf(card.version)
    return have !== null && holds(v[1] as Cmp, compare(have, [Number(v[2]), Number(v[3]), Number(v[4])]))
  }
  if (term.startsWith("harness:") && term.length > 8) {
    const want = term.slice(8)
    return card.harness !== null && (card.harness.toLowerCase().includes(want)
      || harnessLabel(card.harness).toLowerCase().includes(want))
  }
  if (term.startsWith("model:") && term.length > 6) return wildcard(term.slice(6), card.model.toLowerCase())
  return plain(term)
}
