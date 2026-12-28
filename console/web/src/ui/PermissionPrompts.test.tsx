import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"

vi.mock("../trust/passkey", async (original) => ({
  ...await original<typeof import("../trust/passkey")>(),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { httpApi, promptBody, promptOf } from "../api/http"
import { mockApi } from "../api/mock"
import { AnswerRefused, type ConsoleApi, type Operator, type PermissionPrompt, type PromptAnswer } from "../api/types"
import { placeOfSearch, searchOf } from "../nav"
import { PasskeyError, sign } from "../trust/passkey"
import { loads, unb64u, type Json } from "../trust/signedobj"
import { CALM, Drawn, pieces, RAW } from "./Drawn"
import { allowProof, answerPrompt, CHANGED, offerOf, openPrompts, PermissionPrompts, whereOf } from "./PermissionPrompts"
import { DOUBT } from "./PromptCard"
import { NOTE } from "./promptDraw"
import { changedSince, LineWatch, LOCK_MS, ordered, ShiftLock, signatureOf, type Shown } from "./promptGuards"
import { failedOf, GONE, listIsOld, saidOf, shownSaid } from "./promptSaid"

// RT-6.13 and RT-6.43 step 15, ADR-022's amendment of 2026-12-23 (#1380): the permission prompts on the
// Asks page, whole, allowed with the passkey or denied; held to tests/vectors/permission-prompt.json.

type Chain = { why: string; row: PermissionPrompt; signed: string; post: string }
const V = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/permission-prompt.json", import.meta.url)), "utf8")) as {
  route: { rows: { why: string; row: PermissionPrompt | null }[]
    posts: { why: string; status: number; answer: { state: string; outcome?: string | null; login?: string } | null }[] }
  chains: { owner: string; pins: { rp_id: string; keys: { cred: string }[] }; cases: Chain[] }
}
const CHAINS = V.chains.cases.map((c) => [c.why, c] as const)

const NOW = 1_800_000_060_000
const SALT = "AAECAwQFBgcICQoLDA0ODw"
const row = (over: Partial<PermissionPrompt> = {}): PermissionPrompt => ({
  agent: "agent1", name: "Agent One", home: "web-app", id: "abcde", text: "Bash: ls", cut: false,
  asked: NOW / 1000 - 120, state: "open", closed: 0, where: "answer in the DM or the terminal",
  tool: "Bash", allow: "signed", salt: SALT, call: '{"command":"ls"}', description: "List the files",
  answerable: true, doubt: false, last: null, outcome: null, ...over })

const fakeApi = (keys = V.chains.pins.keys.map((k) => k.cred)) => {
  const sent: PromptAnswer[] = []
  const api = {
    keysList: async () => ({ rp_id: V.chains.pins.rp_id, origin: "", removed: [], keys: keys.map((credential_id) => ({ credential_id, label: "laptop" })) }),
    answerPrompt: async (a: PromptAnswer) => { sent.push(a); return { state: "sent" as const } },
  } as unknown as ConsoleApi
  return { api, sent }
}

const render = (prompts: PermissionPrompt[], more: Partial<Parameters<typeof PermissionPrompts>[0]> = {}) =>
  renderToStaticMarkup(<PermissionPrompts prompts={prompts} api={fakeApi().api}
    operator={{ anchor: "ann.k" } as Operator} nowMs={NOW} {...more} />)

const unescape = (t: string): string => t.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, "\"")
  .replace(/&#x27;/g, "'").replace(/&amp;/g, "&")

/** The text a drawn <bdo> stands for: its text nodes, a numbered box as its character, a count as its spaces. */
function readBack(inner: string): string {
  let out = ""
  // wrap.tsx's marks say nothing: a line's start is empty, a word's box holds its pieces
  const flat = inner.replace(/<!-- -->/g, "").replace(/<span class="wrap-start[^"]*"><\/span>/g, "")
    .replace(/<span class="wrap-word">((?:<span [^>]*>[^<]*<\/span>|[^<])*)<\/span>/g, "$1")
  for (const [, tag, attrs, body, plain] of flat.matchAll(/<(span) ([^>]*)>([^<]*)<\/span>|([^<]+)/g)) {
    if (tag === undefined) out += unescape(plain)
    else if (attrs.includes("drawn__code")) out += String.fromCodePoint(parseInt(/data-cp="([0-9A-F]+)"/.exec(attrs)![1], 16))
    else if (attrs.includes("drawn__spaces")) out += " ".repeat(Number(/data-spaces="(\d+)"/.exec(attrs)![1]))
    else out += unescape(body)
  }
  return out
}
const bdos = (html: string): string[] => [...html.matchAll(/<bdo dir="ltr" class="drawn">(.*?)<\/bdo>/gs)].map((m) => m[1])
const drawnOf = (text: string): string => bdos(renderToStaticMarkup(<Drawn text={text} />))[0] ?? ""

const HOSTILE = [
  "rm -rf /\u202e txt.exe\u202c", "a\u200bb\u2060c\ufeffd\u00ade", "x\u0000\u0001\r\n\ty\u007f\u0085", "a\u2028b\u2029c",
  "a\u00a0b\u2003c\u3000d", "e\u0301 /\u0338", "\u3164\u115f\ufe0f\u034f\u2800", "👩\u200d💻 \u{e0041}", "\ud800x", "\ue000\uffff",
  "שלום (1) עברית", "pаypal.example", "‹U+202E› U+202E", "a" + " ".repeat(8) + "b" + " ".repeat(9) + "c   ", "<b>&amp;\"'</b>", "",
]

describe("RT-6.43 untrusted text is drawn whole and neutralized", () => {
  it.each(HOSTILE)("the drawn pieces of %j, joined, are that text", (text) => {
    expect(pieces(text).map((p) => p.text).join("")).toBe(text)
    expect(readBack(drawnOf(text))).toBe(text)
    // no control, format, direction, unusual space, mark or invisible character reaches the page as itself
    expect(drawnOf(text).replace(/<!-- -->/g, "")).not.toMatch(
      /[\u0000-\u001f\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{M}\p{Default_Ignorable_Code_Point}\u00a0\u2003\u3000\u2800]/u)
  })

  it("an invisible character is shown by its number in both styles", () => {
    for (const sign of ["\u034f", "\u180e", "\u2424", "\u2800", "\u3164", "\ufe0f", "\ufffc", "\u{e0100}"]) {
      for (const style of [RAW, CALM]) expect(pieces(sign, style)).toEqual([{ kind: "code", text: sign }])
    }
  })

  it("a direction mark and its typed number look different; 9 spaces show their count, 8 are spaces", () => {
    expect(drawnOf("\u202e")).toBe('<span class="drawn__code" data-cp="202E">U+202E</span>')
    expect(drawnOf("U+202E")).toBe("U+202E")
    expect(drawnOf(" ".repeat(9))).toContain("9 spaces")
    expect(drawnOf(" ".repeat(8))).toBe(" ".repeat(8))
    expect(drawnOf("а")).toBe('<span class="drawn__far" title="U+0430">а</span>')
  })
})

describe("RT-6.43 the whole prompt on the page", () => {
  it.each(CHAINS)("%s: the call and the description stand in \"Raw\" as signed, the call first", (_why, c) => {
    const html = render([c.row])
    const texts = bdos(html.slice(html.indexOf("<summary>Raw</summary>"))).map(readBack)
    expect(texts).toEqual([c.row.call, c.row.description])
    expect(html).toContain(NOTE)
    expect(html).toContain(">Allow<")
    expect(html).toContain(">Deny<")
  })

  it("the buttons stand below the last line, with the marked characters' count above them", () => {
    const html = render([row({ description: "Agent intent: \u0430" })])
    expect(html.indexOf(">Allow<")).toBeGreaterThan(html.indexOf("Agent intent: <"))
    expect(html.indexOf("1 character from another character set")).toBeGreaterThan(html.indexOf("U+0430"))
    expect(html.indexOf("1 character from another character set")).toBeLessThan(html.indexOf(">Allow<"))
  })

  it("counts the marked characters only where there is an Allow", () => {
    const html = render([row({ call: '{"command":"\u0430\u200b"}', allow: "terminal", answerable: false })])
    expect(html.slice(0, html.indexOf("<summary>Raw"))).not.toMatch(/another character set|hidden character/)
    expect(html).toContain("drawn__far")
  })

  it("a tool name, a name and a record's text are drawn neutralized too", () => {
    const html = render([row({ tool: null, call: null, description: null, salt: null, allow: null, answerable: false,
      name: "ann\u202e", text: "<b>x</b>\u2060", cut: true })])
    expect(html).toContain('data-cp="202E"')
    expect(html).toContain('data-cp="2060"')
    expect(html).not.toContain("<b>x")
    expect(html).toContain('title="The whole text is in the DM">cut<')
    expect(html).not.toContain("<button")
  })

  it("says where to answer when there is no button, and what a closed one ended in", () => {
    expect(render([row({ allow: "terminal", answerable: false })])).toContain("Answer at the terminal.")
    expect(render([row({ allow: "plain", answerable: false })])).toContain("Answer in the DM or at the terminal.")
    expect(render([row({ answerable: false })])).toContain("Answer at the terminal.")
    const closed = (outcome: PermissionPrompt["outcome"]) =>
      render([row({ state: "closed", outcome, call: null, description: null, salt: null, text: "", answerable: false })])
    expect(closed("terminal")).toContain(">answered at the terminal<")
    expect(closed(null)).toContain(">closed<")
    expect(closed("allowed")).not.toContain("<button")
    expect(render([row({ last: "refused" })])).toContain("The host refused the last signature.")
  })

  it("a link to a prompt that is not listed says one sentence, only once the list is read", () => {
    const focus = { agent: "agent1", id: "zzzzz" }
    expect(render([], { focus, loaded: true })).toContain(GONE)
    expect(render([], { focus, loaded: false })).toBe("")
    expect(render([row()], { focus: { agent: "other", id: "abcde" }, loaded: true })).toContain(GONE)
    const found = render([row()], { focus: { agent: "agent1", id: "abcde" }, loaded: true })
    expect(found).not.toContain(GONE)
    expect(found).toContain("asks__item--focus")
  })

  it("the DM's link is a place of the Asks page", () => {
    const place = placeOfSearch("?view=asks&agent=agent1&prompt=abcde")
    expect(place).toEqual({ view: "asks", agent: "agent1", prompt: "abcde" })
    expect(searchOf(place)).toBe("?view=asks&agent=agent1&prompt=abcde")
    expect(placeOfSearch("?prompt=abcde")).toEqual({ view: "agents" })
  })

  it("counts only the open ones as waiting", () => {
    expect(openPrompts([row(), row({ state: "answered" }), row({ state: "closed" })])).toHaveLength(1)
  })
})

describe("RT-6.13 in doubt no button, only the terminal", () => {
  const doubts: [string, Partial<PermissionPrompt>][] = [
    ["not open", { state: "answered" }], ["closed", { state: "closed" }], ["not answerable", { answerable: false }],
    ["allow plain", { allow: "plain" }], ["allow terminal", { allow: "terminal" }], ["no allow", { allow: null }],
    ["no salt", { salt: null }], ["a short salt", { salt: "AAAA" }], ["a long salt", { salt: SALT + "AAAA" }],
    ["a salt that is no base64url", { salt: "!".repeat(22) }], ["no call", { call: null }],
    ["no description", { description: null }], ["an empty call", { call: "{}" }], ["no text in the call", { call: "" }],
    ["too long", { call: "x".repeat(4000), description: "ä".repeat(49) }], ["no UTF-8", { description: "\ud800" }],
    ["no tool", { tool: null }], ["a tool name outside its form", { tool: "Bash\u202e" }], ["a bad id", { id: "abcdl" }],
    ["no home", { home: "" }], ["a name twice", { call: '{"command":"ls","command":"rm"}' }], ["blanks between the parts", { call: '{"command": "ls"}' }],
    ["an escape the host does not write", { call: '{"command":"\\u006cs"}' }], ["no JSON", { call: "ls -la" }], ["a list", { call: '["ls"]' }],
  ]

  it.each(doubts)("%s", async (_why, over) => {
    const p = row(over)
    expect(offerOf(p)).toBeNull()
    expect(render([p])).not.toContain("<button")
    const { api, sent } = fakeApi()
    for (const b of ["allow", "deny"] as const) await expect(answerPrompt({ api: api, anchor: "ann.k", hostKey: null }, p, b)).rejects.toThrow()
    expect(sent).toEqual([])
  })

  it("a row of an older server, or with odd types, is not answerable", () => {
    const old = promptOf({ agent: "a", name: "a", home: "h", id: "abcde", text: "Bash: ls", state: "open" })
    expect(old).toMatchObject({ tool: null, allow: null, salt: null, call: null, description: null, answerable: false, outcome: null })
    expect(offerOf(old)).toBeNull()
    expect(promptOf({ ...row(), answerable: "true" as unknown as boolean }).answerable).toBe(false)
    expect(promptOf({ ...row(), allow: "Signed" as "signed" }).allow).toBeNull()
  })
})

describe("#1696 a prompt that may already be answered at the terminal", () => {
  const cards = (html: string) => html.split('<li ').slice(1)

  it("the card in doubt asks, next to one that does not; only its \"Allow\" steps back, and both buttons stay", () => {
    const [sure, doubt] = cards(render([row(), row({ id: "abcdf", asked: NOW / 1000 - 60, doubt: true })]))
    expect(sure).not.toContain(DOUBT)
    expect(sure).not.toContain("prompts__allow--back")
    const head = doubt!.slice(doubt!.indexOf("prompts__head"), doubt!.indexOf("prompts__answer"))
    expect(head).toContain(`<span class="prompts__end"><span class="chip prompts__maybe">${DOUBT}</span><span class="prompts__age`)
    expect(doubt!.split(DOUBT)).toHaveLength(2)   // once, in the head
    expect(doubt).toContain('class="prompts__allow prompts__allow--back"')
    for (const card of [sure!, doubt!]) expect([card.includes(">Allow<"), card.includes(">Deny<")]).toEqual([true, true])
    expect(offerOf(row({ doubt: true }))).toEqual(offerOf(row()))   // what is signed is the same
  })

  it("asks on a card without buttons too, and never on one that is over", () => {
    expect(render([row({ allow: "terminal", answerable: false, doubt: true })])).toContain(DOUBT)
    expect(render([row({ state: "closed", outcome: "terminal", doubt: true })])).not.toContain(DOUBT)
  })

  it("locks the buttons when it appears, and is no change of the prompt", () => {
    expect(signatureOf([row({ doubt: true })])).not.toBe(signatureOf([row()]))
    const shown: Shown = new Map()
    expect(changedSince(shown, row())).toBe(false)
    expect(changedSince(shown, row({ doubt: true }))).toBe(false)
  })

  it("is off for a row of an older server and for any value but true", () => {
    const { doubt: _doubt, ...old } = row()
    expect(promptOf(old).doubt).toBe(false)
    expect(promptOf({ ...row(), doubt: "true" as unknown as boolean }).doubt).toBe(false)
    expect(promptOf(row({ doubt: true })).doubt).toBe(true)
  })
})

// The page knows no level of signed approvals: the same holds at "Off" as at every other one.
describe("RT-6.13 an allow without a valid signature never counts, at \"Off\" neither (ADR-022 point 8)", () => {
  beforeEach(() => { vi.mocked(sign).mockClear() })

  it("the client builds and sends no allow without a proof", async () => {
    const fetched = vi.fn()
    vi.stubGlobal("fetch", fetched)
    for (const proof of ["", undefined, null]) {
      const answer = { agent: "a", request: "abcde", behavior: "allow", proof } as unknown as PromptAnswer
      expect(() => promptBody(answer)).toThrow("needs a signature")
      await expect(httpApi("/").answerPrompt(answer)).rejects.toThrow("needs a signature")
      await expect(mockApi().answerPrompt(answer)).rejects.toThrow("needs a signature")
    }
    expect(fetched).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })

  it("no gesture, no passkey or no anchor: nothing is sent", async () => {
    const cancelled = fakeApi()
    vi.mocked(sign).mockRejectedValueOnce(new PasskeyError("cancelled", "no gesture was made"))
    await expect(answerPrompt({ api: cancelled.api, anchor: "ann.k", hostKey: null }, row(), "allow")).rejects.toThrow("no gesture")
    const none = fakeApi([])
    await expect(answerPrompt({ api: none.api, anchor: "ann.k", hostKey: null }, row(), "allow")).rejects.toThrow("no passkey")
    const unknown = fakeApi()
    await expect(answerPrompt({ api: unknown.api, anchor: "", hostKey: null }, row(), "allow")).rejects.toThrow("anchor")
    expect([...cancelled.sent, ...none.sent, ...unknown.sent]).toEqual([])
  })

  it("every allow asks the passkey anew", async () => {
    const { api } = fakeApi()
    await answerPrompt({ api: api, anchor: "ann.k", hostKey: null }, row(), "allow")
    await answerPrompt({ api: api, anchor: "ann.k", hostKey: null }, row(), "allow")
    expect(sign).toHaveBeenCalledTimes(2)
  })
})

describe("RT-6.43 what is sent (shared vectors)", () => {
  beforeEach(() => { vi.mocked(sign).mockClear() })

  it.each(CHAINS)("%s: the passkey signs the vector's object over the drawn strings", async (_why, c) => {
    const signed = loads(new TextEncoder().encode(c.signed)) as Record<string, Json>
    const post = JSON.parse(c.post) as Record<string, string>
    vi.useFakeTimers({ now: Number(signed.iat) * 1000 })
    const { api, sent } = fakeApi([String(signed.key)])
    await answerPrompt({ api: api, anchor: V.chains.owner, hostKey: null }, c.row, "allow")
    vi.useRealTimers()
    const [rp, key, raw] = vi.mocked(sign).mock.calls[0]
    expect([rp, key]).toEqual([V.chains.pins.rp_id, signed.key])
    const got = loads(raw) as Record<string, Json>
    expect({ ...got, nonce: signed.nonce }).toEqual(signed)
    const body = promptBody(sent[0])
    expect(Object.keys(body).sort()).toEqual(Object.keys(post).sort())
    expect({ ...body, proof: post.proof }).toEqual(post)
    const env = loads(unb64u(body.proof)) as { object: string }
    expect(unb64u(env.object)).toEqual(raw)
  })

  it("a deny takes no gesture and names the prompt, never by its salt", async () => {
    const { api, sent } = fakeApi()
    await answerPrompt({ api: api, anchor: "", hostKey: null }, row(), "deny")
    expect(promptBody(sent[0])).toEqual({ agent: "agent1", request: "abcde", behavior: "deny",
      prompt_ref: "1e29d970061e37f1ee00e760e14b5a2516a0e127ab70cbb5bbb9a70b2b7d45d4" })
    expect(sign).not.toHaveBeenCalled()
  })

  it("a remembered passkey signs while it is listed, else the first", async () => {
    const { api } = fakeApi(["AAAA", "BBBB"])
    for (const [remembered, key] of [["BBBB", "BBBB"], ["CCCC", "AAAA"]]) {
      vi.mocked(sign).mockClear()
      await allowProof({ api, anchor: "ann.k", hostKey: remembered }, row(), offerOf(row())!)
      expect(vi.mocked(sign).mock.calls[0][1]).toBe(key)
    }
  })
})

describe("RT-6.43 the console's route", () => {
  const answerWith = async (status: number, body: unknown, behavior: "allow" | "deny" = "allow") => {
    const fetched = vi.fn(async () => new Response(JSON.stringify(body), { status }))
    vi.stubGlobal("fetch", fetched)
    try {
      return await httpApi("/").answerPrompt(behavior === "allow" ? { agent: "a", request: "abcde", behavior, proof: "cHJvb2Y" }
        : { agent: "a", request: "abcde", behavior, promptRef: "0".repeat(64) })
    } finally {
      vi.unstubAllGlobals()
    }
  }

  it("200 confirmed or refused, 202 sent", async () => {
    expect(await answerWith(200, { state: "confirmed", outcome: "allowed" })).toEqual({ state: "confirmed", outcome: "allowed" })
    expect(await answerWith(200, { state: "confirmed", outcome: null })).toEqual({ state: "confirmed", outcome: null })
    expect(await answerWith(200, { state: "refused" })).toEqual({ state: "refused" })
    expect(await answerWith(202, { state: "sent" })).toEqual({ state: "sent" })
    expect(saidOf({ state: "sent" }, "allow").text).toContain("applies unless the terminal answered first")
    expect(saidOf({ state: "refused" }, "allow")).toEqual({ text: "The host refused the signature.", again: true })
  })

  it.each([
    [404, "unknown", GONE], [409, "not_offered", "Answer at the terminal."], [409, "agent_release", "Answer at the terminal."],
    [429, "rate", "Too fast. Wait a moment."], [503, "unavailable", "Not sent. Try again."], [400, "body", "Not sent. Reload the page."],
  ])("%i %s", async (status, state, text) => {
    const error = await answerWith(status, { state }).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(AnswerRefused)
    expect(failedOf(error).text).toBe(text)
  })

  it("a login that ended names the way to a new one, never another address", async () => {
    const error = await answerWith(403, { state: "login_stale", login: "/login?fresh=1" }).catch((e: unknown) => e)
    expect(failedOf(error).login).toBe("/login?fresh=1")
    const other = await answerWith(403, { state: "login_stale", login: "https://evil.example" }).catch((e: unknown) => e)
    expect(failedOf(other).login).toBeUndefined()
  })

  it("no_right comes with or without the way to a new login", async () => {
    const without = failedOf(await answerWith(403, { state: "no_right" }).catch((e: unknown) => e))
    expect(without).toEqual({ text: "You may not answer in this home. Answer at the terminal.", again: true })
    const given = failedOf(await answerWith(403, { state: "no_right", login: "/login?fresh=1" }).catch((e: unknown) => e))
    expect(given.login).toBe("/login?fresh=1")
  })

  it("the mock serves the prompts and ends the one it was answered", async () => {
    const api = mockApi()
    expect((await api.prompts()).prompts.map((p) => p.state)).toEqual(["open", "open", "open", "closed"])
    await api.answerPrompt({ agent: "x", request: "abcde", behavior: "deny", promptRef: "0".repeat(64) })
    expect((await api.prompts()).prompts[0]).toMatchObject({ state: "closed", outcome: "denied", call: null })
  })
})

describe("RT-6.43 the page against the console's rows and answers (shared vectors)", () => {
  const rows = V.route.rows.filter((c) => c.row !== null).map((c) => [c.why, c.row!] as const)

  it.each(rows)("row: %s", (_why, wire) => {
    const p = promptOf(wire)
    expect(p).toEqual(wire)                     // the page drops and changes none of a row's keys
    expect(offerOf(p) !== null).toBe(wire.answerable)
    const html = render([p])
    expect(html.includes(">Allow<")).toBe(wire.answerable)
    expect(html.includes(">Deny<")).toBe(wire.answerable)
    if (p.call !== null) expect(bdos(html).map(readBack)).toContain(p.call)
  })

  it.each(V.route.posts.map((c) => [c.why, c] as const))("answer: %s", async (_why, c) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(c.answer ?? {}), { status: c.status })))
    const got = await httpApi("/").answerPrompt({ agent: "a", request: "abcde", behavior: "allow", proof: "cHJvb2Y" })
      .then((sent) => ({ sent }), (error: unknown) => ({ error }))
    vi.unstubAllGlobals()
    if (c.status === 200 || c.status === 202) {
      const state = c.status === 202 ? "sent" : c.answer!.state
      expect(got).toEqual({ sent: state === "confirmed" ? { state, outcome: c.answer!.outcome } : { state } })
    } else if (c.status !== 401) {             // 401 is the client's signed-out path, as on every route
      expect((got as { error: AnswerRefused }).error).toMatchObject({ state: c.answer!.state, status: c.status })
      expect(failedOf((got as { error: unknown }).error).text).not.toBe("")
    }
  })
})

