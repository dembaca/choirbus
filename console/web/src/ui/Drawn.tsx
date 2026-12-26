// Untrusted text of a permission prompt, drawn so that the person reads what is there (ADR-022's amendment of
// 2026-12-23, point 11): every control, format and direction character, every unusual space and everything else
// that is not seen or lies over its neighbour is an element of its own that shows its number, never the
// character; a run of more than 8 spaces shows its count; a character outside ASCII is marked. Nothing is
// left out: the drawn pieces of a text, joined, are that text (PermissionPrompts.test.tsx holds it).
import type { ReactNode } from "react"

/** Never drawn as itself: controls, format and direction characters, surrogates, private and unassigned ones,
 * line and paragraph separators, spaces other than U+0020, combining marks (they lie over the letter before),
 * what a browser may draw as nothing, and the blank braille pattern. */
export const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}\p{M}\p{Default_Ignorable_Code_Point}\u2800]/u
export const SPACES_MAX = 8

export type Piece =
  | { kind: "plain"; text: string }
  | { kind: "far"; text: string }      // one visible character outside ASCII
  | { kind: "code"; text: string }     // one character shown by its number
  | { kind: "spaces"; text: string }   // more than 8 spaces

const kindOf = (ch: string): "plain" | "far" | "code" => {
  if (ch === " ") return "plain"
  if (HIDDEN.test(ch)) return "code"
  return ch.codePointAt(0)! > 0x7e ? "far" : "plain"
}

export function pieces(text: string): Piece[] {
  const out: Piece[] = []
  let plain = ""
  const flush = () => {
    if (plain) out.push({ kind: "plain", text: plain })
    plain = ""
  }
  for (const [run] of text.matchAll(/ +|[^ ]/gu)) {
    if (run.length > SPACES_MAX && run.startsWith(" ")) {
      flush()
      out.push({ kind: "spaces", text: run })
      continue
    }
    const kind = run.startsWith(" ") ? "plain" : kindOf(run)
    if (kind === "plain") plain += run
    else {
      flush()
      out.push({ kind, text: run })
    }
  }
  flush()
  return out
}

/** How many characters of these texts are outside ASCII. */
export function outsideAscii(...texts: string[]): number {
  return texts.reduce((n, t) => n + [...t].filter((ch) => ch.codePointAt(0)! > 0x7f).length, 0)
}

const hex = (ch: string): string => ch.codePointAt(0)!.toString(16).toUpperCase().padStart(4, "0")

function drawn(p: Piece, i: number): ReactNode {
  switch (p.kind) {
    case "plain": return p.text
    case "far": return <span key={i} className="drawn__far" title={`U+${hex(p.text)}`}>{p.text}</span>
    case "code": return <span key={i} className="drawn__code" data-cp={hex(p.text)}>U+{hex(p.text)}</span>
    case "spaces": return <span key={i} className="drawn__spaces" data-spaces={p.text.length}>{p.text.length} spaces</span>
  }
}

/** The text, in the order of its characters: no direction rule reorders it (`bdo` overrides them, so that
 * letters of a right-to-left script cannot move what stands beside them). */
export function Drawn({ text }: { text: string }) {
  return <bdo dir="ltr" className="drawn">{pieces(text).map(drawn)}</bdo>
}
