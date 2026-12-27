// The call of a permission prompt, read for the page's drawing (RT-6.43 step 15; ADR-022's amendment of
// 2026-12-23, point 11, as added to on 2026-12-26; #1680). What is signed is never this but the text as it came
// (verdict.ts). So the reader is strict: it takes exactly the form the host writes (`promptoffer.write`), and
// the call written out again must be the very text. Anything else is no call: the page then draws the text as
// it is and offers no "Allow", since no host sends one.

/** One value. A number, `true`, `false` and `null` keep how they were written. */
export type Value =
  | { kind: "text"; text: string }
  | { kind: "literal"; text: string }
  | { kind: "list"; items: Value[] }
  | Call
/** An object; its names in the order they came (a JavaScript object would move `"1"` to the front). */
export interface Call { kind: "object"; pairs: [string, Value][] }

const READ_DEPTH = 32    // the host's own limit (promptoffer.DEPTH_MAX)
const DRAWN_DEPTH = 4    // deeper, the rows of a phone hold no value any more
const NAME = /^[A-Za-z_][A-Za-z0-9_.-]{0,63}$/

const STRING = /"(?:[^"\\\u0000-\u001f]|\\(?:["\\bfnrt]|u[0-9a-f]{4}))*"/y
const LITERAL = /-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false|null/y

class NoCall extends Error {}

class Reader {
  private at = 0
  private readonly text: string
  private readonly gap: string

  constructor(text: string, gap: string) {
    this.text = text
    this.gap = gap
  }

  whole(): Value {
    const value = this.value(0)
    if (this.at !== this.text.length) throw new NoCall("something after the call")
    return value
  }

  private value(depth: number): Value {
    if (this.take("{")) return this.object(depth)
    if (this.take("[")) return this.list(depth)
    if (this.text[this.at] === "\"") return { kind: "text", text: this.string() }
    return { kind: "literal", text: this.token(LITERAL) }
  }

  private object(depth: number): Call {
    const pairs: [string, Value][] = []
    this.each("}", depth, () => {
      const name = this.string()
      if (pairs.some(([held]) => held === name)) throw new NoCall("a name twice")
      this.need(":" + this.gap)
      pairs.push([name, this.value(depth + 1)])
    })
    return { kind: "object", pairs }
  }

  private list(depth: number): Value {
    const items: Value[] = []
    this.each("]", depth, () => { items.push(this.value(depth + 1)) })
    return { kind: "list", items }
  }

  private each(end: string, depth: number, one: () => void): void {
    if (depth >= READ_DEPTH) throw new NoCall("nested too deep")
    if (this.take(end)) return
    do one()
    while (this.take("," + this.gap))
    this.need(end)
  }

  private string(): string {
    return JSON.parse(this.token(STRING)) as string
  }

  private token(form: RegExp): string {
    form.lastIndex = this.at
    const found = form.exec(this.text)
    if (found === null) throw new NoCall("no JSON")
    this.at += found[0].length
    return found[0]
  }

  private take(part: string): boolean {
    const there = this.text.startsWith(part, this.at)
    if (there) this.at += part.length
    return there
  }

  private need(part: string): void {
    if (!this.take(part)) throw new NoCall("no JSON")
  }
}

/** A value in the host's form again. `gap` stands after each comma and colon: none in a signed call. */
export function write(value: Value, gap = ""): string {
  switch (value.kind) {
    case "text": return JSON.stringify(value.text)
    case "literal": return value.text
    case "list": return `[${value.items.map((v) => write(v, gap)).join("," + gap)}]`
    case "object": return `{${value.pairs.map(([n, v]) => `${JSON.stringify(n)}:${gap}${write(v, gap)}`).join("," + gap)}}`
  }
}

function read(text: string, gap: string): Value | null {
  try {
    return new Reader(text, gap).whole()
  } catch (error: unknown) {
    if (error instanceof NoCall) return null
    throw error
  }
}

/** The call a text holds, or null: only an object with arguments that, written again, is this very text. */
export function parseCall(text: string, gap = ""): Call | null {
  const value = read(text, gap)
  if (value?.kind !== "object" || value.pairs.length === 0) return null
  return write(value, gap) === text ? value : null
}

/** Whether every name can stand beside its value and be told from every other one: plain ASCII names, which
 * start with no digit (a list's items are numbered), and few levels. */
export function drawable(value: Value, depth = 0): boolean {
  if (depth > DRAWN_DEPTH) return false
  if (value.kind === "object") return value.pairs.every(([n, v]) => NAME.test(n) && drawable(v, depth + 1))
  return value.kind !== "list" || value.items.every((v) => drawable(v, depth + 1))
}

/** The text of the argument `name` where `at` is its place, else null. */
export function textAt(call: Call, at: number, name: string): string | null {
  const [held, value] = call.pairs[at] ?? ["", null]
  return held === name && value?.kind === "text" ? value.text : null
}

/** The command of a `Bash` call that starts with one, else null: such a call has its rows. */
export const commandOf = (tool: string | null, call: Call): string | null =>
  tool === "Bash" ? textAt(call, 0, "command") : null

/** Every text among a value's arguments. */
export function textsOf(value: Value): string[] {
  switch (value.kind) {
    case "text": return [value.text]
    case "literal": return []
    case "list": return value.items.flatMap(textsOf)
    case "object": return value.pairs.flatMap(([, v]) => textsOf(v))
  }
}
