/* Colours for a bash or sh command in an ask's decision (#1691). It only says which colour a
 * stretch gets: the stretches joined are the command again, character for character. It is not
 * a shell parser. A person may skip what looks like a comment or a string, so at anything it
 * does not fully follow (a heredoc, `$(`, backticks, `$'`, any `${…}` beyond a name, a
 * parenthesis, a line continuation, a quote that is never closed) it stops, and the rest stays
 * uncoloured. A mistake of it can give text a wrong colour, never change, add or drop any. */

export type Token = { kind: "plain" | "comment" | "string" | "var" | "command"; text: string }

interface State { wordStart: boolean; cmdPos: boolean }
type Rule = [RegExp, (text: string, state: State) => Token["kind"]]

/** Where the colouring stops. */
const STOP = /\\\r?\n|<<|=~|[`()]|\$['([]|\$\{(?!(?:[A-Za-z_]\w*|[#?@*0-9])\})/y

const inWord = (s: State, kind: Token["kind"] = "plain"): Token["kind"] => {
  s.wordStart = s.cmdPos = false
  return kind
}

const RULES: Rule[] = [
  [/'[^']*'/y, (_, s) => inWord(s, "string")],
  // nothing in double quotes that runs or nests: else no match, and the quote stops the colouring
  [/"(?:[^"\\`$]|\\[^\r\n]|\$(?![(['\\{])|\$\{(?:[A-Za-z_]\w*|[#?@*0-9])\})*"/y, (_, s) => inWord(s, "string")],
  [/\$(?:\{(?:[A-Za-z_]\w*|[#?@*0-9])\}|[A-Za-z_]\w*|[#?@*$!0-9-])/y, (_, s) => inWord(s, "var")],
  [/\\[^\r\n]/y, (_, s) => inWord(s)],
  // only a space, a tab and a newline part words for the shell, no other white space
  [/[ \t]+/y, (_, s) => { s.wordStart = true; return "plain" }],
  [/\n/y, (_, s) => { s.wordStart = s.cmdPos = true; return "plain" }],
  [/[<>]&?/y, (_, s) => inWord(s)],
  [/[;|&]+/y, (_, s) => { s.wordStart = false; s.cmdPos = true; return "plain" }],
  [/[^ \t\n'"\\$;|&<>#`()=][^ \t\n'"\\$;|&<>#`()]*/y, (word, s) => {
    const command = s.cmdPos && s.wordStart && !word.includes("=")
    return inWord(s, command ? "command" : "plain")
  }],
]

const at = (rule: RegExp, src: string, i: number): string | null => {
  rule.lastIndex = i
  return rule.exec(src)?.[0] ?? null
}

/** The token at `i`, or null where the colouring stops. */
function next(src: string, i: number, state: State): Token | null {
  if (at(STOP, src, i) !== null) return null
  // a `#` starts a comment only where a word starts; after `;` or `|` it stays uncoloured
  const comment = state.wordStart ? at(/#[^\n]*/y, src, i) : null
  if (comment !== null) return { kind: "comment", text: comment }
  for (const [rule, kindOf] of RULES) {
    const text = at(rule, src, i)
    if (text !== null) return { kind: kindOf(text, state), text }
  }
  if (src[i] === "'" || src[i] === '"') return null
  return { kind: inWord(state), text: src[i] }
}

export function shellTokens(src: string): Token[] {
  // a script that turns comments off makes every `#` run
  if (src.includes("interactive_comments")) return [{ kind: "plain", text: src }]
  const out: Token[] = []
  const state: State = { wordStart: true, cmdPos: true }
  let i = 0
  while (i < src.length) {
    const token = next(src, i, state) ?? { kind: "plain", text: src.slice(i) }
    out.push(token)
    i += token.text.length
  }
  return out
}
