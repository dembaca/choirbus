import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"
import { all, dom, elements, has, readText, textOf, type El } from "../testDom"
import { drawable, parseCall, write, type Call, type Value } from "../trust/promptCall"
import { CallLine, CallNote, CallView, NOTE, NOTE_HASH, NOTE_SHORT, Parsed, RawFold, Says, Unparsed } from "./promptDraw"
import type { Shown } from "./promptRecord"

// RT-6.43 step 15, ADR-022's amendment of 2026-12-23, point 11, as added to on 2026-12-26 (#1680): every name and
// value of a call is drawn, and two different calls never look the same. Each drawing is read back here from the
// elements on the page, by what a person sees of them, and must give the signed text again.

const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/permission-call.json", import.meta.url)), "utf8")) as {
  written: { why: string; call: string }[]; offers: { why: string; tool: string; call: string | null }[] }

const callOf = (text: string): Call | null => {
  const call = parseCall(text)
  return call !== null && drawable(call) ? call : null
}
const markup = (tool: string, call: Call): string => renderToStaticMarkup(<CallView tool={tool} call={call} />)
const shown = (tool: string, raw: string, description = ""): Shown => ({ tool, raw, description, call: callOf(raw), cut: false })

const EMPTY: Record<string, Value> = { "empty text": { kind: "text", text: "" }, "empty list": { kind: "list", items: [] },
  "empty object": { kind: "object", pairs: [] } }

function valueOf(el: El): Value {
  const quoted = elements(el).filter((c) => has(c, "prompts__quote")).map(textOf)
  const [seen, ...more] = elements(el).filter((c) => !has(c, "prompts__quote"))
  expect([more, quoted.join("")]).toEqual([[], quoted.length ? "\"\"" : ""])
  if (seen.tag === "dl") return rowsOf(seen)
  if (has(seen, "prompts__none")) return EMPTY[textOf(seen)]
  if (has(seen, "prompts__literal")) return { kind: "literal", text: textOf(seen) }
  return { kind: "text", text: readText(seen) }
}

function rowsOf(dl: El): Value {
  const pairs = elements(dl).map((row): [string, Value] => {
    const [name, value] = elements(row)
    expect([name.tag, value.tag]).toEqual(["dt", "dd"])
    return [textOf(name), valueOf(value)]
  })
  if (!/^\d/.test(pairs[0][0])) return { kind: "object", pairs }
  expect(pairs.map(([n]) => n)).toEqual(pairs.map((_, i) => String(i + 1)))
  return { kind: "list", items: pairs.map(([, v]) => v) }
}

/** The call as the page shows it. */
function undraw(html: string): string {
  const pairs = elements(dom(html)).flatMap((el): [string, Value][] => {
    if (has(el, "prompts__command")) return [["command", valueOf(el)]]
    const rows = rowsOf(el)
    return rows.kind === "object" ? rows.pairs : []
  })
  return write({ kind: "object", pairs })
}

const VALUES = ["true", '"true"', '"\\"true\\""', "null", '"null"', "1", "1.00", '"1"', "-0", "0", "1e400", '""', '" "', '" a"', '"a "',
  '"a"', '"a\\nb  2"', '"a b  2"', '"a\\\\nb"', '"U+202E"', '"\u202e"', '"1 space"', '"empty text"', '"empty list"', "[]", "{}", '["a"]',
  '{"a":"a"}', '[["a"]]', '["a","b"]', '["a, b"]', '"[]"', '"\u0430"', '"\\t"', '"a         b"', '"a        b"',
  // beside build.py's: what only the product's drawing marks, and quotes around quotes
  '"\\""', '"\\"\\""', '"a\\"b"', '"\u2800"', '"\u3164"', '"\u00a0"', '"u\u0308"', '"\u00fc"', '"\\u0000"', '"\u007f"', '"U+007F"',
  '"<b>a</b>"', '"&lt;b&gt;"', '{"a":"a","b":"b"}', '[{"a":"a"},{"b":"b"}]', '[["a"],"b"]', '[["a","b"]]', '"1 \\n2 a"', "false", '"false"',
  '{"a":{}}', '{"a":[]}', "[[]]", "[{}]", '["1"]', "[1]", '"1e4"', '"1x"', '"-"', '"-1"', "-1"]
const twins = (key: string): string[] => [...VALUES.map((v) => `{"${key}":${v}}`),
  `{"${key}":"a","b":"2"}`, `{"b":"2","${key}":"a"}`, `{"${key}":"a","b":2}`, `{"${key}":"a","b":"2","c":""}`]

