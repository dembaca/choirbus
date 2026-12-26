import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import { commandOf, drawable, parseCall, textsOf, write, type Call } from "./promptCall"

// RT-6.43 step 15 (#1680): the page reads a call only in the form the host writes it, tests/vectors/permission-call.json.

type Case = { why: string; preview: string; call?: string | null }
const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/permission-call.json", import.meta.url)), "utf8")) as {
  written: Case[]; refused: Case[]; offers: Case[] }
const named = (cases: Case[]) => cases.map((c) => [c.why, c] as const)
const read = (text: string): Call => {
  const call = parseCall(text)
  if (call === null) throw new Error(`not read: ${text}`)
  return call
}

describe("RT-6.43 a call is read strictly", () => {
  it.each(named(V.written))("the host's form is read and written the same: %s", (_why, c) => {
    if (c.call === "{}") expect(parseCall("{}")).toBeNull()
    else expect(write(read(c.call!))).toBe(c.call)
  })

  it.each(named(V.offers.filter((c) => c.call && c.call !== "{}")))("so is every call an offer holds: %s", (_why, c) => {
    expect(write(read(c.call!))).toBe(c.call)
  })

  it.each(named(V.refused))("what the host refuses is no call here: %s", (_why, c) => {
    expect(parseCall(c.preview)).toBeNull()
  })

  it.each([
    '{"a": 1}', '{"a":1} ', ' {"a":1}', '{"a":"\\u0062"}', '{"a":"\\/"}', '{"a":"\\u001F"}', '{"a":"\\u000a"}', '{"a":01}', '{"a":+1}',
    '{"a":.5}', '{"a":1.}', '{"a":True}', '{"a":undefined}', '{"a":1,}', '{"a":[1,]}', '{"a":1,"a":1}', '{"a":1,"\\u0061":2}',
    '{"a":{"b":1,"b":1}}', '{a:1}', "{}", "[]", "[1]", '"a"', "1", "null", "", '{"a":"\ud83c"}', '{"a":"\t"}', '{"a":1}{"a":1}',
  ])("%j is not in the host's form: no call", (text) => {
    expect(parseCall(text)).toBeNull()
  })

  it("keeps the order of names a JavaScript object would change, and takes every name", () => {
    const text = '{"b":1,"2":0,"1":0,"__proto__":{"constructor":null}}'
    expect(read(text).pairs.map(([n]) => n)).toEqual(["b", "2", "1", "__proto__"])
    expect(write(read(text))).toBe(text)
  })

  it("reads as deep as the host does and no deeper", () => {
    const deep = (n: number) => '{"a":'.repeat(n) + "1" + "}".repeat(n)
    expect(parseCall(deep(32))).not.toBeNull()
    expect(parseCall(deep(33))).toBeNull()
    expect(parseCall("[".repeat(100_000))).toBeNull()
  })

  it("with a gap it reads the direct message's form, and only that", () => {
    const text = '{"a": [1, "b"], "c": {"d": null}}'
    expect(write(parseCall(text, " ")!)).toBe('{"a":[1,"b"],"c":{"d":null}}')
    expect(parseCall('{"a":1}', " ")).toBeNull()
  })
})

describe("RT-6.43 what of a call can be drawn", () => {
  it.each([
    ['{"a":{"b_c.d-e":[1]}}', true], ['{"a":[[[1]]]}', true], ['{"a":[[[[1]]]]}', false], ['{"a":[[[[]]]]}', true],
    ['{"a b":1}', false], ['{"\u0430":1}', false], ['{"1":1}', false], ['{"":1}', false], ['{"a:":1}', false],
    [`{"${"a".repeat(64)}":1}`, true], [`{"${"a".repeat(65)}":1}`, false], ['{"a":[{"b\\n":1}]}', false],
  ])("%s: %s", (text, can) => {
    expect(drawable(read(text))).toBe(can)
  })

  it("only a Bash call that starts with a text command has one", () => {
    expect(commandOf("Bash", read('{"command":"ls","timeout":1}'))).toBe("ls")
    expect(commandOf("Bash", read('{"timeout":1,"command":"ls"}'))).toBeNull()
    expect(commandOf("Bash", read('{"command":["ls"]}'))).toBeNull()
    expect(commandOf("mcp__x__Bash", read('{"command":"ls"}'))).toBeNull()
    expect(commandOf(null, read('{"command":"ls"}'))).toBeNull()
  })

  it("finds every text among the arguments", () => {
    expect(textsOf(read('{"a":"1","b":[true,"2",{"c":"3"}],"d":4}'))).toEqual(["1", "2", "3"])
  })
})
