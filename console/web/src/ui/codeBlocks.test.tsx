// @vitest-environment node
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { decisionParts } from "./Decision"
import { closesFence, fenceOf, Markdown } from "./markdown"

/* #1692: the console finds the code blocks the signing server found (tests/vectors/code-blocks.json,
 * which mcp/tests/test_card_blocks.py reads too). */
const vectors = JSON.parse(readFileSync(
  fileURLToPath(new URL("../../../../tests/vectors/code-blocks.json", import.meta.url)), "utf8")) as {
  cards: { why: string; card: string; blocks: { body: string; closed: boolean }[] }[]
  fences: [string, string][]
  closes: [string, string, boolean][]
}

const textOf = (html: string): string => html.replace(/<[^>]*>/g, "").replaceAll("&lt;", "<").replaceAll("&gt;", ">")
  .replaceAll("&quot;", '"').replaceAll("&#x27;", "'").replaceAll("&amp;", "&")

describe("the code blocks of an ask (#1692)", () => {
  it.each(vectors.fences)("takes %j for the fence %j", (line, marker) => {
    expect(fenceOf(line)?.marker.trim() ?? "").toBe(marker)
  })

  it.each(vectors.closes)("after %j, %j closes: %s", (open, line, closes) => {
    expect(closesFence(line, fenceOf(open)!)).toBe(closes)
  })

  it.each(vectors.cards)("draws as the server signs: $why", ({ card, blocks }) => {
    const html = renderToStaticMarkup(<Markdown text={card} />)
    // the Markdown counts a tab at a line's start as four spaces
    const indented = (body: string) => body.replace(/^[ \t]+/gm, (s) => s.replaceAll("\t", "    "))
    expect([...html.matchAll(/<code>(.*?)<\/code>/gs)].map((m) => textOf(m[1]))).toEqual(blocks.map((b) => indented(b.body)))
    const boxes = decisionParts(card).flatMap((p) => typeof p === "string" ? [] : [p])
    expect(boxes.map((b) => b.open !== "")).toEqual(blocks.map((b) => b.closed))
    boxes.forEach((box, i) => {
      // never closed: the box holds the fence line too
      const body = box.open === "" ? box.body.slice(box.body.indexOf("\n") + 1) : box.body.replace(/\n$/, "")
      expect(body).toBe(blocks[i].body)
    })
  })
})
