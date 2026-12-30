import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"
import type { KeysView } from "../api/types"
import { approvalsAt, ownSettings, requestsAt, SUBJECT_KEEPS, type Delivered, type Found, type OwnSettings } from "./ownSettings"
import { b64u, loads, unb64u, type Json } from "./signedobj"
import { envelope } from "./build"

// The page's reader of a person's own trust subjects against the vectors the hosts answer too
// (tests/vectors/own-settings.json, mcp/tests/test_own_settings_vectors.py; RT-6.52 step 10a, #1595).
type Answer = { state: string; at?: number; why?: string; iat?: number }
interface Case {
  why: string; now: number; keys?: KeysView; records: { home: string; raw: string; times?: number }[]
  want: {
    "chat-approvals": Answer; "foreign-requests": Answer; follow: Record<string, Answer>; pattern: Record<string, Answer>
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
    for (const kind of ["follow", "pattern"] as const) {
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

  it("counts a subject as full at the stream's number", () => {
    expect(SUBJECT_KEEPS).toBe(vectors.subject_keeps)
  })

  it("refuses a mandate record by kind, the settings stay readable (#1383: PROOFS knows the kind)", async () => {
    const c = vectors.cases.find((x) => Object.keys(x.want.follow).length > 0) as Case
    const records = delivered(c)
    const mandate = envelope(
      { v: 1, kind: "mandate", signer: vectors.me, signer_key: "AA", home: records[0].home,
        coordinator: "web", until: c.now + 30 * 86400, note: "", iat: c.now, exp: c.now + 600,
        nonce: b64u(new Uint8Array(16)) },
      { assertion: { authenticator_data: b64u(new Uint8Array(4)), client_data_json: b64u(new Uint8Array(4)),
                     signature: b64u(new Uint8Array(4)) } })
    const got = await ownSettings([...records, { home: records[0].home, raw: mandate }],
                                 vectors.me, c.keys ?? vectors.keys, c.now)
    const base = await read(c)
    expect(got.refused.filter((r) => r.kind === "mandate")).toEqual([
      { at: records.length, home: records[0].home, kind: "mandate", iat: c.now, reason: "kind" }])
    expect(got.approvals).toEqual(base.approvals)
    expect(got.requests).toEqual(base.requests)
  })
})