describe("RT-6.43 a drawn call is the signed one", () => {
  it.each([["Bash", "command"], ["mcp__x__y", "a"]])("near-identical calls of %s are each read back, and no two look alike", (tool, key) => {
    const seen = new Map<string, string>()
    for (const text of twins(key)) {
      const html = markup(tool, callOf(text)!)
      expect(undraw(html)).toBe(text)
      expect(seen.get(html), text).toBeUndefined()
      seen.set(html, text)
    }
    expect(seen.size).toBe(VALUES.length + 4)
  })

  it("they differ without their colours too, for who sees none", () => {
    const plain = twins("a").map((text) => markup("x", callOf(text)!)
      .replace(/<span class="prompts__(?:literal|quote)">([^<]*)<\/span>|<\/?bdo[^>]*>/g, "$1"))
    expect(new Set(plain).size).toBe(plain.length)
  })

  it("nothing is left out of a call with many arguments, long texts and long lists", () => {
    const many = Array.from({ length: 60 }, (_, i) => `"n${i}":${i % 2 ? i : `"${"word ".repeat(i)}x"`}`)
    for (const text of [`{${many.join(",")}}`, `{"command":"${"x y ".repeat(900)}z",${many.slice(0, 20).join(",")}}`,
      `{"l":[${Array.from({ length: 80 }, (_, i) => i).join(",")}]}`]) expect(undraw(markup("Bash", callOf(text)!))).toBe(text)
  })

  const vectors = [...V.written.map((c) => ({ ...c, tool: "mcp__x__y" })), ...V.offers].filter((c) => c.call && c.call !== "{}")
  it.each(vectors.map((c) => [c.why, c] as const))("read back: %s", (_why, c) => {
    const call = callOf(c.call!)
    if (call === null) return expect(parseCall(c.call!) !== null && !drawable(parseCall(c.call!)!)).toBe(true)
    expect(undraw(markup(c.tool, call))).toBe(c.call)
  })

  it("no two calls of the vectors look alike, and nearly all are drawn", () => {
    const drawn = vectors.map((c) => [`${c.tool} ${c.call}`, callOf(c.call!), c.tool] as const).filter(([, call]) => call !== null)
    expect(new Set(drawn.map(([, call, tool]) => `${tool} ${markup(tool, call!)}`)).size).toBe(new Set(drawn.map(([key]) => key)).size)
    expect(vectors.length - drawn.length).toBeLessThanOrEqual(4)   // a digit or a look-alike letter in a name, or too deep
  })

  it("a call is only text nodes: nothing in a name or value becomes markup", () => {
    const html = markup("x", callOf('{"a":"<img src=x onerror=alert(1)>","b":["</dd></div></dl><b>x</b>"],"c":"&lt;i&gt;"}')!)
    expect(new Set(all(dom(html), "prompts__args").flatMap((el) => elements(el).flatMap(elements)).map((el) => el.tag))).toEqual(new Set(["dt", "dd"]))
    expect(html).not.toMatch(/<(?:img|b|i)\b/)
    expect(undraw(html)).toContain("<img src=x onerror=alert(1)>")
  })

  it("every drawn text keeps its order against a right-to-left script", () => {
    const bdos = all(dom(markup("x", callOf('{"a":"שלום (1)","b":{"c":"x"}}')!)), "bdo")
    expect(bdos).toHaveLength(2)
    expect(bdos.every((b) => b.attrs.dir === "ltr" && has(b, "drawn"))).toBe(true)
  })

  it("a control, direction or invisible character never reaches the page as itself, in neither view", () => {
    const text = '{"a":"x\u202ey\u200bz\u2060\ufeff\u00ad\\u0000\\u001b\\n\\r\u0085\u2028\u00a0\u3164\u2800e\u0301\ue000"}'
    for (const html of [markup("x", callOf(text)!), renderToStaticMarkup(<RawFold shown={shown("x", text, text)} />)]) {
      expect(html).not.toMatch(/[\u0000-\u001f\p{Cc}\p{Cf}\p{Co}\p{Zl}\p{M}\p{Default_Ignorable_Code_Point}\u00a0\u2800]/u)
    }
  })
})

