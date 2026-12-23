import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it, vi } from "vitest"

vi.mock("./passkey", () => ({
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import {
  approvalObject, certificateEnvelope, effectApprovalEnvelope, hostApprovalEnvelope, makeSessionKey, sessionKeyId,
  type ApprovalIn,
} from "./approvals"
import { canonical, fromHex, loads, SignedObjectError, unb64u, verifyAssertion, type Bytes, type Json } from "./signedobj"
import { promptDigest, splitPrompt, verdictObject } from "./verdict"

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

// The shared vectors (tests/vectors/signed-approval.json, `approvals`; mcp/tests/test_approval_vectors.py
// judges each with the host's approvals.verify): the page's objects are the same bytes.
type VectorCase = { why: string; rule: string; envelope: string
  facts: { id: string; agent: string; home: string; card: string; cls: "effect" | "host"; action: string; object: string; scope: string } }
type DigestCase = { why: string; rule: string; salt: string; data: string; call_size: number; digest?: string }
type Verdicts = { pins: { anchor: string; rp_id: string; origin: string; keys: { cred: string; pub: string; alg: string }[] }
  prompt: { home: string; agent: string; request: string; tool: string; salt: string; data: string; call_size: number; digest: string }
  cases: { why: string; rule: string; envelope: string }[] }
const VECTORS = JSON.parse(readFileSync(fileURLToPath(new URL("../../../../tests/vectors/signed-approval.json", import.meta.url)), "utf8")) as {
  approvals: { pins: { anchor: string; rp_id: string }; cases: VectorCase[] }; prompt_digests: { cases: DigestCase[] }; verdicts: Verdicts }
const PART = VECTORS.approvals

describe("RT-6.56 the page's signed approvals are the bytes the host checks (shared vectors)", () => {
  const passing = PART.cases.filter((c) => c.rule === "ok")

  it.each(passing.map((c) => [c.why, c] as const))("%s: the page builds the same object", (_why, c) => {
    const stored = obj(unb64u(c.envelope))
    const built = approvalObject({ ask: c.facts.id, agent: c.facts.agent, card: c.facts.card, class: c.facts.cls,
      action: c.facts.action, object: c.facts.object, scope: c.facts.scope, answer: "go", anchor: PART.pins.anchor,
      key: String(stored.key), now: Number(stored.iat) })
    expect(canonical({ ...built, nonce: stored.nonce ?? "" })).toEqual(unb64u(dec(unb64u(c.envelope)).object))
  })

  it("an effect vector's session signature verifies in the browser's WebCrypto, over the certificate's key", async () => {
    const c = passing.find((x) => x.facts.cls === "effect")
    const env = dec(unb64u(c?.envelope ?? ""))
    const cert = obj(unb64u(env.proofs.certificate ?? ""))
    const pub = await crypto.subtle.importKey("spki", unb64u(cert.pub), { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"])
    expect(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pub, unb64u(env.proofs.session_signature ?? ""),
      unb64u(env.object))).toBe(true)
    expect(await sessionKeyId(unb64u(cert.pub))).toBe(obj(unb64u(c?.envelope ?? "")).key)
    // the page's certificate has the stored one's shape: the same keys, class effect only
    const { spki } = await makeSessionKey()
    const mine = obj(await certificateEnvelope({ anchor: PART.pins.anchor, signerCred: ["K"], spki, homes: ["projekt-x"],
      rp: PART.pins.rp_id, now: Number(cert.iat) }))
    expect(Object.keys(mine).sort()).toEqual(Object.keys(cert).sort())
    expect({ ...mine, pub: "", nonce: "" }).toEqual({ ...cert, pub: "", nonce: "" })
  })
})

describe("ADR-022, amendment of 2026-12-23: a permission prompt's digest and the signed verdict (shared vectors)", () => {
  const ruleOf = async (run: () => Promise<unknown>): Promise<string> => {
    try {
      await run()
    } catch (e) {
      if (e instanceof SignedObjectError) return e.rule
      throw e
    }
    return "ok"
  }

  it.each(VECTORS.prompt_digests.cases.map((c) => [c.why, c] as const))("%s", async (_why, c) => {
    let got: string | undefined
    const rule = await ruleOf(async () => {
      const [call, description] = splitPrompt(unb64u(c.data), c.call_size)
      got = await promptDigest(unb64u(c.salt), call, description)
    })
    expect([rule, got]).toEqual([c.rule, c.digest])
  })

  it("no digest over 4096 bytes, nor for a text with an unpaired surrogate, nor for a border that is no whole number", async () => {
    const salt = fromHex("00".repeat(16))
    const half = "\u00e9".repeat(1024)
    expect(await ruleOf(() => promptDigest(salt, half, half))).toBe("ok")
    expect(await ruleOf(() => promptDigest(salt, half, `${half}x`))).toBe("size")
    expect(await ruleOf(() => promptDigest(salt, "ls \ud800", ""))).toBe("encoding")
    expect(await ruleOf(() => promptDigest(salt, "", "\udc00x"))).toBe("encoding")
    for (const size of [0.5, NaN, -1, 3]) expect(await ruleOf(async () => splitPrompt(unb64u("YWI"), size)), String(size)).toBe("call-size")
  })

  it("the page builds the verdict the host takes, byte for byte, and the passkey signed those bytes", async () => {
    const { pins, prompt, cases } = VECTORS.verdicts
    const good = cases.filter((c) => c.rule === "ok")
    expect(good).toHaveLength(1)
    const env = loads(unb64u(good[0].envelope)) as { object: string; proofs: { assertion: Record<string, string> } }
    const raw = unb64u(env.object)
    const stored = loads(raw) as Record<string, Json>
    const [call, description] = splitPrompt(unb64u(prompt.data), prompt.call_size)
    const built = await verdictObject({ home: prompt.home, agent: prompt.agent, request: prompt.request, tool: prompt.tool,
      salt: unb64u(prompt.salt), call, description, anchor: pins.anchor, key: String(stored.key), now: Number(stored.iat) })
    expect(built.digest).toBe(prompt.digest)
    expect(unb64u(built.nonce)).toHaveLength(16)
    expect(canonical({ ...built, nonce: stored.nonce ?? "" })).toEqual(raw)
    const key = pins.keys.find((k) => k.cred === built.key)
    const a = env.proofs.assertion
    await verifyAssertion({ public: unb64u(key?.pub), alg: key?.alg ?? "", authenticatorData: unb64u(a.authenticator_data),
      clientDataJSON: unb64u(a.client_data_json), signature: unb64u(a.signature), challengeBytes: raw, rpId: pins.rp_id, origin: pins.origin })
  })
})
