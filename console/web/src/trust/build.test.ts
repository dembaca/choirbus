import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { acceptEnvelope, describeInvitation, envelope, inviteEnvelope, keyAddedEnvelope, keyRemovedEnvelope, ownerKeyEnvelope, randomCode, removalEnvelope, renewalEnvelope, spaced, text, withdrawalEnvelope } from "./build"
import { deriveCodeKey, digest, loads, parse, unb64u, verifyEd25519, verifyOwnerKeyMac, type Bytes, type Json } from "./signedobj"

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

  const NOW = 1_800_000_000
  const kindOf = (raw: Bytes) => parse(unb64u(dec(raw).object))

  it("a renewal, a removal and a withdrawal are checked objects with the one gesture", async () => {
    const who = { signer: "ann", signerKey: "Y3JlZA", now: NOW, rp: "console.example" }
    const [k1, renewal] = kindOf(await renewalEnvelope({ ...who, persons: ["bob"], days: 30 }))
    expect(k1).toBe("renewal"); expect(renewal.until).toBe(NOW + 30 * 86400)
    const [k2, removal] = kindOf(await removalEnvelope({ ...who, person: "bob", target: "" }))
    expect(k2).toBe("removal"); expect(removal.target).toBe("")
    expect(kindOf(await withdrawalEnvelope(who))[0]).toBe("withdrawal")
    expect(() => renewalEnvelope({ ...who, persons: ["bob"], days: 91 })).toThrow()
  })

  it("an acceptance names the invitation's digest and carries a code signature the host verifies", async () => {
    const made = await inviteEnvelope({ signer: "ann", signerKey: "Y3JlZA", person: "bob", agents: [], homes: ["web"],
      classes: ["host"], days: 30, now: NOW, rp: "console.example" })
    const invitation = text(made.raw)
    const key = { cred: "Ym9i", pub: "cHVi", alg: "ES256" as const, label: "phone" }
    const got = await acceptEnvelope({ invitation, code: spaced(made.code).toLowerCase(), person: "bob", key, now: NOW + 60, rp: "console.example" })
    const env = dec(got)
    const raw = unb64u(env.object)
    const [kind, acc] = parse(raw)
    expect(kind).toBe("acceptance")
    expect(acc.invitation).toBe(await digest(unb64u(dec(made.raw).object)))
    expect(acc.exp).toBe(NOW + 7 * 86400)
    const inv = parse(unb64u(dec(made.raw).object))[1]
    await verifyEd25519(unb64u(inv.code_key as string), raw, unb64u(env.proofs.code_sig as string))
    expect(Object.keys(env.proofs).sort()).toEqual(["assertion", "code_sig"])
  })

  it("a key-added carries the pinned key's gesture and the new key's, over the same bytes; a key-removed one gesture", async () => {
    const added = dec(await keyAddedEnvelope({ signer: "ann", signerKey: "b2xk", key: KEY, now: 1_800_000_000, rp: "console.example" }))
    const [kind, o] = parse(unb64u(added.object))
    expect(kind).toBe("key-added")
    expect(o.signer_key).toBe("b2xk")
    expect((o.key as { cred: string }).cred).toBe(KEY.cred)
    expect(Object.keys(added.proofs).sort()).toEqual(["assertion", "new_key_assertion"])
    const removed = dec(await keyRemovedEnvelope({ signer: "ann", signerKey: "b2xk", target: KEY.cred, now: 1_800_000_000, rp: "console.example" }))
    expect(parse(unb64u(removed.object))[0]).toBe("key-removed")
    expect(Object.keys(removed.proofs)).toEqual(["assertion"])
  })

  it("a key-removed has the shape of the committed fixture the host's tests read (RT-6.52 step 10c)", async () => {
    const made = dec(await keyRemovedEnvelope({ signer: "ann", signerKey: "cGhvbmU", target: "bGFwdG9w", now: 1_800_000_000, rp: "console.example" }))
    const file = dec(new TextEncoder().encode(readFileSync(fileURLToPath(new URL("../../../../mcp/tests/testdata/console_key_removed.json", import.meta.url)), "utf8")))
    const [kind, o] = parse(unb64u(made.object))
    const [fileKind, f] = parse(unb64u(file.object))
    expect([fileKind, Object.keys(f).sort()]).toEqual([kind, Object.keys(o).sort()])
    expect({ ...f, nonce: "" }).toEqual({ ...o, nonce: "" })
    expect(Object.keys(file.proofs)).toEqual(Object.keys(made.proofs))
  })

  it("refuses an acceptance with a wrong code, for another person, or after the invitation ran out", async () => {
    const made = await inviteEnvelope({ signer: "ann", signerKey: "Y3JlZA", person: "bob", agents: [], homes: ["web"],
      classes: ["host"], days: 30, now: NOW, rp: "c" })
    const base = { invitation: text(made.raw), code: made.code, person: "bob",
      key: { cred: "Ym9i", pub: "cHVi", alg: "ES256" as const, label: "p" }, now: NOW + 60, rp: "c" }
    await expect(acceptEnvelope({ ...base, code: randomCode() })).rejects.toThrow(/code/)
    await expect(acceptEnvelope({ ...base, person: "eve" })).rejects.toThrow(/another person/)
    await expect(acceptEnvelope({ ...base, now: NOW + 8 * 86400 })).rejects.toThrow(/not live/)
    await expect(acceptEnvelope({ ...base, invitation: "{}" })).rejects.toThrow()
  })

  it("describes an invitation from its own bytes before any gesture, and refuses what is none", async () => {
    const made = await inviteEnvelope({ signer: "ann", signerKey: "Y3JlZA", person: "bob", agents: [], homes: ["web"],
      classes: ["host"], days: 30, now: NOW, rp: "c" })
    expect(describeInvitation(text(made.raw))).toMatchObject({ signer: "ann", person: "bob", homes: ["web"], classes: ["host"], exp: NOW + 7 * 86400 })
    expect(() => describeInvitation("{}")).toThrow()
  })
})
