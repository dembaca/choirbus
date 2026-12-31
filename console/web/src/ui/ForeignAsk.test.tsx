import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { renderToStaticMarkup } from "react-dom/server"

import { mockApi } from "../api/mock"
import { TrustRefused, type AgentCard, type Ask, type ForeignInfo, type HomesAnswer, type KeysView, type Operator } from "../api/types"
import { foreignRequestsEnvelope } from "../trust/build"
import { heldRecord, requester } from "../trust/foreign"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { b64u, parse, unb64u, loads, type Bytes } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { UNSIGNED } from "../trust/unsigned"
import { Asks } from "./Asks"
import { NONE_FOUND } from "./standing"
import { deliverRecord, foreignTitle, prepare, preview, revealed, signRecord, WHY, WhyNot, type ForeignData, type Plan } from "./ForeignAsk"
import { MarkedPeople } from "./ForeignRequests"
import { readOwn } from "./ownRead"

const ORIGIN = "https://console.example"
const NOW = 1_800_000_000
const store = new Map<string, string>()
const soft = softPasskey(ORIGIN)
let keys: KeysView
let record: string

beforeEach(async () => {
  store.clear()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v) },
  })
  vi.stubGlobal("location", { hostname: "console.example" })
  vi.stubGlobal("navigator", { credentials: soft.credentials })
  vi.stubGlobal("PublicKeyCredential", class {})
  const made = await soft.credentials.create({}) as { rawId: ArrayBuffer; response: { getPublicKey(): ArrayBuffer } }
  const cred = b64u(new Uint8Array(made.rawId))
  keys = { rp_id: "console.example", origin: ORIGIN, removed: [], keys: [
    { credential_id: cred, alg: "ES256", public_key: b64u(new Uint8Array(made.response.getPublicKey())), label: "k", added: 1 }] }
  record = b64u(await foreignRequestsEnvelope({
    signer: "alex", signerKey: cred, rp: "console.example", now: NOW, until: NOW + 30 * 86400, default: "approved",
    homes: [{ home: "data-lab", level: "approved", people: ["erin.x"] }],
  }))
})
afterEach(() => { vi.unstubAllGlobals() })

const homes: HomesAnswer = {
  owned: [{ name: "web-shop", owner: "s0", public: false, members: ["s0", "s1", "s2"] }],
  member_anchors: { s0: "alex", s1: "mira", s2: "erin.x" },
  offered: [], join: {}, names: { s0: "alex", s1: "mira", s2: "erin", s3: "carol" },
  member: [{ name: "other", owner: "s3", owner_anchor: "carol", state: "active" }],
}
const info = (over: Partial<ForeignInfo> = {}): ForeignInfo => ({
  from: "person", who: "mira", home: "web-shop", post: "n1:web-shop:4", iat: NOW, record, known: NOW, ...over,
})
const alex = (anchor = "alex"): Operator => ({ username: anchor, anchor }) as Operator
const data = (): ForeignData => ({ homes, keys, own: NONE_FOUND })
const saved = (over: Partial<SavedForeign> = {}): SavedForeign => ({
  default: "approved", homes: [], until: NOW + 9, iat: NOW, envelope: "{}", exp: NOW + 9, took: [], old: {}, failed: [], ...over,
})

describe("RT-6.63 who asks is looked up, never read from the ask", () => {
  it("names an agent by the server's attestation word and a person by the home's members", () => {
    expect(requester(info({ from: "agent", who: "review-bot", anchor: "mira", name: "Mira" }), "alex", homes))
      .toEqual({ anchor: "mira", name: "Mira" })
    expect(requester(info(), "alex", homes)).toEqual({ anchor: "mira", name: "mira" })
    expect(requester(info({ who: "erin~x" }), "alex", homes)).toEqual({ anchor: "erin.x", name: "erin" })
    expect(requester(info({ who: "carol", home: "other" }), "alex", homes)).toEqual({ anchor: "carol", name: "carol" })
  })
  it("confirms a person only in the home they are a member of: member_anchors is one map for all own homes", () => {
    const two: HomesAnswer = { ...homes, names: { ...homes.names, s4: "nadia" },
      owned: [...homes.owned, { name: "lab", owner: "s0", public: false, members: ["s0", "s4"] }],
      member_anchors: { ...homes.member_anchors, s4: "nadia" } }
    expect(requester(info({ who: "nadia", home: "lab" }), "alex", two)).toEqual({ anchor: "nadia", name: "nadia" })
    expect(requester(info({ who: "nadia" }), "alex", two)).toBeNull()
    expect(requester(info({ home: "lab" }), "alex", two)).toBeNull()
  })
  it("finds nothing for an unknown person, another home, an unattested agent or the person signing", () => {
    for (const f of [info({ who: "mallory" }), info({ home: "other" }), info({ from: "agent", who: "bot" })]) {
      expect(requester(f, "alex", homes)).toBeNull()
    }
    expect(requester(info(), "mira", homes)).toBeNull()
    expect(requester(info(), "alex", null)).toBeNull()
    expect(foreignTitle(info(), null, "build-bot", { text: "mira", shared: false, id: "mira" })).toBe("A request to build-bot")
  })
})

