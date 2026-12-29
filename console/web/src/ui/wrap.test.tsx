import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"
import { all, dom, readText, textOf } from "../testDom"
import { Decision } from "./Decision"
import { Calm, Drawn } from "./Drawn"
import { CallView } from "./promptDraw"
import { parseCall } from "../trust/promptCall"
import { Markdown } from "./markdown"
import { lineStarts } from "./wrap"

const COMMAND = "kubectl --context lab -n choirbus-production set image deployment/choirbus-console --record=false"

const boxed = (body: string) => all(dom(renderToStaticMarkup(<Decision text={"Run:\n```bash\n" + body + "```"} />)), "asks__cmd")[0]
const words = (el: ReturnType<typeof dom>) => all(el, "wrap-word").map(textOf)

describe("a command wraps at spaces only, and what wraps stands indented", () => {
  it("keeps each word with a hyphen or another sign whole, and every character of the call", () => {
    const el = boxed(`${COMMAND}\n  echo done\n`)
    expect(textOf(el)).toBe(`${COMMAND}\n  echo done\n`)
    expect(words(el).join(" ")).toBe("--context -n choirbus-production deployment/choirbus-console --record=false")
  })

  it("marks where each line of a box starts, and none within a named run of blank lines", () => {
    expect([...lineStarts("a\nb\n\nc\n")]).toEqual([0, 2, 4, 5])
    expect(all(boxed("a\nb\n\nc\n"), "wrap-start")).toHaveLength(4)
    // before, not within, the three blank lines; and at the line after them
    expect(all(boxed("a\n\n\n\nb\n"), "wrap-start")).toHaveLength(2)
    expect(all(boxed(`a\n${" ".repeat(40)}b\n`), "wrap-start")).toHaveLength(2)
  })

  it("does the same for a permission card's command and its raw text", () => {
    const call = parseCall(JSON.stringify({ command: "npm run x-y\u200b  now\nrm -rf a" }))!
    const el = dom(renderToStaticMarkup(<CallView tool="Bash" call={call} />))
    expect(readText(all(el, "bdo")[0])).toBe("npm run x-y\u200b  now\nrm -rf a")
    expect(words(el)).toEqual(["x-yU+200B", "-rf"])
    expect(all(el, "wrap-start")).toHaveLength(2)
    // a text shown as written keeps its line break as a mark, so it is one line
    const raw = dom(renderToStaticMarkup(<Drawn text={"a-b\n\u202e c"} wrap />))
    expect(readText(all(raw, "bdo")[0])).toBe("a-b\n\u202e c")
    expect(all(raw, "wrap-start")).toHaveLength(1)
    expect(renderToStaticMarkup(<Calm text="a-b" />)).not.toContain("wrap-")
  })

  it("is a box of its own in the order of its characters, under a hanging indent", () => {
    const css = sourceText("ui/wrap.css")
    expect(css).toMatch(/\.wrap-word \{[^}]*display: inline-block;[^}]*max-width: 100%;[^}]*direction: ltr;\s*unicode-bidi: isolate-override;/)
    expect(css).toContain(":is(.asks__cmd, .prompts__command, .prompts__text, .md pre) .wrap-start { margin-left: -2ch; }")
    expect(css).toContain(".prompts__command { padding-left: 2ch; }")
    expect(css).toContain("div.asks__cmd, pre.prompts__text { padding-left: calc(10px + 2ch); }")
  })
})