describe("RT-6.43 what is marked", () => {
  const marked = (html: string): string[] => all(dom(html), "drawn__far").map(textOf)

  it("Latin-1's letters and a few signs are quiet, every other character is marked", () => {
    const text = "Prüfung ÄÖÜßéøÿ · … § € ° × ÷ ¿ аb 漢 „x“ ‹5› ı"
    expect(marked(markup("x", callOf(JSON.stringify({ a: text }))!))).toEqual([..."×÷¿а漢„“‹›ı"])
  })

  it("Raw marks every character outside ASCII and is closed; its count is its own", () => {
    const html = renderToStaticMarkup(<RawFold shown={shown("Bash", '{"command":"mkdir prüfung-аblage"}', "für")} />)
    expect(marked(html)).toEqual(["ü", "а", "ü"])
    expect(html).toMatch(/^<details class="prompts__raw"><summary>Raw<\/summary>/)
    expect(all(dom(html), "prompts__far").map(textOf)).toEqual(["3 characters outside ASCII"])
    expect(all(dom(html), "bdo").map(readText)).toEqual(['{"command":"mkdir prüfung-аblage"}', "für"])
  })

  const counts = (html: string): string[] =>
    ["prompts__far", "prompts__hidden"].flatMap((name) => all(dom(html), name).map(textOf))
  const parsed = (raw: string, description = "") => renderToStaticMarkup(
    <Parsed shown={shown("x", raw, description)} call={callOf(raw)!} counted />)

  it("visible and hidden characters have a number each, and it is the number of their marks", () => {
    const text = '{"a":"für p\u0430y\u200bpal \u202eoc\u202c","b":["\u0430"]}'
    const drawings: [string, string[]][] = [
      [parsed(text, "e\u0301"), ["2 characters from another character set", "4 hidden characters"]],
      [renderToStaticMarkup(<RawFold shown={shown("x", text, "e\u0301")} />), ["3 characters outside ASCII", "4 hidden characters"]],
      [renderToStaticMarkup(<Unparsed shown={shown("x", text, "e\u0301")} counted />), ["3 characters outside ASCII", "4 hidden characters"]],
    ]
    for (const [html, said] of drawings) {
      expect(counts(html)).toEqual(said)
      expect(["drawn__far", "drawn__code"].map((name) => all(dom(html), name).length)).toEqual(said.map((s) => parseInt(s, 10)))
    }
  })

  it("one kind alone is one line, and a control character of ASCII is a hidden one", () => {
    expect(counts(parsed('{"a":"x\\u001by"}'))).toEqual(["1 hidden character"])
    expect(counts(parsed('{"a":"x"}', "one\ntwo\u007f"))).toEqual(["2 hidden characters"])
    expect(counts(parsed('{"a":"\u0430"}'))).toEqual(["1 character from another character set"])
    expect(counts(parsed('{"a":"für  12 spaces' + " ".repeat(12) + 'x"}'))).toEqual([])
  })
})

describe("RT-6.43 the words beside a call", () => {
  const says = (tool: string, description: string) => dom(renderToStaticMarkup(<Says shown={shown(tool, '{"a":1}', description)} />))

  it("the agent's words are named as such, an MCP server's help text as the tool's; none is ever hidden", () => {
    expect(textOf(says("Bash", "Run the tests"))).toBe("Agent intent: Run the tests")
    expect(textOf(says("mcp__x__y", "Adds a comment"))).toBe("Tool: Adds a comment")
    expect(elements(says("Bash", ""))).toEqual([])
    expect(textOf(says("Bash", " a\n"))).toBe("Agent intent: 1 spaceaU+000A")
  })

  it("the note stands only where a value holds a space or a #", () => {
    const note = (raw: string) => textOf(dom(renderToStaticMarkup(<CallNote shown={shown("Bash", raw)} />)))
    expect(note('{"command":"ls","timeout":5}')).toBe("")
    expect(note('{"command":"ls -l"}')).toBe(NOTE_SHORT + NOTE)
    expect(note('{"command":"ls","b":["x#y"]}')).toBe(NOTE_HASH + NOTE)
    expect(note('{"a":{"b":"x # y"}}')).toBe(`${NOTE_SHORT} ${NOTE_HASH}${NOTE}`)
    expect(note('{"a b":"#"}')).toBe(`${NOTE_SHORT} ${NOTE_HASH}${NOTE}`)   // not drawable: judged by its text
  })

  it("an answered call is one line", () => {
    const line = (tool: string, raw: string) => textOf(dom(renderToStaticMarkup(<CallLine shown={shown(tool, raw)} />)))
    expect(line("Bash", '{"command":"mkdir a","timeout":1}')).toBe("mkdir a")
    expect(line("mcp__x__y", '{"a":"b c","d":[1,"e"]}')).toBe('a b c d [1,"e"]')
    expect(line("Bash", "ls -la")).toBe("ls -la")
    expect(renderToStaticMarkup(<CallLine shown={shown("Bash", '{"command":"a\\nb"}')} />)).not.toContain("<br")
  })
})

describe("RT-6.43 the drawing's stylesheet", () => {
  const css = sourceText("ui/promptDraw.css")

  it("cuts, hides and scrolls nothing of a call", () => {
    expect(css).not.toMatch(/overflow(?:-[xy])?:|text-overflow|line-clamp|max-height|display: none|visibility|white-space: nowrap|opacity/)
    for (const sel of [".prompts__command {", ".prompts__arg dd {", ".prompts__says .drawn {"]) {
      expect(css.slice(css.indexOf(sel), css.indexOf("}", css.indexOf(sel)))).toContain("white-space: break-spaces")
    }
  })

  it("writes the command and the values in the size of the page's text (#1691), on a phone too", () => {
    const size = /^body \{[^}]*font: (\d+px)\//m.exec(sourceText("app.css"))?.[1]
    expect(css).toContain(`.prompts__command {\n  margin: 10px 0 0;\n  font: 400 ${size}/1.5 var(--mono);`)
    expect(css).toMatch(new RegExp(`\\.prompts__arg dd \\{[^}]*font-size: ${size};`))
    expect(css.slice(css.indexOf("@container"))).not.toContain("font")
  })

  it("sets no colour of its own: the tokens hold in both themes", () => {
    expect(css).not.toMatch(/#[0-9a-f]{3,8}\b|rgba?\(/i)
  })

  it("puts a name above its value on a phone", () => {
    expect(css).toMatch(/@container \(max-width: 460px\)[\s\S]*display: block/)
  })
})