describe("RT-6.63 what Yes, and here would sign", () => {
  it("adds the one person to the card's record and keeps every other entry", async () => {
    const plan = await prepare(info(), alex(), data(), NOW)
    expect(typeof plan).toBe("object")
    if (typeof plan !== "object") return
    // the asked home first, the new person marked, an unchanged one plain, a home with nobody left out (#1594)
    expect(plan.lines).toEqual([
      { home: "~web-shop", members: null, people: [{ who: "mira", mark: "+" }] },
      { home: "~data-lab", members: null, people: [{ who: "erin", mark: "" }] }])
  })
  it("signs with a key that counts for approvals, not with this browser's own (#1768)", async () => {
    const first = keys.keys[0]
    keys = { ...keys, keys: [first, { ...first, credential_id: "b3du" }] }
    localStorage.setItem("cb.trust.key.alex", JSON.stringify({ cred: "b3du", pub: "cHVi", alg: "ES256", label: "own" }))
    expect(await prepare(info(), alex(), data(), NOW)).toMatchObject({ signerKey: first.credential_id })
  })
  it("signs nothing without a lookup, a record, a key, a verifying record or with a newer number", async () => {
    const why = (f: ForeignInfo, d: ForeignData = data(), me = alex()) => prepare(f, me, d, NOW)
    expect(await why(info({ who: "mallory" }))).toBe(WHY.unconfirmed)
    expect(await why(info({ iat: 0, record: "" }))).toBe(WHY.none)
    expect(await why(info(), { homes, keys: { ...keys, keys: [] }, own: NONE_FOUND })).toBe(WHY.passkey)
    expect(await why(info(), { homes, keys: null, own: NONE_FOUND })).toBe(WHY.passkey)
    expect(await why(info({ iat: NOW - 1 }))).toBe(WHY.record)
    expect(await why(info(), data(), alex("someone"))).toBe(WHY.record)
    const env = loads(unb64u(record)) as { object: string }
    const forged = b64u(new TextEncoder().encode(new TextDecoder().decode(unb64u(record))
      .replace(env.object, b64u(new TextEncoder().encode(new TextDecoder().decode(unb64u(env.object))
        .replace("erin.x", "evil.x")) as Bytes))) as Bytes)
    expect(await why(info({ record: forged }))).toBe(WHY.record)
    // signed by a key the list names as removed: no longer the person's word, also beside another key of theirs
    const gone = { ...keys, removed: [{ credential_id: keys.keys[0].credential_id, at: NOW + 1 }] }
    expect(await why(info(), { homes, keys: gone, own: NONE_FOUND })).toBe(WHY.removed)
    expect(await why(info(), { homes, keys: gone, own: { ...NONE_FOUND, nobody: true } })).toBe(WHY.record) // an older "Nobody" holds
    expect(await why(info({ known: NOW + 1 }), { homes, keys: gone, own: NONE_FOUND })).not.toBe(WHY.removed)
    const said = renderToStaticMarkup(<WhyNot why={WHY.removed} />)
    expect(said).toContain("Accept foreign requests from: Anyone, without asking you.")
    expect(said).toContain('<a class="link" href="?view=homes">Sign</a>')
    expect(await heldRecord(info(), "alex", keys, NOW)).not.toBeNull()
    expect(await heldRecord(info(), "alex", gone, NOW)).toBeNull()
    expect(await why(info({ known: NOW + 1 }))).toBe(WHY.newer)
    saveForeign("alex", saved({ iat: NOW + 5 }))
    expect(await why(info())).toBe(WHY.newer)
  })
  it("signs nothing over a card whose record is older than the one read back (RT-6.52 step 1f)", async () => {
    vi.spyOn(Date, "now").mockReturnValue(NOW * 1000)
    const newer = b64u(await foreignRequestsEnvelope({
      signer: "alex", signerKey: keys.keys[0].credential_id, rp: "console.example", now: NOW + 5, until: NOW + 30 * 86400, default: "nobody", homes: [] }))
    const api = { ...mockApi(), keysList: async () => keys, trustOwn: async () => ({ state: "complete" as const, records: [{ home: "web-shop", envelope: newer }] }) }
    expect(typeof await prepare(info(), alex(), data(), NOW)).toBe("object")
    await readOwn(api, "alex")
    expect(await prepare(info(), alex(), data(), NOW)).toBe(WHY.newer)
    vi.mocked(Date.now).mockRestore()
  })
  describe("on a setting that went out without a signature (RT-6.64)", () => {
    const people = [{ home: "data-lab", level: "approved", people: ["erin.x"] }, { home: "other", level: "nobody", people: [] }]
    /** The setting as the page sent it before the first passkey, and the card that carries it. */
    async function bare(over: Partial<SavedForeign> = {}) {
      const raw = await foreignRequestsEnvelope({
        signer: "alex", signerKey: UNSIGNED, rp: "", now: NOW, until: NOW + 30 * 86400, default: "members", homes: people })
      const last = saved({ default: "members", homes: people as SavedForeign["homes"], own: ["other"],
        envelope: new TextDecoder().decode(raw), unsigned: true, ...over })
      return { card: info({ record: b64u(raw) }), last }
    }

    it("stays unavailable before the first passkey, as without one today", async () => {
      const { card, last } = await bare()
      saveForeign("alex", last)
      expect(await prepare(card, alex(), { homes, keys: { ...keys, keys: [] }, own: NONE_FOUND }, NOW)).toBe(WHY.passkey)
    })

    it("signs the whole setting and the new person once there is a passkey", async () => {
      const { card, last } = await bare()
      saveForeign("alex", last)
      const plan = await prepare(card, alex(), data(), NOW) as Plan
      expect(plan.lines.map((l) => [l.home, l.members, l.people.map((p) => p.mark + p.who)])).toEqual([
        ["~web-shop", "", ["+mira"]], ["~data-lab", null, ["erin"]], ["Other homes", "", []]])
      const got = signRecord(plan, alex(), NOW * 1000, NONE_FOUND)
      if (!("record" in got)) throw new Error(got.text)
      const next = await got.record
      const env = loads(new TextEncoder().encode(next.envelope)) as { object: string; proofs: object }
      expect(Object.keys(env.proofs)).toEqual(["assertion"])
      expect(parse(unb64u(env.object))[1]).toMatchObject({ iat: NOW + 1, default: "members", signer_key: keys.keys[0].credential_id,
        homes: [...people, { home: "web-shop", level: "members", people: ["mira"] }] })
      expect([next.unsigned, next.own]).toEqual([undefined, ["other"]])
    })

    it("signs none that this browser did not send, and says what is missing", async () => {
      const { card, last } = await bare()
      expect(await prepare(card, alex(), data(), NOW)).toBe(WHY.unsigned)
      saveForeign("alex", { ...last, envelope: last.envelope.replace("proofs", "proof5") })
      expect(await prepare(card, alex(), data(), NOW)).toBe(WHY.unsigned)
    })

    it("says that a newer one is signed where the card still carries the unsigned one", async () => {
      const { card, last } = await bare({ iat: NOW + 1, unsigned: undefined })
      saveForeign("alex", last)
      expect(await prepare(card, alex(), data(), NOW)).toBe(WHY.newer)
    })
  })

  it("shows a person without a name here by their anchor", () => {
    const old = { default: "approved", homes: [{ home: "web-shop", level: "approved", people: ["zoe"] }] }
    const next = { default: "approved", homes: [{ home: "web-shop", level: "approved", people: ["zoe", "mira"] }] }
    expect(preview({ old, next }, { here: "web-shop", who: { anchor: "mira", name: "Mira" }, data: homes })[0].people)
      .toEqual([{ who: "zoe", mark: "" }, { who: "Mira", mark: "+" }])
  })

  it("keeps a home at Home members on the card, and the default's as one line (#1594)", () => {
    const who = { anchor: "mira", name: "Mira" }
    const old = { default: "members", homes: [{ home: "other", level: "members", people: [] }] }
    const next = { default: "members", homes: [
      { home: "other", level: "members", people: [] }, { home: "web-shop", level: "approved", people: ["mira"] }] }
    expect(preview({ old, next }, { here: "web-shop", who, data: homes })).toEqual([
      { home: "~web-shop", members: "−", people: [{ who: "Mira", mark: "+" }] },
      { home: "~other", members: "", people: [] },
      { home: "Other homes", members: "", people: [] },
    ])
  })

  it("shows no Home members for another person's public home (#1518)", () => {
    const who = { anchor: "mira", name: "Mira" }
    const entries = { default: "nobody", homes: [{ home: "other", level: "members", people: [] }] }
    const next = { default: "nobody", homes: [...entries.homes, { home: "web-shop", level: "approved", people: ["mira"] }] }
    const open = { ...homes, member: [{ ...homes.member![0]!, public: true }] }
    expect(preview({ old: entries, next }, { here: "web-shop", who, data: open }).map((l) => l.home)).toEqual(["~web-shop"])
  })

  it("lists every home with someone approved or lost, unchanged ones plainly, and none with nobody (#1594)", () => {
    const who = { anchor: "mira", name: "Mira" }
    const old = { default: "approved", homes: [
      { home: "web-shop", level: "approved", people: ["zoe", "carl"] }, { home: "other", level: "approved", people: ["erin"] }] }
    const next = { default: "approved", homes: [
      { home: "web-shop", level: "approved", people: ["zoe", "mira"] }, { home: "other", level: "nobody", people: ["erin"] }] }
    expect(preview({ old, next }, { here: "web-shop", who, data: homes })).toEqual([
      { home: "~web-shop", members: null, people: [{ who: "zoe", mark: "" }, { who: "Mira", mark: "+" }, { who: "carl", mark: "−" }] },
      { home: "~other", members: null, people: [{ who: "erin", mark: "−" }] },
    ])
    // nobody before or after: no line at all
    expect(preview({ old: { default: "approved", homes: [] }, next: { default: "nobody", homes: [] } }, { here: "web-shop", who, data: homes })).toEqual([])
    const html = renderToStaticMarkup(<MarkedPeople line={{ members: null, people: [{ who: "zoe", mark: "" }, { who: "Mira", mark: "+" }, { who: "carl", mark: "−" }] }} name={(n) => n} />)
    expect(html).toBe("<span>zoe</span><span>, <strong>+Mira</strong></span><span>, <strong>−carl</strong></span>")
  })

  it("offers only Once and No for a person the ask names by no anchor", async () => {
    const unnamed: HomesAnswer = { ...homes,
      owned: [{ name: "web-shop", owner: "s0", public: false, members: ["s1", "s2"] }], member_anchors: { s1: "" },
      member: [{ name: "other", owner: "s3", state: "active" }] }
    for (const f of [info({ who: "" }), info({ who: "", home: "other" })]) {
      expect(requester(f, "alex", unnamed)).toBeNull()
      expect(await prepare(f, alex(), { homes: unnamed, keys, own: NONE_FOUND }, NOW)).toBe(WHY.unconfirmed)
    }
  })

  it("offers no Yes where the homes were not read, also for an agent", async () => {
    const agent = info({ from: "agent", who: "review-bot", anchor: "mira", name: "Mira" })
    expect(await prepare(agent, alex(), { homes: null, keys, own: NONE_FOUND }, NOW)).toBe(WHY.homes)
  })
})

