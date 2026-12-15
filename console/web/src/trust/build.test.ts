import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import * as build from "./build"
import { envelope, keyAddedEnvelope, keyRemovedEnvelope, ownerKeyEnvelope } from "./build"
import { loads, parse, unb64u, verifyOwnerKeyMac, type Bytes, type Json } from "./signedobj"

const KEY = { cred: "Y3JlZA", pub: "cHVi", alg: "ES256" as const, label: "laptop" }
const dec = (raw: Bytes) => loads(raw) as { object: string; proofs: Record<string, Json> }

describe("RT-6.52 the page's objects", () => {
  it("builds objects for the person's own key only: nothing that invites, accepts, renews or removes another person", () => {
    expect(Object.keys(build).sort()).toEqual(["envelope", "keyAddedEnvelope", "keyRemovedEnvelope", "ownerKeyEnvelope", "text"])
    expect(() => envelope({ a: "x".repeat(9000) }, {})).toThrow()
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
})
