import { describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import * as build from "./build"
import { sign } from "./passkey"
import { chatApprovalsEnvelope, envelope, firstKeyEnvelope, followEnvelope, keyAddedEnvelope } from "./build"
import { loads, parse, unb64u, type Bytes, type Json } from "./signedobj"

const KEY = { cred: "Y3JlZA", pub: "cHVi", alg: "ES256" as const, label: "laptop" }
const dec = (raw: Bytes) => loads(raw) as { object: string; proofs: Record<string, Json> }

describe("RT-6.52 the page's objects", () => {
  it("builds the key list's objects, the follow, the chat-approvals and the foreign-requests record: no owner-key and no key-removed for a host's carrier (ADR-038), nothing for another person", () => {
    expect(Object.keys(build).sort()).toEqual(["chatApprovalsEnvelope", "envelope", "firstKeyEnvelope", "followEnvelope", "foreignRequestsEnvelope", "keyAddedEnvelope", "mandateEnvelope", "patternEnvelope", "signedAgain", "text"].sort())
    expect(() => envelope({ a: "x".repeat(9000) }, {})).toThrow()
  })

  it("RT-6.55 a first-key holds the new key's own gesture only, bound to the anchor and the relying party", async () => {
    const env = dec(await firstKeyEnvelope({ anchor: "ann", key: KEY, rp: "console.example", origin: "https://console.example", now: 1_800_000_000 }))
    const o = loads(unb64u(env.object)) as Record<string, Json>
    expect(o.kind).toBe("first-key")
    expect(o).toMatchObject({ anchor: "ann", rp: "console.example", origin: "https://console.example", iat: 1_800_000_000, exp: 1_800_000_600 })
    expect(Object.keys(env.proofs)).toEqual(["new_key_assertion"])
  })

  it("a key-added carries the listed key's gesture and the new key's, over the same bytes", async () => {
    const added = dec(await keyAddedEnvelope({ signer: "ann", signerKey: "b2xk", key: KEY, now: 1_800_000_000, rp: "console.example" }))
    const [kind, o] = parse(unb64u(added.object))
    expect(kind).toBe("key-added")
    expect(o.signer_key).toBe("b2xk")
    expect((o.key as { cred: string }).cred).toBe(KEY.cred)
    expect(Object.keys(added.proofs).sort()).toEqual(["assertion", "new_key_assertion"])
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

  it("RT-6.52 a chat-approvals holds the default and each home's level, signed by the person's key alone", async () => {
    const base = { signer: "ann", signerKey: "b2xk", now: 1_800_000_000, until: 1_800_000_000 + 30 * 86400, rp: "console.example" }
    const homes = [{ home: "projekt-x", level: "none" }, { home: "projekt-y", level: "host" }]
    const env = dec(await chatApprovalsEnvelope({ ...base, default: "most", homes }))
    const [kind, obj] = parse(unb64u(env.object))
    expect(kind).toBe("chat-approvals")
    expect(obj).toMatchObject({ signer: "ann", signer_key: "b2xk", default: "most", homes, iat: base.now, until: base.until })
    expect(Object.keys(env.proofs)).toEqual(["assertion"])
    // the record's own rules hold before any gesture
    vi.mocked(sign).mockClear()
    await expect(chatApprovalsEnvelope({ ...base, default: "most", homes: [homes[0], { home: "projekt-x", level: "all" }] })).rejects.toThrow("a home twice")
    await expect(chatApprovalsEnvelope({ ...base, default: "all", homes: [], until: base.now + 91 * 86400 })).rejects.toThrow("term")
    expect(sign).not.toHaveBeenCalled()
  })
})
