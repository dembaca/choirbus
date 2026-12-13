import { describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { envelope, inviteEnvelope, ownerKeyEnvelope, randomCode, spaced } from "./build"
import { deriveCodeKey, loads, parse, unb64u, verifyOwnerKeyMac, type Bytes, type Json } from "./signedobj"

const KEY = { cred: "Y3JlZA", pub: "cHVi", alg: "ES256" as const, label: "laptop" }
const dec = (raw: Bytes) => loads(raw) as { object: string; proofs: Record<string, Json> }

describe("RT-6.52 the page's objects", () => {
  it("a random code is 26 characters of the base32 alphabet and never the same twice", () => {
    const a = randomCode(), b = randomCode()
    expect(a).toMatch(/^[A-Z2-7]{26}$/)
    expect(a).not.toBe(b)
    expect(spaced("ABCDEFGHIJ")).toBe("ABCDE-FGHIJ")
  })

  it("an owner-key envelope holds a checked object, the gesture and a MAC the host's code verifies", async () => {
    const raw = await ownerKeyEnvelope({ anchor: "ann", host: "h1", key: KEY, code: "abcd-efgh-2345-6723",
      rp: "console.example", origin: "https://console.example", now: 1_800_000_000 })
    const env = dec(raw)
    const obj = unb64u(env.object)
    expect(parse(obj)[0]).toBe("owner-key")
    expect(Object.keys(env.proofs).sort()).toEqual(["assertion", "mac"])
    await verifyOwnerKeyMac("ABCDEFGH23456723", obj, unb64u(env.proofs.mac as string))
  })

  it("an invitation's code opens exactly the code key it names, and is in no object", async () => {
    const { raw, code } = await inviteEnvelope({ signer: "ann", signerKey: "Y3JlZA", person: "bob", agents: [],
      homes: ["web"], classes: ["host"], days: 30, now: 1_800_000_000, rp: "console.example" })
    const env = dec(raw)
    const obj = unb64u(env.object)
    const [kind, o] = parse(obj)
    expect(kind).toBe("invitation")
    expect((await deriveCodeKey(code, unb64u(o.salt as string))).pub).toEqual(unb64u(o.code_key as string))
    expect(new TextDecoder().decode(raw)).not.toContain(code)
    expect(Object.keys(env.proofs)).toEqual(["assertion"])
  })

  it("refuses an invitation naming no one's agents or homes, a term over 90 days, and an envelope over 8 KiB", async () => {
    const base = { signer: "ann", signerKey: "Y3JlZA", person: "bob", agents: [], homes: ["web"],
      classes: ["host"], days: 30, now: 1_800_000_000, rp: "c" }
    await expect(inviteEnvelope({ ...base, homes: [] })).rejects.toThrow()
    await expect(inviteEnvelope({ ...base, days: 91 })).rejects.toThrow()
    expect(() => envelope({ a: "x".repeat(9000) }, {})).toThrow()
  })
})
