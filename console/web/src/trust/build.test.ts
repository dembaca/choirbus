import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import * as build from "./build"
import { envelope, firstKeyEnvelope, followEnvelope, keyAddedEnvelope, keyRemovedEnvelope, ownerKeyEnvelope } from "./build"
import { loads, parse, unb64u, verifyOwnerKeyMac, type Bytes, type Json } from "./signedobj"

const KEY = { cred: "Y3JlZA", pub: "cHVi", alg: "ES256" as const, label: "laptop" }
const dec = (raw: Bytes) => loads(raw) as { object: string; proofs: Record<string, Json> }

describe("RT-6.52 the page's objects", () => {
  it("builds objects for the person's own key and their follow record: nothing that invites, accepts, renews or removes another person", () => {
    expect(Object.keys(build).sort()).toEqual(["envelope", "firstKeyEnvelope", "followEnvelope", "keyAddedEnvelope", "keyRemovedEnvelope", "ownerKeyEnvelope", "text"])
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

  it("RT-6.55 a first-key holds the new key's own gesture only, bound to the anchor and the relying party", async () => {
    const env = dec(await firstKeyEnvelope({ anchor: "ann", key: KEY, rp: "console.example", origin: "https://console.example", now: 1_800_000_000 }))
    const o = loads(unb64u(env.object)) as Record<string, Json>
    expect(o.kind).toBe("first-key")
    expect(o).toMatchObject({ anchor: "ann", rp: "console.example", origin: "https://console.example", iat: 1_800_000_000, exp: 1_800_000_600 })
    expect(Object.keys(env.proofs)).toEqual(["new_key_assertion"])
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

  it("RT-6.54 a follow names the home, whose crown and the conditions, signed by the person's key alone", async () => {
    const base = { signer: "ann", signerKey: "b2xk", home: "projekt-x", now: 1_800_000_000, until: 1_800_000_000 + 90 * 86400, rp: "console.example" }
    const env = dec(await followEnvelope({ ...base, persons: ["alice"], anyOwner: false, sandboxed: true, repo: "github.com/acme/*", hosts: ["mac-studio"] }))
    const [kind, obj] = parse(unb64u(env.object))
    expect(kind).toBe("follow")
    expect(obj).toMatchObject({ signer: "ann", signer_key: "b2xk", home: "projekt-x", persons: ["alice"], owner: "named",
      sandboxed: "yes", repo: "github.com/acme/*", hosts: ["mac-studio"], until: base.until, iat: base.now })
    expect(Object.keys(env.proofs)).toEqual(["assertion"])
    // the home's owner, whoever it is: only for sandboxed agents, the record's own rule, before any gesture
    const any = parse(unb64u(dec(await followEnvelope({ ...base, persons: [], anyOwner: true, sandboxed: true, repo: "", hosts: [] })).object))[1]
    expect(any).toMatchObject({ owner: "any", persons: [], sandboxed: "yes" })
    await expect(followEnvelope({ ...base, persons: [], anyOwner: true, sandboxed: false, repo: "", hosts: [] })).rejects.toThrow()
    await expect(followEnvelope({ ...base, until: base.now + 91 * 86400, persons: ["alice"], anyOwner: false, sandboxed: true, repo: "", hosts: [] })).rejects.toThrow()
    // one that names nobody ends the follow
    const end = parse(unb64u(dec(await followEnvelope({ ...base, persons: [], anyOwner: false, sandboxed: false, repo: "", hosts: [] })).object))[1]
    expect(end).toMatchObject({ owner: "named", persons: [] })
  })
})
