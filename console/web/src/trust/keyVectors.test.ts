import { readFileSync, writeFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { firstKeyEnvelope, keyAddedEnvelope, text } from "./build"
import { createKey } from "./passkey"
import { softPasskey } from "./softPasskey"
import { canonical, loads, unb64u, b64u, type Bytes, type Json } from "./signedobj"

// The shared vector of the keys the page makes (#1117, ADR-022 point 3, RT-6.55 steps 4 and 5): a `first-key`
// and a `key-added` made by the page's own code with a software authenticator, stored once in
// tests/vectors/signed-approval.json (`keys`); the login service's Go (services/auth/internal/passkeys)
// takes them in. Signatures are random, so they are stored, not rebuilt: CB_WRITE_KEY_VECTORS=1 makes them
// again (the Go test pins them by their own fixed clock).
const FILE = fileURLToPath(new URL("../../../../tests/vectors/signed-approval.json", import.meta.url))
const RP = "console.example.org"
const ORIGIN = "https://console.example.org"
const ANCHOR = "ann.k"
const NOW = 1_800_000_000

type Part = { rp_id: string; origin: string; anchor: string; now: number; first_key: string; key_added: string }
const read = (): Record<string, Json> => JSON.parse(readFileSync(FILE, "utf8")) as Record<string, Json>
const stored = (): Part => read().keys as unknown as Part
const dec = (raw: Bytes) => loads(raw) as { object: string; proofs: Record<string, Record<string, string>> }
const objectOf = (raw: Bytes) => loads(unb64u(dec(raw).object)) as Record<string, Json>

async function make(): Promise<{ first: Bytes; added: Bytes; firstKey: Awaited<ReturnType<typeof createKey>> }> {
  const soft = softPasskey(ORIGIN)
  vi.stubGlobal("navigator", { credentials: soft.credentials })
  vi.stubGlobal("PublicKeyCredential", class {})
  const firstKey = await createKey(RP, "ann", "laptop")
  const second = await createKey(RP, "ann", "phone")
  const first = await firstKeyEnvelope({ anchor: ANCHOR, key: firstKey, rp: RP, origin: ORIGIN, now: NOW })
  const added = await keyAddedEnvelope({ signer: ANCHOR, signerKey: firstKey.cred, key: second, now: NOW, rp: RP })
  return { first, added, firstKey }
}

async function verifies(env: Bytes, proof: string, pub: string): Promise<boolean> {
  const e = dec(env)
  const a = e.proofs[proof]
  const key = await crypto.subtle.importKey("spki", unb64u(pub), { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"])
  const cd = new Uint8Array(await crypto.subtle.digest("SHA-256", unb64u(a.client_data_json)))
  const signed = Uint8Array.of(...unb64u(a.authenticator_data), ...cd)
  // the passkey's signature is DER; WebCrypto takes r‖s
  const der = unb64u(a.signature)
  const part = (at: number): [Bytes, number] => {
    const len = der[at + 1]
    const body = der.slice(at + 2, at + 2 + len)
    const trimmed = body[0] === 0 ? body.slice(1) : body
    return [Uint8Array.of(...new Uint8Array(32 - trimmed.length), ...trimmed), at + 2 + len]
  }
  const [r, next] = part(2)
  const [s] = part(next)
  const challenge = JSON.parse(text(unb64u(a.client_data_json))) as { challenge: string }
  expect(challenge.challenge).toBe(b64u(new Uint8Array(await crypto.subtle.digest("SHA-256", unb64u(e.object)))))
  return crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, Uint8Array.of(...r, ...s), signed)
}

describe("RT-6.55 the keys the page makes, with a software authenticator (shared vector, #1117)", () => {
  beforeEach(() => vi.unstubAllGlobals())

  it.runIf(process.env.CB_WRITE_KEY_VECTORS === "1")("writes the vector", async () => {
    const { first, added } = await make()
    writeFileSync(FILE, JSON.stringify({ ...read(), keys: {
      about: "A first-key and a key-added made by the console's own code (build.ts) with a software authenticator "
        + "(src/trust/softPasskey.ts); checked by the login service's Go (services/auth/internal/passkeys) at `now`. "
        + "Generated once; the signatures are stored, not recomputed (CB_WRITE_KEY_VECTORS=1 in console/web, keyVectors.test.ts).",
      rp_id: RP, origin: ORIGIN, anchor: ANCHOR, now: NOW, first_key: b64u(first), key_added: b64u(added),
    } }, null, 1) + "\n")
  })

  it("the stored first-key and key-added carry the page's shape and verify in WebCrypto", async () => {
    const p = stored()
    const first = unb64u(p.first_key)
    const added = unb64u(p.key_added)
    const f = objectOf(first)
    const a = objectOf(added)
    expect(Object.keys(f).sort()).toEqual(["anchor", "exp", "iat", "key", "kind", "nonce", "origin", "rp", "v"])
    expect(f.kind).toBe("first-key")
    expect(a.kind).toBe("key-added")
    expect(Object.keys(dec(first).proofs)).toEqual(["new_key_assertion"])
    expect(Object.keys(dec(added).proofs).sort()).toEqual(["assertion", "new_key_assertion"])
    const key = f.key as { cred: string; pub: string }
    expect(await verifies(first, "new_key_assertion", key.pub)).toBe(true)
    expect(a.signer_key).toBe(key.cred)
    expect(await verifies(added, "assertion", key.pub)).toBe(true)
    expect(await verifies(added, "new_key_assertion", (a.key as { pub: string }).pub)).toBe(true)
  })

  it("a fresh one made now has the stored ones' shape and canonical bytes", async () => {
    const mine = await make()
    const p = stored()
    for (const [fresh, old] of [[mine.first, unb64u(p.first_key)], [mine.added, unb64u(p.key_added)]] as const) {
      const f = objectOf(fresh)
      const o = objectOf(old)
      expect(Object.keys(f).sort()).toEqual(Object.keys(o).sort())
      expect(f.kind).toBe(o.kind)
      expect({ ...f, key: "", nonce: "", signer_key: "" }).toEqual({ ...o, key: "", nonce: "", signer_key: "" })
      expect(unb64u(dec(fresh).object)).toEqual(canonical(f))
    }
    expect(await verifies(mine.first, "new_key_assertion", mine.firstKey.pub)).toBe(true)
  })
})
