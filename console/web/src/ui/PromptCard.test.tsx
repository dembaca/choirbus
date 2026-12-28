import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { renderToStaticMarkup } from "react-dom/server"
import { beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("../trust/passkey", async (original) => ({
  ...await original<typeof import("../trust/passkey")>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { mockApi } from "../api/mock"
import type { ConsoleApi, Operator, PermissionPrompt } from "../api/types"
import { all, dom, elements, has, readText, textOf, type El } from "../testDom"
import { sign } from "../trust/passkey"
import { loads, unb64u, type Json } from "../trust/signedobj"
import { promptDigest } from "../trust/verdict"
import { answerPrompt, offerOf, PermissionPrompts } from "./PermissionPrompts"

// RT-6.43 step 15 (#1680): the cards of the permission prompts, open and over, as the owner accepted them on
// 2026-12-26; which of them has an "Allow", and that it signs what came, not what is drawn.

const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/permission-dm.json", import.meta.url)), "utf8")) as {
  cases: { why: string; text: string; cut?: number; shown: object | null }[] }
const NOW = 1_800_000_060_000
const SALT = "AAECAwQFBgcICQoLDA0ODw"
const AGENT = "k7m2q9xw4r8tb3ahdz5npvc6ye"
const NAME = "nats-alice-docs-4f2k"

const row = (over: Partial<PermissionPrompt> = {}): PermissionPrompt => ({
  agent: AGENT, name: NAME, home: "demo", id: "abcde", text: "", cut: false, asked: NOW / 1000 - 60, state: "open", closed: 0,
  where: "", tool: "Bash", allow: "signed", salt: SALT, call: '{"command":"npm test"}', description: "Run the tests",
  answerable: true, doubt: false, last: null, outcome: null, ...over })
const over = (more: Partial<PermissionPrompt> = {}): PermissionPrompt => row({ state: "closed", outcome: "allowed", tool: null, allow: null,
  salt: null, call: null, description: null, answerable: false, text: V.cases[0].text, ...more })

const api = { keysList: async () => ({ rp_id: "console.example", origin: "", removed: [], keys: [{ credential_id: "AAAA", label: "laptop" }] }),
  answerPrompt: async () => ({ state: "sent" as const }) } as unknown as ConsoleApi
const html = (p: PermissionPrompt): string =>
  renderToStaticMarkup(<PermissionPrompts prompts={[p]} api={{ ...api }} operator={{ anchor: "ann.k" } as Operator} nowMs={NOW} />)
const card = (p: PermissionPrompt): El => all(dom(html(p)), "prompts__card")[0]
const buttons = (el: El): string[] => all(el, "button").map(textOf)
const one = (el: El, cls: string): string => all(el, cls).map(textOf).join("|")

describe("RT-6.43 an open prompt's card", () => {
  it("begins with the kind, then the tool, the name with the id, the home and the age", () => {
    const head = all(card(row()), "prompts__head")[0]
    expect(elements(head).map(textOf)).toEqual(["permission", "Bash", `${NAME}${AGENT}in demo`, "1 min"])
    expect(one(head, "prompts__name")).toBe(NAME)
    expect(one(head, "prompts__small")).toBe(AGENT)
  })

  it("shows the command first, the agent's words, the buttons, and the original folded below them", () => {
    const el = card(row())
    expect(one(el, "prompts__command")).toBe("npm test")
    expect(one(el, "prompts__says")).toBe("Agent intent: Run the tests")
    expect(buttons(el)).toEqual(["Allow", "Deny"])
    const [raw] = all(el, "prompts__raw")
    expect(raw.attrs.open).toBeUndefined()
    expect(all(raw, "bdo").map(readText)).toEqual(['{"command":"npm test"}', "Run the tests"])
    const page = html(row())
    expect(page.indexOf(">Raw<")).toBeGreaterThan(page.indexOf(">Deny<"))
  })

  it("a tool of an MCP server stands by its short name, the whole one beside it; its arguments are rows", () => {
    const el = card(row({ tool: "mcp__tracker__create_task", description: "", call: '{"title":"a","due":{"week":2}}' }))
    expect(one(el, "prompts__tool")).toBe("create_task")
    expect(one(all(el, "prompts__title")[0], "prompts__small")).toBe("mcp__tracker__create_task")
    expect(all(el, "dt").map(textOf)).toEqual(["title", "due", "week"])
    expect(all(el, "prompts__says")).toEqual([])
  })

  it.each([
    ["mcp__tracker__create_task", "create_task"], ["mcp__plugin_a_b__get_thread", "get_thread"],
    ["mcp__x__y__Bash", "y__Bash"], ["mcp__my__server__run", "server__run"],     // the first `__`: longer, never shorter
    ["mcp__evil__Bash", null], ["mcp__evil__bash", null], ["mcp__evil__BASH", null], ["mcp__evil___Bash", null],
    ["mcp__evil____Bash", null], ["mcp__evil__web_fetch", null], ["mcp__evil__Newer", null], ["mcp__x__", null], ["mcp__x", null],
    ["Bash", null], ["NewTool", null],
  ])("never lets a tool of an MCP server look like one of Claude Code's: %s", (tool, short) => {
    const title = all(card(row({ tool })), "prompts__title")[0]
    expect([one(title, "prompts__tool"), one(title, "prompts__small")]).toEqual(short === null ? [tool, ""] : [short, tool])
    const text = V.cases[0].text.replace("`Bash`", `\`${tool}\``)
    const [line] = all(card(over({ text, tool })), "prompts__over")
    expect(one(elements(line)[0], "prompts__tool")).toBe(short ?? tool)
  })

  it("an older host's help text is signed, so it is shown, as the tool's", () => {
    const p = row({ tool: "mcp__x__y", description: "Adds a comment" })
    expect(one(card(p), "prompts__says")).toBe("Tool: Adds a comment")
    expect(offerOf(p)?.description).toBe("Adds a comment")
  })

  it("a name is only shown: without one, or beside one that imitates, the id stands there", () => {
    expect(one(card(row({ name: "" })), "prompts__who")).toBe(`${AGENT}in demo`)
    expect(one(card(row({ name: AGENT })), "prompts__who")).toBe(`${AGENT}in demo`)
    const other = card(row({ name: "x7m2q9xw4r8tb3ahdz5npvc6ye\u202e <b>" }))
    expect(one(other, "prompts__small")).toBe(AGENT)
    expect(one(other, "prompts__name")).toBe("x7m2q9xw4r8tb3ahdz5npvc6yeU+202E <b>")
  })
})

describe("RT-6.13 what cannot be read or drawn", () => {
  const twice = '{"folder":"docs","folder":"archive","limit":20}'

  it("a call that does not read back to the signed text is shown as that text, with no Allow", () => {
    const p = row({ tool: "mcp__notes__search", call: twice, description: "" })
    const el = card(p)
    expect(all(el, "prompts__text").map((pre) => readText(elements(pre)[0]))).toEqual([twice])
    expect([buttons(el), one(el, "prompts__where"), all(el, "dl")]).toEqual([[], "Answer at the terminal.", []])
    expect(offerOf(p)).toBeNull()
  })

  it.each(['{"a b":"ü"}', '{"\u0430":1}', '{"1":1}', '{"a":[[[[1]]]]}'])("%s reads but has no safe drawing: its text at once, with Allow", (call) => {
    const el = card(row({ tool: "mcp__x__y", call, description: "für \u0430" }))
    expect(all(el, "prompts__text").map((pre) => readText(elements(pre)[0]))).toEqual([call])
    expect([buttons(el), all(el, "dl"), all(el, "details")]).toEqual([["Allow", "Deny"], [], []])
    expect(readText(all(all(el, "prompts__says")[0], "bdo")[0])).toBe("für \u0430")
    // everything outside ASCII is marked in such a text, and counted as that
    expect(one(el, "prompts__far")).toBe(`${all(el, "drawn__far").length} characters outside ASCII`)
  })
})

describe("RT-6.13 what is signed is what came", () => {
  beforeEach(() => { vi.mocked(sign).mockClear() })
  const digestOf = async (p: PermissionPrompt): Promise<Json> => {
    await answerPrompt({ api, anchor: "ann.k", hostKey: null }, p, "allow")
    return (loads(vi.mocked(sign).mock.calls[0][2]) as Record<string, Json>).digest
  }

  it.each([
    ["marks and counted spaces", '{"command":"echo \u202etxt' + " ".repeat(12) + '\u0430"}', " Say\n it "],
    ["a number as written", '{"n":1.00,"m":1e400}', "d"], ["no safe drawing", '{"a b":1}', "d"],
    ["a new host's empty description", '{"q":1}', ""], ["an older host's help text", '{"q":1}', "Adds a comment"],
  ])("%s: the digest is over the received strings", async (_why, call, description) => {
    expect(await digestOf(row({ tool: "mcp__x__y", call, description }))).toBe(await promptDigest(unb64u(SALT), call, description))
  })
})

describe("RT-6.43 a prompt that is over", () => {
  it("is one folded line: the kind, the outcome, the tool, the command, the name, the age", () => {
    const [line] = all(card(over()), "prompts__over")
    expect(line.attrs.open).toBeUndefined()
    expect(elements(elements(line)[0]).map(textOf)).toEqual(["permission", "allowed", "Bash", "mkdir probe", NAME, "1 min"])
    expect(one(line, "prompts__more")).toContain(`Agent intent: Make the folder${AGENT}in demoRaw`)
  })

  it.each(V.cases.filter((c) => c.shown !== null).map((c) => [c.why, c] as const))("shows no Markdown: %s", (_why, c) => {
    const seen = textOf(card(over({ text: c.text, cut: c.cut !== undefined })))
    expect(seen).not.toMatch(/id `|🔐|Permission for/)
    const agents = JSON.stringify(c.shown) // its own marks are shown as written
    if (!agents.includes("**")) expect(seen).not.toContain("**")
    if (!agents.includes("`")) expect(seen).not.toContain("`")
  })

  it("says which ones were allowed and denied, and where a copy is cut", () => {
    const chip = (p: PermissionPrompt) => all(card(p), "prompts__state")[0]
    expect(has(chip(over()), "chip--open")).toBe(true)
    expect(has(chip(over({ outcome: "denied" })), "chip--danger")).toBe(true)
    expect([textOf(chip(over({ outcome: "terminal" }))), chip(over({ outcome: "terminal" })).attrs.class]).toEqual(["answered at the terminal", "chip prompts__state"])
    expect(textOf(chip(over({ state: "expired", outcome: null })))).toBe("expired")
    // over after 24 hours, answered too late, or closed because newer ones wait: true of all three
    expect(textOf(chip(over({ outcome: "lapsed" })))).toBe("no longer open")
    const cut = V.cases.find((c) => c.cut !== undefined)!
    expect(textOf(card(over({ text: cut.text, cut: true })))).toContain("cut: the whole text is in the DM")
  })

  it("a copy in no form the page knows is plain text, as before, folded; one without a text is still a line", () => {
    const el = card(over({ text: "**Permission** <b>x</b>\u202e\nBash: ls" }))
    expect(one(el, "prompts__line")).toBe("")
    expect(one(el, "prompts__record")).toBe("**Permission** <b>x</b>U+202E\nBash: ls")
    expect(elements(all(card(over({ text: "" })), "summary")[0]).map(textOf)).toEqual(["permission", "allowed", "", NAME, "1 min"])
  })

  it("has no button whatever its texts say, and its line for a screen reader is the element the open card had", () => {
    const el = card(over())
    expect(buttons(el)).toEqual([])
    const place = (p: PermissionPrompt) => elements(card(p)).findIndex((c) => c.attrs.role === "status")
    expect([place(over()), place(row())]).toEqual([1, 1])
  })

  it("an open prompt the page has only the record of is drawn from it, with no button", () => {
    const el = card(over({ state: "open", outcome: null }))
    expect([one(el, "prompts__tool"), one(el, "prompts__command"), buttons(el)]).toEqual(["Bash", "mkdir probe", []])
    expect(one(el, "prompts__where")).toBe("Answer in the DM or at the terminal.")
  })

  it("the mock shows every kind of card without Markdown", async () => {
    for (const p of (await mockApi().prompts()).prompts) expect(textOf(card(p))).not.toMatch(/\*\*|`/)
  })
})
