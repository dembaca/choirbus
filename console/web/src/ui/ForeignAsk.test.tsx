import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"

import { mockApi } from "../api/mock"
import { TrustRefused, type Ask, type ForeignInfo, type HomesAnswer, type KeysView, type Operator } from "../api/types"
import { foreignRequestsEnvelope } from "../trust/build"
import { noteSigned, preview, requester, withPerson } from "../trust/foreign"
import { b64u, parse, unb64u, loads, type Bytes } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { Asks } from "./Asks"
import { deliverRecord, foreignTitle, prepare, signRecord, WHY, type ForeignData, type Plan } from "./ForeignAsk"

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
  owned: [{ name: "web-shop", owner: "s0", public: false, member_anchors: { s1: "mira", s2: "erin.x" } }],
  offered: [], join: {}, names: { s1: "mira", s2: "erin", s3: "carol" },
  member: [{ name: "other", owner: "s3", owner_anchor: "carol", state: "active" }],
}
const info = (over: Partial<ForeignInfo> = {}): ForeignInfo => ({
  from: "person", who: "mira", home: "web-shop", post: "n1:web-shop:4", iat: NOW, record, known: NOW, ...over,
})
const data = (): ForeignData => ({ homes, keys })

describe("RT-6.63 who asks is looked up, never read from the ask", () => {
  it("names an agent by the server's attestation word and a person by the home's members", () => {
    expect(requester(info({ from: "agent", who: "review-bot", anchor: "mira", name: "Mira" }), "alex", homes))
      .toEqual({ anchor: "mira", name: "Mira" })
    expect(requester(info(), "alex", homes)).toEqual({ anchor: "mira", name: "mira" })
    expect(requester(info({ who: "erin~x" }), "alex", homes)).toEqual({ anchor: "erin.x", name: "erin" })
    expect(requester(info({ who: "carol", home: "other" }), "alex", homes)).toEqual({ anchor: "carol", name: "carol" })
  })
  it("finds nothing for an unknown person, another home, an unattested agent or the person signing", () => {
    for (const f of [info({ who: "mallory" }), info({ home: "other" }), info({ from: "agent", who: "bot" })]) {
      expect(requester(f, "alex", homes)).toBeNull()
    }
    expect(requester(info(), "mira", homes)).toBeNull()
    expect(requester(info(), "alex", null)).toBeNull()
    expect(foreignTitle(info(), null, "build-bot")).toBe("A request to build-bot")
  })
})

describe("RT-6.63 what Yes, and here would sign", () => {
  it("adds the one person to the card's record and keeps every other entry", async () => {
    const plan = await prepare(info(), "alex", data(), NOW)
    expect(typeof plan).toBe("object")
    if (typeof plan !== "object") return
    expect(plan.homes).toEqual([
      { home: "data-lab", level: "approved", people: ["erin.x"] },
      { home: "web-shop", level: "approved", people: ["mira"] },
    ])
    expect(plan.lines.map((l) => [l.home, l.people.map((p) => p.name)])).toEqual(
      [["web-shop", ["mira"]], ["data-lab", ["erin"]]])
    expect(plan.lines[0].people[0].added).toBe(true)
  })
  it("signs nothing without a lookup, a record, a key, a verifying record or with a newer number", async () => {
    const why = (f: ForeignInfo, d: ForeignData = data(), me = "alex") => prepare(f, me, d, NOW)
    expect(await why(info({ who: "mallory" }))).toBe(WHY.unconfirmed)
    expect(await why(info({ iat: 0, record: "" }))).toBe(WHY.none)
    expect(await why(info(), { homes, keys: { ...keys, keys: [] } })).toBe(WHY.passkey)
    expect(await why(info(), { homes, keys: null })).toBe(WHY.passkey)
    expect(await why(info({ iat: NOW - 1 }))).toBe(WHY.record)
    expect(await why(info(), data(), "someone")).toBe(WHY.record)
    const env = loads(unb64u(record)) as { object: string }
    const forged = b64u(new TextEncoder().encode(new TextDecoder().decode(unb64u(record))
      .replace(env.object, b64u(new TextEncoder().encode(new TextDecoder().decode(unb64u(env.object))
        .replace("erin.x", "evil.x")) as Bytes))) as Bytes)
    expect(await why(info({ record: forged }))).toBe(WHY.record)
    expect(await why(info({ known: NOW + 1 }))).toBe(WHY.newer)
    noteSigned("alex", NOW + 5)
    expect(await why(info())).toBe(WHY.newer)
  })
  it("gives a home without an entry the default's level and never a person twice", () => {
    const old = { default: "members", homes: [{ home: "a", level: "approved", people: ["mira"] }] }
    expect(withPerson(old, "b", "mira")[1]).toEqual({ home: "b", level: "members", people: ["mira"] })
    expect(withPerson(old, "a", "mira")[0].people).toEqual(["mira"])
    expect(preview(old.homes, "a", { anchor: "mira", name: "Mira" }, null)[0].people[0].name).toBe("Mira")
  })
})