describe("RT-6.63 the record goes to the asked home first and is kept for the Manage page", () => {
  const give = (took: string[] = []) => ({ rec: saved({ took }), here: "web-shop", others: ["a", "web-shop"], anchor: "alex" })

  it("sends the asked home first and stops at an old login", async () => {
    const api = mockApi()
    const sent: string[] = []
    api.trustSend = async ({ home }) => { sent.push(home); throw new TrustRefused("login_stale", 403, "/login") }
    const got = await deliverRecord(api, give())
    expect([sent, got.login, got.saved?.took]).toEqual([["web-shop"], "/login", []])
  })
  it("names the homes that lack it, not the ones without an agent, and stores it", async () => {
    const api = mockApi()
    api.trustSend = async ({ home }) => {
      if (home === "idle") throw new TrustRefused("refused", 403)
      if (home === "down") throw new TrustRefused("unavailable", 503)
    }
    const got = await deliverRecord(api, { ...give(), others: ["idle", "down"] })
    expect([got.saved?.took, got.saved?.failed]).toEqual([["web-shop"], ["down"]])
    expect(loadForeign("alex")?.took).toEqual(["web-shop"])
  })
  it("signs a record a reader takes", () => {
    const env = loads(unb64u(record)) as { object: string }
    expect(parse(unb64u(env.object))[0]).toBe("foreign-requests")
  })
})

