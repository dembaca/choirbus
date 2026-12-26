import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { sourceText } from "../sourceText"
import { all, dom, readText, textOf } from "../testDom"
import { Decision } from "./Decision"
import { Calm, Drawn } from "./Drawn"
import { CallView } from "./promptDraw"
import { parseCall } from "../trust/promptCall"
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
    expect(css).toContain(":is(.asks__cmd, .prompts__command, .prompts__text) .wrap-start { margin-left: -2ch; }")
    expect(css).toContain(".prompts__command { padding-left: 2ch; }")
    expect(css).toContain("div.asks__cmd, pre.prompts__text { padding-left: calc(10px + 2ch); }")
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
