import { describe, expect, it } from "vitest"
import { sourceText } from "./sourceText"

// WCAG AA (4.5:1) for the text tokens of app.css on the surfaces they sit on, in both
// themes (the DG-I restyle). The tokens are read from the stylesheet itself.

const css = sourceText("app.css").replace(/\/\*[\s\S]*?\*\//g, "")

type Rgba = [number, number, number, number]

function block(head: string): Record<string, string> {
  const start = css.indexOf(head + " {")
  if (start < 0) throw new Error(`no block ${head}`)
  const body = css.slice(css.indexOf("{", start) + 1, css.indexOf("\n}", start))
  const out: Record<string, string> = {}
  for (const m of body.matchAll(/--([\w-]+):\s*([^;]+);/g)) out[m[1]] = m[2].trim()
  return out
}

const light = block(":root")
const dark = { ...light, ...block(':root[data-theme="dark"]') }
// the prefers-color-scheme copy of the dark tokens must say the same as the toggle's
const darkMedia = block(':root:not([data-theme="light"])')

function parse(value: string, theme: Record<string, string>): Rgba {
  const v = value.trim()
  const ref = v.match(/^var\(--([\w-]+)\)$/)
  if (ref) return parse(theme[ref[1]], theme)
  const hex = v.match(/^#([0-9a-f]{6})$/i)
  if (hex) {
    const n = parseInt(hex[1], 16)
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255, 1]
  }
  const rgba = v.match(/^rgba?\(([^)]+)\)$/)
  if (rgba) {
    const p = rgba[1].split(",").map((s) => parseFloat(s))
    return [p[0], p[1], p[2], p[3] ?? 1]
  }
  const mix = v.match(/^color-mix\(in srgb,\s*(.+?)\s+(\d+)%,\s*(.+)\)$/)
  if (mix) {
    const a = parse(mix[1], theme)
    const b = parse(mix[3], theme)
    const w = parseInt(mix[2], 10) / 100
    return [0, 1, 2].map((i) => a[i] * w + b[i] * (1 - w)).concat([1]) as Rgba
  }
  throw new Error(`cannot read colour ${value}`)
}

/** A colour over a backdrop (alpha composited). */
function over(fg: Rgba, bg: Rgba): Rgba {
  const a = fg[3]
  return [0, 1, 2].map((i) => fg[i] * a + bg[i] * (1 - a)).concat([1]) as Rgba
}

function luminance(c: Rgba): number {
  const [r, g, b] = c.slice(0, 3).map((x) => {
    const s = x / 255
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function ratio(fg: Rgba, bg: Rgba): number {
  const [hi, lo] = [luminance(fg), luminance(bg)].sort((a, b) => b - a)
  return (hi + 0.05) / (lo + 0.05)
}

/** The text token on a surface; a translucent surface lies over `ground`. */
function check(theme: Record<string, string>, fg: string, bg: string, ground = "surface") {
  const base = parse(`var(--${ground})`, theme)
  const surface = over(parse(`var(--${bg})`, theme), base)
  const text = over(parse(`var(--${fg})`, theme), surface)
  return ratio(text, surface)
}

const PAIRS: [string, string, string?][] = [
  ["text", "bg"], ["text", "surface"], ["text", "surface-2"],
  ["muted", "bg"], ["muted", "surface"], ["muted", "surface-2"],
  ["accent", "bg"], ["accent", "surface"], ["accent", "surface-2"], ["accent", "accent-soft"],
  ["ask-text", "bg"], ["ask-text", "surface"], ["ask-text", "ask-bg"], ["ask-text", "surface-2"],
  ["task", "task-bg"], ["done", "done-bg"], ["gone", "gone-bg"], ["gone", "surface"],
  ["task", "task-bg", "surface-2"], ["done", "done-bg", "surface-2"], ["gone", "gone-bg", "surface-2"],
  ["ask-text", "ask-bg", "surface-2"],
  ["done", "surface"], ["task", "surface"],
  // a permission prompt's arguments (promptDraw.css), also in the row a link points at
  ["ink", "line", "surface"], ["task", "accent-soft"], ["muted", "accent-soft"], ["ink", "accent-soft"], ["danger", "accent-soft"],
  ["state-waiting", "surface"], ["muted", "idle-bg"], ["accent", "accent-soft"],
  ["on-btn", "btn"], ["on-ask", "ask-fill"], ["on-ask", "step-check"],
  ["on-step", "done"], ["on-step", "task"],
  // the bar's links are muted at rest and full white on the pill (hover, active)
  ["nav-text", "nav"], ["nav-muted", "nav"], ["nav-text", "nav-pill", "nav"],
]

/** A text token on its own translucent tint (`alpha`) over a ground. */
function onOwnTint(theme: Record<string, string>, fg: string, alpha: number, ground: string): number {
  const base = parse(`var(--${ground})`, theme)
  const [r, g, b] = parse(`var(--${fg})`, theme)
  const tint = over([r, g, b, alpha], base)
  return ratio(over(parse(`var(--${fg})`, theme), tint), tint)
}

describe("text contrast of the console's colour tokens (WCAG AA, 4.5:1)", () => {
  for (const [name, theme] of [["light", light], ["dark", dark]] as const) {
    it(`holds in ${name}`, () => {
      const low = PAIRS.map(([fg, bg, ground]) => ({ fg, bg, r: check(theme, fg, bg, ground) }))
        .filter((p) => p.r < 4.5)
        .map((p) => `${p.fg} on ${p.bg}: ${p.r.toFixed(2)}`)
      expect(low).toEqual([])
    })
  }

  // .pill--waiting: the state colour as text on its own 14 % tint (app.css), on a card and on a hovered row
  for (const [name, theme] of [["light", light], ["dark", dark]] as const) {
    it(`the waiting pill reads on a card and on a hovered row in ${name}`, () => {
      expect(onOwnTint(theme, "state-waiting", 0.14, "surface")).toBeGreaterThanOrEqual(4.5)
      expect(onOwnTint(theme, "state-waiting", 0.14, "surface-2")).toBeGreaterThanOrEqual(4.5)
    })
  }

  it("the dark tokens of the system preference are those of the toggle", () => {
    const toggled = block(':root[data-theme="dark"]')
    expect(darkMedia).toEqual(toggled)
  })
})