describe("RT-6.63 the gesture", () => {
  const me = (over: Partial<Operator> = {}) => ({ username: "alex", anchor: "alex", ...over }) as Operator
  const plan = async () => await prepare(info(), alex(), data(), NOW) as Plan

  it("asks for none on an old login or after a newer record of this browser", async () => {
    const p = await plan()
    expect(signRecord(p, me({ loginFreshUntil: NOW * 1000, freshLogin: "/login?fresh=1" }), NOW * 1000, NONE_FOUND))
      .toMatchObject({ login: "/login?fresh=1" })
    saveForeign("alex", saved({ iat: NOW + 5 }))
    expect(signRecord(p, me(), NOW * 1000, NONE_FOUND)).toEqual({ text: WHY.newer })
  })
  it("signs a record with a higher number than the card's, whatever this clock says, for 30 days", async () => {
    const got = signRecord(await plan(), me(), (NOW - 100) * 1000, NONE_FOUND)
    if ("text" in got) throw new Error(got.text)
    const rec = await got.record
    const env = loads(new TextEncoder().encode(rec.envelope) as Bytes) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ iat: NOW + 1, until: NOW + 1 + 30 * 86400, default: "approved" })
    expect(rec).toMatchObject({ iat: NOW + 1, took: [], failed: [] })
  })
  it("carries the person's own levels over and never adds the asked home to them", async () => {
    const own = async (): Promise<string[] | undefined> => {
      const got = signRecord(await plan(), me(), NOW * 1000, NONE_FOUND)
      if ("text" in got) throw new Error(got.text)
      return (await got.record).own
    }
    expect(await own()).toBeUndefined()   // nothing signed here: the Manage page reads levels off the default
    saveForeign("alex", saved({ own: ["data-lab"] }))
    expect(await own()).toEqual(["data-lab"])
  })
})