describe("RT-6.43 a click lands on what was read", () => {
  const buttonsOf = (html: string) => [...html.matchAll(/<button type="button" class="prompts__(allow|deny)"([^>]*)>/g)].map((m) => m[2])

  it("1: open prompts oldest first, the ended ones below", () => {
    const list = [row({ id: "abcde", asked: 30 }), row({ id: "abcdf", state: "closed", asked: 1 }), row({ id: "abcdg", asked: 10 })]
    expect(ordered(list).map((p) => p.id)).toEqual(["abcdg", "abcde", "abcdf"])
  })

  it("1: every change of order or content locks all buttons for a second, the first showing too", () => {
    const lock = new ShiftLock()
    const one = signatureOf([row()])
    expect(lock.left(one, 0)).toBe(LOCK_MS)
    expect(lock.left(one, LOCK_MS)).toBe(0)
    const two = signatureOf([row({ id: "abcdf" }), row()])
    expect(lock.left(two, 5000)).toBe(LOCK_MS)
    expect(lock.left(one, 5100)).toBe(LOCK_MS)   // back again: the rows moved again
    expect(signatureOf([row({ call: "x" })])).not.toBe(one)
    expect(signatureOf([row({ last: "refused" })])).not.toBe(one)
    expect(signatureOf([row({ asked: 1 })])).toBe(one)   // an age moves nothing
    expect(buttonsOf(render([row()])).every((a) => a.includes("disabled"))).toBe(true)
  })

  it("1: a status line that comes, changes or goes moves the rows: each locks again", () => {
    const watch = new LineWatch()
    const said = { text: "Not sent. Try again.", again: true }
    expect(watch.moved(null)).toBe(false)     // no line yet, nothing moved
    expect(watch.moved(said)).toBe(true)
    expect(watch.moved({ ...said })).toBe(false)
    expect(watch.moved(null)).toBe(true)      // cleared by the next click: the rows below move up
    expect(watch.moved({ ...said, again: false })).toBe(true)
    expect(watch.moved(said)).toBe(true)      // the buttons are back, and with them the row's own line
  })

  it.each([["salt", { salt: "EBESExQVFhcYGRobHB0eHw" }], ["tool", { tool: "Read" }], ["home", { home: "other" }],
    ["call", { call: '{"command":"rm"}' }], ["description", { description: "Other" }]] as [string, Partial<PermissionPrompt>][])(
    "2: another %s under the same agent and id takes the buttons for good", (_what, over) => {
      const { api } = fakeApi()
      expect(render([row()], { api })).toContain(">Allow<")
      const swapped = render([row(over)], { api })
      expect(swapped).not.toContain("<button")
      expect(swapped).toContain(CHANGED)
      expect(render([row()], { api })).toContain(CHANGED)   // the first text back: still the terminal
    })

  it("2: a row that never changed, or ended, is not marked", () => {
    const shown: Shown = new Map()
    expect(changedSince(shown, row({ call: null }))).toBe(false)
    expect(changedSince(shown, row())).toBe(false)
    expect(changedSince(shown, row({ state: "closed", call: null }))).toBe(false)
    expect(changedSince(shown, row({ id: "abcdf", call: "x" }))).toBe(false)
  })

  it("3: a refusal that comes after sent is shown and gives the buttons back", () => {
    const sent = saidOf({ state: "sent" }, "allow")
    expect(sent).toMatchObject({ again: false, waits: true })
    expect(shownSaid(sent, row())).toBe(sent)
    expect(shownSaid(sent, row({ last: "refused" }))).toEqual({ text: "The host refused the signature.", again: true })
    const stale = { ...sent, stale: true }   // the row said so before this answer went out
    expect(shownSaid(stale, row({ last: "refused" }))).toBe(stale)
    const done = saidOf({ state: "confirmed", outcome: "allowed" }, "allow")
    expect(shownSaid(done, row({ last: "refused" }))).toBe(done)
  })

  it("4: the record's copy breaks its lines and drops the defusing space; a signed text never does", () => {
    const record = render([row({ tool: null, call: null, description: null, salt: null, allow: null, answerable: false,
      text: "**Permission** @\u200bann\nBash: ls" })])
    expect(record).not.toContain("data-cp")
    expect(record).toContain('</bdo>\n<bdo dir="ltr" class="drawn"><span class="wrap-start wrap-start--marked"></span><span class="wrap-word">Bash:</span> ls')
    expect(render([row({ call: '{"command":"a\\nb\u200b"}' })])).toContain('data-cp="000A"')
  })

  it("5: each row is a group named by tool, agent and id", () => {
    expect(render([row()])).toContain('role="group" class="prompts__card" aria-label="Bash, agent1, abcde"')
    expect(render([row({ agent: "a\u202e" })])).toContain('aria-label="Bash, a U+202E , abcde"')
  })

  it("has no for-you badge, a status line from the start, and keeps the DM for older servers", () => {
    const html = render([row()])
    expect(html).not.toContain("for you")
    expect(html).toContain('role="status" tabindex="-1"')
    expect(whereOf(row({ allow: null, where: "answer in the DM or the terminal; it may already be answered there" })))
      .toBe("Answer in the DM or at the terminal.")
  })

  it("says refusals in words, and knows when the list is old", () => {
    for (const state of ["no_right", "not_operator"]) expect(failedOf(new AnswerRefused(state, 403)).text).not.toContain(state)
    expect(failedOf(new TypeError("Failed to fetch")).text).toBe("No word from the console. Try again.")
    expect(listIsOld(new AnswerRefused("unknown", 404))).toBe(true)
    expect(listIsOld(new AnswerRefused("not_offered", 409))).toBe(true)
    expect(listIsOld(new AnswerRefused("rate", 429))).toBe(false)
  })

  it("reads no key list while no row has buttons", () => {
    const keysList = vi.fn()
    render([row({ answerable: false })], { api: { keysList } as unknown as ConsoleApi })
    expect(keysList).not.toHaveBeenCalled()
  })
})
