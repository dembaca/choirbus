import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it, vi } from "vitest"
import type { KeysView } from "../api/types"
import { patternEnvelope } from "./build"
import { softPasskey } from "./softPasskey"
import { approvalsAt, ownPatterns, ownSettings, patternOf, requestsAt, SUBJECT_KEEPS, type Delivered, type Found, type OwnSettings } from "./ownSettings"
import { b64u, loads, TERM_MAX, unb64u, type Json } from "./signedobj"

// The page's reader of a person's own trust subjects against the vectors the hosts answer too
// (tests/vectors/own-settings.json, mcp/tests/test_own_settings_vectors.py; RT-6.52 step 10a, #1595).
type Answer = { state: string; at?: number; why?: string; iat?: number }
interface Case {
  why: string; now: number; keys?: KeysView; records: { home: string; raw: string; times?: number }[]
  want: {
    "chat-approvals": Answer; "foreign-requests": Answer; follow: Record<string, Answer>; pattern: Record<string, Answer>; mandate: Record<string, Answer>
    refused: { at: number; reason: string }[]; unsigned: { at: number; kind: string }[]; full: string[]
    levels: Record<string, [string, string, string[]]>
  }
}
const vectors = JSON.parse(readFileSync(
  fileURLToPath(new URL("../../../../tests/vectors/own-settings.json", import.meta.url)), "utf8")) as {
  me: string; subject_keeps: number; keys: KeysView; cases: Case[]
}

const delivered = (c: Case): Delivered[] => c.records.flatMap(({ home, raw, times }) =>
  Array.from({ length: times ?? 1 }, () => ({ home, raw: unb64u(raw) })))

const read = (c: Case, me = vectors.me): Promise<OwnSettings> => ownSettings(delivered(c), me, c.keys ?? vectors.keys, c.now)

/** The answer in the vectors' words. The record itself must be the one that came at its place. */
function answer(found: Found<object>, records: Delivered[]): Answer {
  if (found.state === "doubt") return { state: found.state, why: found.why, iat: found.iat }
  if (!("record" in found)) return found
  const object = (loads(records[found.at].raw) as { object: string }).object
  expect(found.record).toEqual(loads(unb64u(object)))
  return { state: found.state, at: found.at }
}

describe("RT-6.52 step 10a the person's own settings, read back and checked in the browser (shared vectors)", () => {
  it.each(vectors.cases)("$why", async (c) => {
    const records = delivered(c)
    const got = await read(c)
    expect(got.refused.map(({ at, reason }) => ({ at, reason }))).toEqual(c.want.refused)
    expect(got.unsigned.map(({ at, kind }) => ({ at, kind }))).toEqual(c.want.unsigned)
    expect([...got.refused, ...got.unsigned].every((r) => r.home === records[r.at].home)).toBe(true)
    expect(answer(got.approvals, records)).toEqual(c.want["chat-approvals"])
    expect(answer(got.requests, records)).toEqual(c.want["foreign-requests"])
    for (const kind of ["follow", "pattern", "mandate"] as const) {
      expect(Object.fromEntries([...got[kind]].map(([home, f]) => [home, answer(f, records)]))).toEqual(c.want[kind])
    }
    expect(got.full).toEqual(c.want.full)
    const homes = Object.keys(c.want.levels)
    expect(Object.fromEntries(homes.map((h) => [h, [approvalsAt(got, h), ...requestsAt(got, h)]]))).toEqual(c.want.levels)
  })

  it("takes the anchor in a subject's spelling too", async () => {
    const c = vectors.cases.find((x) => x.want["chat-approvals"].state === "in-force") as Case
    expect(await read(c, vectors.me.replaceAll(".", "~"))).toEqual(await read(c))
  })

  it("says of a refused record what kind it claims and its number, where that can be read", async () => {
    const c = vectors.cases.find((x) => x.want.refused[0]?.reason === "signer-key") as Case
    const { at } = c.want.refused[0]
    const object = loads(unb64u((loads(delivered(c)[at].raw) as { object: string }).object)) as Record<string, Json>
    expect((await read(c)).refused[0]).toMatchObject({ at, kind: object.kind, iat: object.iat })
  })

  it.each(["rp_id", "origin"] as const)("a removed key ends its record also where none is left on the list, but not by a list without its %s (#1768)", async (field) => {
    const c = vectors.cases.find((x) => x.records.length === 1 && Object.values(x.want.pattern).some((p) => p.state === "ended")) as Case
    const at = c.now, all = c.keys ?? vectors.keys
    const keys = { ...all, keys: [], removed: all.keys.map((k) => ({ credential_id: k.credential_id, at })) }
    const got = await read({ ...c, keys })
    expect(got.refused).toMatchObject([{ reason: "not-pinned", gone: at }])
    expect([...got.pattern.values()]).toMatchObject([{ state: "doubt", why: "suspended" }])
    const without = await read({ ...c, keys: { ...keys, [field]: "" } })
    expect(without.refused[0]).not.toHaveProperty("gone")
    expect([...without.pattern.values()]).toEqual([{ state: "none" }])
  })

  it("counts a subject as full at the stream's number", () => {
    expect(SUBJECT_KEEPS).toBe(vectors.subject_keeps)
  })
})

