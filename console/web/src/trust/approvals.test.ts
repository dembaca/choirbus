import { describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import {
  approvalObject, certificateEnvelope, effectApprovalEnvelope, hostApprovalEnvelope, makeSessionKey, sessionKeyId,
  type ApprovalIn,
} from "./approvals"
import { loads, unb64u, type Bytes, type Json } from "./signedobj"

const ASK: ApprovalIn = {
  ask: "n1:home:77", agent: "nats-ann-abc", card: "a".repeat(64), class: "effect", action: "run", object: "make test", scope: "repo",
  answer: "yes", anchor: "ann", key: "KEY", now: 1_800_000_000,
}
const dec = (raw: Bytes) => loads(raw) as { object: string; proofs: Record<string, string> }
const obj = (raw: Bytes) => loads(unb64u(dec(raw).object)) as Record<string, Json>

describe("RT-6.11 the console's signed approvals (ADR-022)", () => {
  it("the object holds exactly the fields of point 3 and lives ten minutes", () => {
    const o = approvalObject(ASK)
    expect(Object.keys(o).sort()).toEqual(["action", "agent", "answer", "ask", "card", "class", "exp", "iat", "key", "kind", "nonce", "object", "scope", "signer", "v"])
    expect(o).toMatchObject({ kind: "signed-approval", v: 1, exp: ASK.now + 600, signer: "ann" })
    expect(unb64u(String(o.nonce))).toHaveLength(16)
    expect(() => approvalObject({ ...ASK, class: "approach" })).toThrow()
  })

  it("a certificate names the session key, class effect only and its homes, for at most 8 hours, and the passkey signs it", async () => {
    const { spki } = await makeSessionKey()
    const env = dec(await certificateEnvelope({ anchor: "ann", signerCred: "KEY", spki, homes: ["b", "a"], rp: "console.example", now: 1_800_000_000 }))
    const cert = loads(unb64u(env.object)) as Record<string, Json>
    expect(cert).toMatchObject({ kind: "session-key", signer: "ann", classes: ["effect"], homes: ["a", "b"], iat: 1_800_000_000, exp: 1_800_000_000 + 8 * 3600 })
    expect(Object.keys(env.proofs)).toEqual(["assertion"])
    await expect(certificateEnvelope({ anchor: "ann", signerCred: "KEY", spki, homes: [], rp: "x", now: 1 })).rejects.toThrow()
    await expect(certificateEnvelope({ anchor: "ann", signerCred: "KEY", spki, homes: Array.from({ length: 17 }, (_, i) => `h${i}`), rp: "x", now: 1 })).rejects.toThrow()
  })

  it("an effect approval carries the session key's signature over its bytes, which verifies, and the certificate", async () => {
    const { pair, spki } = await makeSessionKey()
    const cert = await certificateEnvelope({ anchor: "ann", signerCred: "KEY", spki, homes: ["home"], rp: "console.example", now: ASK.now })
    const id = await sessionKeyId(spki)
    const env = dec(await effectApprovalEnvelope({ ...ASK, key: id }, pair.privateKey, cert))
    expect(Object.keys(env.proofs).sort()).toEqual(["certificate", "session_signature"])
    expect(obj(await effectApprovalEnvelope({ ...ASK, key: id }, pair.privateKey, cert)).key).toBe(id)
    const bytes = unb64u(env.object)
    expect(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pair.publicKey, unb64u(env.proofs.session_signature ?? ""), bytes)).toBe(true)
    expect(unb64u(env.proofs.certificate ?? "")).toEqual(cert)
    // the private half cannot be exported
    await expect(crypto.subtle.exportKey("pkcs8", pair.privateKey)).rejects.toThrow()
    await expect(effectApprovalEnvelope({ ...ASK, class: "host" }, pair.privateKey, cert)).rejects.toThrow()
  })

  it("a host approval holds the passkey's assertion alone", async () => {
    const env = dec(await hostApprovalEnvelope({ ...ASK, class: "host", action: "trust", rp: "console.example" }))
    expect(Object.keys(env.proofs)).toEqual(["assertion"])
    await expect(hostApprovalEnvelope({ ...ASK, rp: "console.example" })).rejects.toThrow()
  })
})