describe("RT-6.63 the record goes to the asked home first", () => {
  const raw = new TextEncoder().encode("{}")
  it("sends nothing further and throws where the asked home does not take it", async () => {
    const api = mockApi()
    const sent: string[] = []
    api.trustSend = async ({ home }) => { sent.push(home); throw new TrustRefused("login_stale", 403, "/login") }
    let took = false
    await expect(deliverRecord(api, { raw, here: "web-shop", others: ["web-shop", "a"], took: () => { took = true } })).rejects.toThrow(TrustRefused)
    expect([sent, took]).toEqual([["web-shop"], false])
  })
  it("names the other homes that did not take it, not the ones without an agent", async () => {
    const api = mockApi()
    api.trustSend = async ({ home }) => {
      if (home === "idle") throw new TrustRefused("refused", 403)
      if (home === "down") throw new TrustRefused("unavailable", 503)
    }
    expect(await deliverRecord(api, { raw, here: "web-shop", others: ["idle", "down", "web-shop"], took: () => {} })).toEqual(["down"])
  })
  it("signs a record a reader takes", () => {
    const env = loads(unb64u(record)) as { object: string }
    expect(parse(unb64u(env.object))[0]).toBe("foreign-requests")
  })
})

describe("RT-6.63 the gesture", () => {
  const me = (over: Partial<Operator> = {}) => ({ username: "alex", anchor: "alex", ...over }) as Operator
  const plan = async () => await prepare(info(), "alex", data(), NOW) as Plan

  it("asks for none on an old login or after a newer record of this browser", async () => {
    const p = await plan()
    expect(signRecord(p, me({ loginFreshUntil: NOW * 1000, freshLogin: "/login?fresh=1" }), NOW, NOW * 1000))
      .toMatchObject({ login: "/login?fresh=1" })
    noteSigned("alex", NOW + 5)
    expect(signRecord(p, me(), NOW, NOW * 1000)).toEqual({ text: WHY.newer })
  })
  it("signs a record with a higher number than the card's, whatever this clock says, for 30 days", async () => {
    const got = signRecord(await plan(), me(), NOW, (NOW - 100) * 1000)
    if ("text" in got) throw new Error(got.text)
    const env = loads(unb64u(b64u(await got.raw as Bytes))) as { object: string }
    expect(parse(unb64u(env.object))[1]).toMatchObject({ iat: NOW + 1, until: NOW + 1 + 30 * 86400, default: "approved" })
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
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} operator={me} onThread={() => {}} />)
    expect(html).toContain("review-bot (Mira) asks build-bot")
    expect(html).not.toContain("A request from evil")
    expect(html).toContain(">Once<")
    expect(html).toContain(">No<")
    expect(html).not.toContain(">Yes, and here<")
    expect(html).not.toContain('aria-expanded="false"')
  })
})