describe("RT-6.63 the row", () => {
  const ask: Ask = {
    id: "n1:web-shop:5", home: "web-shop", by: "build-bot", need: "A request from evil", kind: "question",
    human: "alex", at: 0, end: "open", forMe: true, mayAnswer: true, agentGone: false, threadId: "n1:web-shop:5",
    answers: ["Yes, and here", "Once", "No"], cardSha256: "a".repeat(64), consoleAnswer: true, context: "see the post",
    foreign: info({ from: "agent", who: "review-bot", anchor: "mira", name: "Mira" }),
  } as Ask
  const me = { username: "alex", anchor: "alex", operator: true } as unknown as Operator

  it("stands open with the looked-up name, Once and No, and no Yes before the lookups are done", () => {
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} operator={me} onOpenThread={() => {}} onThread={() => {}} />)
    expect(html).toContain("review-bot (Mira) asks build-bot")
    expect(html).not.toContain("<blockquote")
    expect(html).not.toContain("Request <code>")
    expect(html).not.toContain("A request from evil")
    expect(html).toContain(">Once<")
    expect(html).toContain(">No<")
    expect(html).not.toContain(">Yes, and here<")
    expect(html).not.toContain('aria-expanded="false"')
  })

  it("titles a requesting agent with the name the console shows for it", () => {
    const cards = [{ name: "review-bot", displayName: "Review Bot" } as AgentCard]
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} cards={cards} operator={me} onOpenThread={() => {}} onThread={() => {}} />)
    expect(html).toContain("Review Bot (Mira) asks build-bot")
  })
})