describe("the person's `pattern` records read back (RT-6.70 step 8)", () => {
  const origin = "https://console.example", soft = softPasskey(origin), NOW = 1_800_000_000
  const person = async (): Promise<{ keys: KeysView; cred: string }> => {
    const made = await soft.credentials.create({}) as { rawId: ArrayBuffer; response: { getPublicKey(): ArrayBuffer } }
    const cred = b64u(new Uint8Array(made.rawId))
    return { cred, keys: { rp_id: "console.example", origin, removed: [], keys: [{ credential_id: cred, alg: "ES256",
      public_key: b64u(new Uint8Array(made.response.getPublicKey())), label: "k", added: 1 }] } }
  }
  const signed = async (cred: string, iat: number, reviewers: boolean, home = "alpha", subject = home): Promise<Delivered> => {
    vi.stubGlobal("navigator", { credentials: soft.credentials })
    vi.stubGlobal("window", { PublicKeyCredential: class {} })
    vi.stubGlobal("PublicKeyCredential", class {})
    const raw = await patternEnvelope({ signer: "ann", signerKey: cred, home, pattern: "ad-hoc", now: iat,
      until: iat + TERM_MAX, rp: "console.example", reviewers })
    return { home: subject, raw }
  }

  it("takes the newest of the home by the person's key, and knows none, ended and doubt", async () => {
    const { cred, keys } = await person()
    const other = await person()
    const at = async (records: Delivered[], now = NOW) => patternOf(await ownPatterns(records, "ann", keys, now), "alpha")
    const older = await signed(cred, NOW - 100, true), newer = await signed(cred, NOW - 50, false)
    expect(await at([])).toEqual({ state: "none" })
    expect(await at([newer, older])).toMatchObject({ state: "in-force", record: { iat: NOW - 50 } })
    expect(await at([older], NOW + TERM_MAX)).toMatchObject({ state: "ended" })
    expect(await at([await signed(cred, NOW - 40, true, "beta", "alpha")])).toEqual({ state: "none" }) // not this home's
    expect(await at([older, await signed(other.cred, NOW - 10, true)])).toMatchObject({ state: "doubt", why: "suspended" })
    expect(await at(Array.from({ length: SUBJECT_KEEPS }, () => ({ home: "alpha", raw: new Uint8Array([1]) })))).toEqual({ state: "unknown" })
    // of one second the record without reviewers counts, whatever came first
    const tie = [await signed(cred, NOW - 5, false), await signed(cred, NOW - 5, true)]
    for (const order of [tie, [...tie].reverse()]) {
      expect((await at(order) as { record: object }).record).not.toHaveProperty("reviewers")
    }
    vi.unstubAllGlobals()
  })

  it("is in doubt over a record dated ahead, numbered by it, and over one it has no key to check", async () => {
    const { cred, keys } = await person()
    const older = await signed(cred, NOW - 100, true), ahead = await signed(cred, NOW + 7200, false)
    const at = async (records: Delivered[], list = keys) => patternOf(await ownPatterns(records, "ann", list, NOW), "alpha")
    for (const order of [[older, ahead], [ahead, older]]) {
      expect(await at(order)).toEqual({ state: "doubt", why: "future", iat: NOW + 7200 })
    }
    // a list left without keys: the record is by a key no longer on it, so its home is in doubt (#1768)
    expect(await at([older], { ...keys, keys: [] })).toEqual({ state: "doubt", why: "suspended", iat: NOW - 100 })
    expect(await at([], { ...keys, keys: [] })).toEqual({ state: "none" })
    vi.unstubAllGlobals()
  })

  it("counts a record's time ahead only once its signature checked, also for the next number", async () => {
    const { cred, keys } = await person()
    const other = await person()
    const older = await signed(cred, NOW - 100, true), ahead = await signed(cred, NOW + 7200, false)
    const at = async (records: Delivered[]) => patternOf(await ownPatterns(records, "ann", keys, NOW), "alpha")
    // the proofs of another record of the person's: its signature does not check
    const swapped = (raw: Delivered["raw"], from: Delivered["raw"]): Delivered => {
      const env = loads(raw) as Record<string, Json>
      return { home: "alpha", raw: new TextEncoder().encode(JSON.stringify({ ...env, proofs: (loads(from) as Record<string, Json>).proofs })) }
    }
    const unchecked = [await signed(other.cred, NOW + 7200, false), swapped(ahead.raw, older.raw)]
    for (const bad of unchecked) {
      for (const order of [[older, bad], [bad, older]]) {
        // the record in force stays, and with it the number the next record is signed above
        expect(await at(order)).toMatchObject({ state: "in-force", record: { iat: NOW - 100 } })
      }
      expect(await at([bad])).toEqual({ state: "none" })
    }
    expect(await at([older, ahead, ...unchecked])).toEqual({ state: "doubt", why: "future", iat: NOW + 7200 })
    vi.unstubAllGlobals()
  })

  it("cannot tell a home's pattern where no key on the list could check its record", async () => {
    const { cred, keys } = await person()
    const other = await person()
    const at = async (records: Delivered[], list: KeysView) => patternOf(await ownPatterns(records, "ann", list, NOW), "alpha")
    const mine = await signed(cred, NOW - 100, true), ahead = await signed(cred, NOW + 7200, true)
    const unusable = { ...keys, rp_id: "", origin: "" }
    for (const records of [[mine], [ahead], [mine, ahead]]) expect(await at(records, unusable)).toEqual({ state: "unknown" })
    expect(await at([mine], { ...unusable, keys: [] })).toEqual({ state: "unknown" })
    // an empty list that can be used: the person's record is by a key that is not on it (#1768)
    expect(await at([mine], { ...keys, keys: [] })).toEqual({ state: "doubt", why: "suspended", iat: NOW - 100 })
    // another person's record: on an empty list no key can check it, so nothing can be told of the person's own
    const bob = { home: "alpha", raw: await patternEnvelope({ signer: "bob", signerKey: other.cred, home: "alpha", pattern: "ad-hoc",
      now: NOW - 50, until: NOW - 50 + TERM_MAX, rp: "console.example", reviewers: true }) }
    expect(await at([bob], { ...keys, keys: [] })).toEqual({ state: "unknown" })
    // a list with keys tells it is not the person's: it counts for nothing, as at the hosts
    expect(await at([bob], keys)).toEqual({ state: "none" })
    vi.unstubAllGlobals()
  })
})