describe("a real line of a text with several has a dot in the margin, a wrapped one none", () => {
  const marked = (el: ReturnType<typeof dom>) => [all(el, "wrap-start").length, all(el, "wrap-start--marked").length]

  it("marks every line start once there are several, and none in a text of one line", () => {
    expect(marked(boxed("echo ok\n  rm -rf x\n"))).toEqual([2, 2])
    expect(marked(boxed("echo ok\n"))).toEqual([1, 0])
    for (const [command, want] of [["echo ok\n  rm -rf x", [2, 2]], ["echo ok", [1, 0]]] as const) {
      expect(marked(dom(renderToStaticMarkup(<CallView tool="Bash" call={parseCall(JSON.stringify({ command }))!} />)))).toEqual(want)
    }
    expect(marked(dom(renderToStaticMarkup(<Drawn text="a" wrap />)))).toEqual([1, 0])
    expect(marked(dom(renderToStaticMarkup(<Drawn text="a" wrap marked />)))).toEqual([1, 1])
  })

  it("draws the dot beside the text, not in it", () => {
    expect(textOf(boxed("a\n  b\n"))).toBe("a\n  b\n")
    expect(sourceText("ui/wrap.css")).toMatch(/\.wrap-start--marked::before \{\s*content: "";\s*position: absolute;/)
  })
})

describe("a code block of an ask's context wraps as the decision's box (#1815)", () => {
  const blocks = (text: string) => all(dom(renderToStaticMarkup(<Markdown text={text} />)), "md")[0]

  it("keeps each word with a hyphen whole, with the same words and line starts as the box", () => {
    const body = `gh issue create --labels="theme:console,enhancement"\n  echo done`
    const el = blocks("Run:\n```bash\n" + body + "\n```")
    expect(words(el)).toEqual(words(boxed(`${body}\n`)))
    expect(words(el)).toContain(`--labels="theme:console,enhancement"`)
    expect(textOf(el)).toBe(`Run:bash\n${body}`)
    expect([all(el, "wrap-start").length, all(el, "wrap-start--marked").length]).toEqual([2, 2])
  })

  it("starts no line within a named run of blank lines", () => {
    const el = blocks("```\na-b\n\n\n\nc-d\n```")
    expect(textOf(el)).toBe("a-b\n\n\n\nc-d")
    expect(all(el, "wrap-start")).toHaveLength(2)
    expect(all(el, "asks__gap")).toHaveLength(1)
  })

  it("hangs its lines indented, its words in the order of their characters", () => {
    const css = sourceText("ui/wrap.css")
    expect(css).toContain("div.md pre { padding-left: calc(10px + 2ch); }")
    expect(css).toContain(":is(.asks__cmd, .prompts__command, .prompts__text, .md pre) .wrap-start { margin-left: -2ch; }")
    expect(sourceText("ui/markdown.css")).toMatch(/\.md pre \{[^}]*direction: ltr;\s*unicode-bidi: isolate-override;/)
  })
})

describe("a long text is drawn in time that grows with its length", () => {
  // longer than any text the console gets: a full card holds 16,000 characters, a permission call 4,096 bytes
  const long = "й ".repeat(10_000)
  const lines = "й\n\n\n\n".repeat(4_000)
  const quick = <T,>(draw: () => T): T => {
    const from = performance.now()
    const out = draw()
    expect(performance.now() - from).toBeLessThan(5_000)
    return out
  }

  it.each([["bash", long], ["", long], ["bash", lines]])("in a decision's box (%s)", (language, body) => {
    const html = quick(() => renderToStaticMarkup(<Decision text={"Run:\n```" + language + "\n" + body + "\n```"} />))
    expect(textOf(all(dom(html), "asks__cmd")[0])).toBe(`${body}\n`)
  })

  it("in a permission card's command and raw text", () => {
    for (const el of [<Calm text={long} wrap />, <Drawn text={long} wrap />]) {
      expect(readText(all(dom(quick(() => renderToStaticMarkup(el))), "bdo")[0])).toBe(long)
    }
  })

  it("and before a box, many blank lines and then words", () => {
    const text = "\n".repeat(20_000) + "x\n\n```sh\nls\n```"
    expect(quick(() => renderToStaticMarkup(<Decision text={text} />))).toContain("asks__blank")
  })
})

describe("the words before a box stand right above it", () => {
  const html = (text: string) => renderToStaticMarkup(<Decision text={text} />)

  it("keeps the blank lines in the text and gives them no room", () => {
    const el = all(dom(html("Run this once:\n\n```bash\nls\n```")), "asks__decision")[0]
    expect(all(el, "asks__blank").map(textOf)).toEqual(["\n"])
    expect(textOf(el)).toBe("Run this once:\n\nbashls\n")
    expect(sourceText("ui/Asks.css")).toContain(".asks__blank { display: block; font-size: 0; line-height: 0; }")
  })

  it("names a long run as before, and touches nothing before a fence that stays as written", () => {
    expect(html("x\n\n\n\n\n```bash\nls\n```")).toContain('data-gap="4 blank lines"')
    expect(html("x\n\n\n\n\n```bash\nls\n```")).not.toContain("asks__blank")
    expect(html("x\n\n```APPROVED\nls\n```")).not.toContain("asks__blank")
  })

  it("draws a code block of the card's texts as the box", () => {
    expect(sourceText("ui/Asks.css")).toContain(".asks__part .md pre { background: var(--surface); font-size: 13px; line-height: 1.5; }")
  })
})
