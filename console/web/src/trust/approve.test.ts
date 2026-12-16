import { beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import type { Ask } from "../api/types"
import { certHomes, needsProof, proofFor, type Signing } from "./approve"
import { sign } from "./passkey"
import type { SessionRecord, SessionStore } from "./sessionStore"
import { loads, unb64u, type Json } from "./signedobj"

const memory = (): SessionStore & { map: Map<string, SessionRecord> } => {
  const map = new Map<string, SessionRecord>()
  return { map, load: async (a) => map.get(a) ?? null, save: async (a, r) => { map.set(a, r) }, clear: async (a) => { map.delete(a) } }
}

const NOW = 1_800_000_000
const ask = (cls?: "approach" | "effect" | "host"): Ask => ({
  id: "n1:dev:2105", home: "dev", by: "a", need: "Merge #118?", kind: "approval", human: "dion", at: 0, end: "open",
  forMe: true, mayAnswer: true, agentGone: false, threadId: "n1:dev:2105", answers: ["go", "no-go"], cardSha256: "a".repeat(64),
  ...(cls ? { typed: { class: cls, action: cls === "host" ? "install" : cls === "effect" ? "merge" : "", object: "o/r#118",
                       scope: "PR 118", agent: "nats-dion-abc" } } : {}),
} as unknown as Ask)
const signing = (store = memory(), keys = ["K1", "K2"]): Signing =>
  ({ anchor: "dion", rp: "console.example", keys, store, homes: ["ops", "dev"], now: () => NOW })
const envelope = (proof: string) => loads(unb64u(proof)) as { object: string; proofs: Record<string, unknown> }
const object = (proof: string) => loads(unb64u(envelope(proof).object)) as Record<string, Json>

beforeEach(() => { vi.mocked(sign).mockClear() })

describe("RT-6.56 the page signs a classed ask's yes (ADR-022 point 2)", () => {
  it("an ask without a class, an approach ask and a refusal take no proof and no gesture", async () => {
    for (const [a, choice] of [[ask(), "go"], [ask("approach"), "go"], [ask("effect"), "no"], [ask("host"), "no"]] as const) {
      expect(needsProof(a, choice)).toBe(false)
      expect(await proofFor(a, choice, "a".repeat(64), signing())).toBeNull()
    }
    expect(sign).not.toHaveBeenCalled()
  })

  it("an effect yes: one gesture makes the session key's certificate, the next yes in a home it names is a click", async () => {
    const store = memory()
    const first = await proofFor(ask("effect"), "go", "b".repeat(64), signing(store))
    expect(sign).toHaveBeenCalledTimes(1)
    expect(vi.mocked(sign).mock.calls[0]?.[1]).toEqual(["K1", "K2"])   // any listed key certifies
    expect(Object.keys(envelope(first ?? "").proofs).sort()).toEqual(["certificate", "session_signature"])
    expect(object(first ?? "")).toMatchObject({ kind: "signed-approval", ask: "n1:dev:2105", agent: "nats-dion-abc",
      card: "b".repeat(64), class: "effect", action: "merge", object: "o/r#118", scope: "PR 118", answer: "go", signer: "dion",
      key: store.map.get("dion")?.id, iat: NOW, exp: NOW + 600 })
    expect(store.map.get("dion")?.homes).toEqual(["dev", "ops"])
    await proofFor({ ...ask("effect"), home: "ops" } as Ask, "go", "c".repeat(64), signing(store))
    expect(sign).toHaveBeenCalledTimes(1)                               // no second gesture
    await proofFor({ ...ask("effect"), home: "lab" } as Ask, "go", "c".repeat(64), signing(store))
    expect(sign).toHaveBeenCalledTimes(2)                               // a home the certificate does not name
  })

  it("a host yes: the chosen passkey signs this one approval, and names itself as the key", async () => {
    const proof = await proofFor(ask("host"), "go", "d".repeat(64), signing(), "K2")
    expect(vi.mocked(sign).mock.calls[0]?.[1]).toBe("K2")
    expect(Object.keys(envelope(proof ?? "").proofs)).toEqual(["assertion"])
    expect(object(proof ?? "")).toMatchObject({ class: "host", key: "K2", answer: "go" })
  })

  it("no listed passkey: nothing is signed and nothing sent", async () => {
    await expect(proofFor(ask("effect"), "go", "a".repeat(64), signing(memory(), []))).rejects.toThrow(/Your keys/)
    expect(sign).not.toHaveBeenCalled()
  })

  it("a certificate names the ask's home first and at most 16 homes", () => {
    expect(certHomes("b", ["a", "b", "c"])).toEqual(["b", "a", "c"])
    expect(certHomes("x", Array.from({ length: 20 }, (_, i) => `h${i}`))).toHaveLength(16)
  })
})
