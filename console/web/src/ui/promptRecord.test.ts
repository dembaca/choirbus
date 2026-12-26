import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import { write } from "../trust/promptCall"
import { recordOf } from "./promptRecord"

// RT-6.43 step 15 (#1680): tool, words and call of a prompt that is over, from the record's copy of its direct
// message. tests/vectors/permission-dm.json holds that form for the host (mcp/tests/test_permission_dm_form.py) and
// for the page.

type Case = { why: string; text: string; cut?: number; shown: { tool: string; description: string; raw: string; call: string | null; cut: boolean } }
const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/permission-dm.json", import.meta.url)), "utf8")) as { cases: Case[] }
const of = (text: string, cut = false, id = "abcde") => recordOf({ id, text, cut })

describe("RT-6.43 the record's copy of a direct message", () => {
  it.each(V.cases.map((c) => [c.why, c] as const))("%s", (_why, c) => {
    const got = of(c.text, c.cut !== undefined)
    expect(got && { ...got, call: got.call && write(got.call) }).toEqual(c.shown)
  })

  const good = V.cases[0].text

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

  it("the zero-width space of a defused mention is not part of it", () => {
    expect(of(good.replace("Make the", "Make @\u200bchannel's"))?.description).toBe("Make @channel's folder")
  })
})
