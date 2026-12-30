import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import { write } from "../trust/promptCall"
import { recordOf } from "./promptRecord"

// RT-6.43 step 15 (#1680): tool, words and call of a prompt that is over, from the record's copy of its direct
// message. tests/vectors/permission-dm.json holds that form for the host (mcp/tests/test_permission_dm_form.py) and
// for the page.

type Case = { why: string; text: string; cut?: number; older?: true; shown: { tool: string; description: string; raw: string; call: string | null; cut: boolean } | null }
const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/permission-dm.json", import.meta.url)), "utf8")) as { cases: Case[]; not_inline: string[] }
const of = (text: string, cut = false, id = "abcde") => recordOf({ id, text, cut })

describe("RT-6.43 the record's copy of a direct message", () => {
  it.each(V.cases.map((c) => [c.why, c] as const))("%s", (_why, c) => {
    const got = of(c.text, c.cut !== undefined)
    expect(got && { ...got, call: got.call && write(got.call) }).toEqual(c.shown)
  })

  const good = V.cases[0].text

  const labelled = V.cases.filter((c) => c.text.includes("\nCommand:\n") && c.cut === undefined && c.shown !== null)

  it.each(labelled.map((c) => [c.why, c] as const))(
    "cut at every place, %s: no part passes for the whole, no words for a command", (_why, c) => {
      const want = c.shown!
      const command = JSON.parse(want.call!).command as string
      for (let at = 0; at < c.text.length; at++) {
        const got = of(c.text.slice(0, at), true)
        if (got === null) continue
        const held = got.call === null ? got.raw.split("\nOther arguments:\n")[0] : JSON.parse(write(got.call)).command as string
        if (got.cut) expect([at, command.includes(held), want.description.startsWith(got.description)]).toEqual([at, true, true])
        else expect([at, write(got.call!), got.description]).toEqual([at, want.call, want.description])
      }
    })

  const plain = labelled[0].text

  it.each([
    ["no blank line under the head", plain.replace("\n\nCommand", "\nCommand")], ["a word before the label", plain.replace("\n\nCommand", "\n\nx\nCommand")],
    ["a longer delimiter than needed", plain.replace("`rm -rf build && npm ci`", "``rm -rf build && npm ci``")],
    ["a space inside the delimiter", plain.replace("`rm -rf build && npm ci`", "` rm -rf build && npm ci `")],
    ["a block for an inline command", plain.replace("`rm -rf build && npm ci`", "```\nrm -rf build && npm ci\n```")],
    ["a line after it", plain + "\nx"], ["a start of the host's note, not cut", plain.split("\n\nAgent")[0] + "\n\nWhat"], ["the command among the other arguments", plain.replace("Agent intent:", "Other arguments:\n```\n{\"command\": \"x\"}\n```\nAgent intent:")],
    ["another tool", plain.replace("`Bash`", "`Write`")],
  ])("%s: not the host's form", (_why, text) => {
    expect(of(text)).toBeNull()
  })

  const wide = labelled.find((c) => c.why.startsWith("in view: a command"))!.text
  const note = /\n\nBlock above: [^\n]*/.exec(wide)![0]

  it.each([
    ["in view 1", wide.replace(note, "")], ["in view 2", wide.replace("longest 60", "longest 61")],
    ["in view 3", wide.replace("1 line(s)", "2 line(s)")], ["in view 4", wide.replace(note, note + note)],
    ["in view 5", plain.replace("\n\nAgent", note + "\n\nAgent")],
    ["in view 6", wide.replace(";  echo", ";\t echo")], ["in view 7", wide.replace(";  echo", ";\u00a0 echo")],
  ])("%s: the approval shows whether the whole command is in view", (_why, text) => {
    expect(of(text)).toBeNull()
  })

  it("the approval shows whether the whole command is in view: a Bash call as JSON", () => {
    const today = V.cases.find((c) => c.why.startsWith("a tab: the JSON form"))!.text
    const line = /\nBlock above: [^\n]*$/.exec(today)![0]
    expect(of(today.replace(line, ""))).toEqual(of(today))
    expect([of(today + line), of(today.replace("longest ", "longest 9"))]).toEqual([null, null])
  })

  it.each(V.not_inline)("%j is not read as inline code, as the host never writes it so", (command) => {
    expect(of(plain.replace("`rm -rf build && npm ci`", () => `\`${command}\``))).toBeNull()
  })

  it("every start of it, cut there, is read without an error and never as whole; no other text is", () => {
    for (let at = 0; at < good.length; at++) {
      expect(of(good.slice(0, at))).toBeNull()
      const got = of(good.slice(0, at), true)
      if (got !== null) expect([got.tool, good.includes(got.raw)]).toEqual(["Bash", true])
    }
  })

  it.each([
    ["another id", good.replace("`abcde`", "`abcdf`")], ["a word before", "x" + good.replace("🔐", "x x")],
    ["another tool form", good.replace("`Bash`", "`Ba sh`")], ["a longer fence than needed", good.replaceAll("```", "````")],
    ["a line after it", good + "\nx"], ["a third block", good + "\n```\nx\n```"], ["one block alone", good.split("\n").slice(0, 4).join("\n")],
    ["two lines after it", good + "\nReply `yes abcde` or `no abcde`, x\ny"], ["no blocks", good.split("\n")[0]], ["nothing", ""],
  ])("%s: not the host's form", (_why, text) => {
    expect(of(text)).toBeNull()
  })

  const alone = "🔐 **Permission for `mcp__x__y`?** · id `abcde`\n```\n{\"q\": 1}\n```"
  const above = alone.replace("```\n{", "```\nSends a word\n```\n```\n{")

  it("an MCP server's tool: the call alone, or an older host's help text above it, and nothing else", () => {
    expect([of(alone)?.description, of(above)?.description]).toEqual(["", "Sends a word"])
    expect([of(alone)?.raw, of(above)?.raw]).toEqual(["{\"q\": 1}", "{\"q\": 1}"])
    for (const text of [alone + "\nx", alone + "\nReply", alone + "\nReply `yes abcde`, x\ny", above + "\nx", above + "\n```\nx\n```", alone.replace("mcp__x__y", "mcp_x"), alone.replace("mcp__x__y", "Bash")])
      expect(of(text)).toBeNull()
  })

  it.each([["the call alone", alone, ""], ["an older host's", above, "Sends a word"]])(
    "every start of %s, cut there: a help text is never the call, nor the call a help text", (_why, text, said) => {
      for (let at = text.indexOf("\n") + 1; at < text.length; at++) {
        const got = of(text.slice(0, at), true)
        if (got === null || got.raw + got.description === "{") continue // nothing to tell yet
        expect("{\"q\": 1}\n```".startsWith(got.raw)).toBe(true)
        expect(`${said}\n\`\`\``.startsWith(got.description)).toBe(true)
        expect([got.call, got.cut]).toEqual([null, true])
      }
    })

  it("the zero-width space of a defused mention is not part of it", () => {
    expect(of(good.replace("Make the", "Make @\u200bchannel's"))?.description).toBe("Make @channel's folder")
  })
})