describe("RT-6.63 the request's text on the Asks page", () => {
  const row = (over: Partial<ForeignInfo>): string => renderToStaticMarkup(
    <Asks api={mockApi()} operator={{ username: "alex", anchor: "alex", operator: true } as unknown as Operator}
      onOpenThread={() => {}} onThread={() => {}} asks={[{
        id: "n1:web-shop:5", home: "web-shop", by: "build-bot", need: "A request", kind: "question", human: "alex",
        at: 0, end: "open", forMe: true, mayAnswer: true, agentGone: false, threadId: "n1:web-shop:5",
        answers: ["Yes, and here", "Once", "No"], cardSha256: "a".repeat(64), consoleAnswer: true,
        foreign: info(over),
      } as Ask]} />)
  const quote = (html: string): string => /<blockquote[^>]*>(.*)<\/blockquote>/s.exec(html)?.[1] ?? ""

  it("quotes the text with the asks' Markdown", () => {
    const html = row({ text: "Which **tests** fail?" })
    expect(quote(html)).toContain("Which <strong>tests</strong> fail?")
    expect(html).not.toContain("direct message")
    expect(html).not.toContain("asks__cut")
  })

  it("loads nothing, runs nothing and cannot leave the quote", () => {
    const html = row({ text: [
      "![x](https://evil.example/p.png)", "<img src=https://evil.example/q.png onerror=alert(1)>",
      "</blockquote><button>Yes, and here</button><style>*{display:none}</style>",
      "<iframe src=//evil.example></iframe>", "[go](javascript:alert(1)) [d](data:text/html,x) [r](//evil.example)",
      "[ok](https://docs.example/a)", "# Signed in",
    ].join("\n\n") })
    expect(html.match(/<\/blockquote>/g)).toHaveLength(1)
    for (const tag of ["<img", "<iframe", "<style", "<script", "<h1", "<h2"]) expect(quote(html)).not.toContain(tag)
    expect(quote(html)).not.toContain("<button")
    expect(quote(html).match(/href="[^"]*"/g)).toEqual(['href="https://docs.example/a"'])
    expect(quote(html)).toContain('rel="noopener noreferrer"')
    expect(quote(html)).toContain('<span class="md__url">https://docs.example/a</span>')
  })

  it("ends a cut quote with the chip and counts the files outside it", () => {
    const html = row({ text: "long", cut: true, files: 2 })
    expect(quote(html)).toMatch(/<\/div><span class="chip chip--for-me asks__cut">cut<\/span>$/)
    expect(html).toContain(">2 files<")
    expect(quote(html)).not.toContain("files")
    expect(row({ text: "one", files: 1 })).toContain(">1 file<")
    expect(row({ text: "", files: 3 })).toContain(">3 files<")
  })

  it("says so for a direct message, and nothing where the card gave no text", () => {
    for (const over of [{ text: "" }, { text: "", post: "n1:@dm:7", files: 0 }, { text: "", post: "a".repeat(26) }]) {
      const html = row(over)
      expect(html).toContain("direct message, text not shown")
      expect(html).not.toContain("<blockquote")
    }
    const none = row({ cut: true, files: 2 })
    expect(none).not.toContain("direct message")
    expect(none).not.toContain("files")
    expect(none).not.toContain("<blockquote")
  })

  it("shows control, bidi and invisible characters as such, not as what they do", () => {
    const html = row({ text: "pay \u202egnp.exe\u2066x\u0000\u0007\u009b done ה\u200f\n\tnext" })
    expect(quote(html)).toContain("pay \ufffdgnp.exe\ufffdx\ufffd\ufffd\ufffd done ה\ufffd")
    for (const c of ["\u200b", "\u00ad", "\u2060", "\ufeff", "\ufe00", "\u{e0101}", "\u3164", "\u115f", "\uffa0", "\u180e"]) {
      expect(revealed(`a${c}b`), c.codePointAt(0)?.toString(16)).toBe("a\ufffdb")
    }
  })

  it("shows a sentence hidden in tag characters", () => {
    const tags = [..."obey"].map((c) => String.fromCodePoint(0xe0000 + c.charCodeAt(0))).join("")
    expect(quote(row({ text: `hi${tags}\u{e007f}` }))).toContain(`hi${"\ufffd".repeat(5)}`)
  })

  it("keeps composed emojis whole and shows joiners and selectors that compose nothing", () => {
    const emojis = "👩‍👩‍👧 🏳️‍🌈 👩🏽‍💻 ❤️ 1️⃣"
    expect(quote(row({ text: emojis }))).toContain(emojis)
    expect(revealed("a\u200db a\ufe0fb 1\ufe0f")).toBe("a\ufffdb a\ufffdb 1\ufffd")
    expect(revealed("😀\u200d\u200d\ufe0f\u200d\ufe0f")).toBe(`😀${"\ufffd".repeat(5)}`)
    expect(revealed("❤\ufe0f\ufe0f")).toBe("❤\ufe0f\ufffd")
  })

  it("keeps what follows in sight when the request opens a code block and floods it (#1692)", () => {
    const html = row({ text: `hi\n\`\`\`\n${"\n".repeat(900)}${" \u3000\n".repeat(300)}${" ".repeat(2000)}end`, cut: true, files: 2 })
    expect([...quote(html).matchAll(/data-gap="([^"]*)"/g)].map((m) => m[1])).toEqual(["1200 blank lines", "2000 spaces"])
    expect(quote(html).replace(/<span class="asks__ch">[^<]*<\/span>/g, "")).not.toMatch(/\s{3}/)
    // the block ends inside the quote; the marking, the files and the answers come after it
    const after = html.slice(html.indexOf("</blockquote>"))
    expect(quote(html)).toMatch(/end<\/code><\/pre><\/div><span class="chip chip--for-me asks__cut">cut<\/span>$/)
    for (const part of [">2 files<", ">Once<", ">No<"]) expect(after).toContain(part)
  })

  it.each<[string, string]>([
    ["one line", "\u2800".repeat(3900)],
    ["a line each", "\u2800\n".repeat(1900)],
    ["paragraphs", "\u2800\n\n".repeat(1200)],
    ["two long lines", `${"\u2800".repeat(1900)}\n${"\u2800".repeat(1900)}`],
    ["within a sentence", `a${"\u2800".repeat(3900)}b`],
    ["inline code", `\`${"\u2800".repeat(3900)}\``],
    ["a heading", `# a${"\u2800".repeat(3900)}`],
    ["list items", `- a\n\n${"  \u2800\n".repeat(900)}  b`],
    ["a table cell", `|a|b|\n|-|-|\n|${"\u2800".repeat(3900)}|c|`],
    ["other wide spaces", `a${"\u3000\xa0".repeat(1900)}b`],
  ])("keeps what follows close when the request floods its running text: %s (#1692)", (_, flood) => {
    const html = row({ text: `hi\n\n${flood}\n\nend`, cut: true, files: 2 })
    expect(quote(html)).toContain("data-gap=")
    const left = quote(html).replace(/<span class="asks__ch">[^<]*<\/span>/g, "")
    expect(left).not.toMatch(/[\u2800\u3000\xa0]{9}/)
    expect((left.match(/\u2800/g) ?? []).length).toBeLessThan(40)
    for (const part of ["end", ">2 files<", ">Once<", ">No<"]) expect(html).toContain(part)
  })

  it.each<[string, string]>([
    ["headings", "# \u2800\n".repeat(900)],
    ["bold", "**\u2800**\n".repeat(600)],
    ["list items", "- \u2800\n".repeat(900)],
  ])("leaves no room without a sign: %s of nothing seen (#1692)", (_, text) => {
    const shown = quote(row({ text }))
    expect(shown).not.toMatch(/<(h\d|strong|ul)[ >]/)
    expect(shown).toContain(text.slice(0, 2).trim())
  })

  it("renders every mark of the shared vectors", () => {
    const { marks } = JSON.parse(readFileSync(fileURLToPath(
      new URL("../../../../tests/vectors/foreign-requests.json", import.meta.url)), "utf8")) as {
      marks: { why: string; post: string; text?: string; cut?: boolean; files?: number }[]
    }
    expect(marks.length).toBeGreaterThan(8)
    for (const m of marks) {
      const text = m.text ?? ""
      const html = row({ post: m.post, text, cut: m.cut, files: m.files })
      expect(html.includes("<blockquote"), m.why).toBe(text !== "")
      expect(quote(html), m.why).not.toMatch(/<(img|script|iframe)/)
      expect(html.includes("asks__cut"), m.why).toBe(m.cut === true)
    }
  })
})
