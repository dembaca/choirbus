// The owner's fixed pin line (RT-6.55 step 8, ADR-024's amendment of 2026-12-15): what the page
// "Your signing keys" shows for a person who wants the server side to have no say. `cbpin1-` and the
// base64url of the canonical bytes of {"v":1,"anchor","rp_id","origin","keys":[{"alg","pk"}]},
// each key in its shortest form (ES256: the 33-byte compressed point, EdDSA: 32 bytes, RS256: the
// modulus, exponent 65537 only). The host reads it from CB_OWNER_PIN (`ownerpin.py`); the line
// names no credential id, and the host counts only the keys the key list record lists as well.
import type { KeysView } from "../api/types"
import { b64u, canonical, unb64u, type Bytes } from "./signedobj"

export const PIN_PREFIX = "cbpin1-"

// the fixed DER heads of a P-256 and an Ed25519 SPKI: the key follows them
const P256_HEAD = unb64u("MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE")
const ED25519_HEAD = unb64u("MCowBQYDK2VwAyEA")

const startsWith = (data: Bytes, head: Bytes): boolean => data.length > head.length && head.every((b, i) => data[i] === b)

/** ES256: the 33-byte compressed point of the P-256 SPKI. */
function compressedP256(spki: Bytes): Bytes | null {
  if (spki.length !== P256_HEAD.length + 64 || !startsWith(spki, P256_HEAD)) return null
  const x = spki.slice(P256_HEAD.length, P256_HEAD.length + 32)
  const y = spki[spki.length - 1] ?? 0
  return new Uint8Array([(y & 1) === 1 ? 3 : 2, ...x])
}

/** EdDSA: the 32 key bytes after the Ed25519 SPKI head. */
function rawEd25519(spki: Bytes): Bytes | null {
  return spki.length === ED25519_HEAD.length + 32 && startsWith(spki, ED25519_HEAD) ? spki.slice(ED25519_HEAD.length) : null
}

/** RS256: the modulus, for exponent 65537 only. */
async function rsaModulus(spki: Bytes): Promise<Bytes | null> {
  try {
    const key = await crypto.subtle.importKey("spki", spki, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, true, ["verify"])
    const jwk = await crypto.subtle.exportKey("jwk", key)
    return jwk.e === "AQAB" && jwk.n ? unb64u(jwk.n) : null
  } catch { return null }
}

/** A key's pin form from its SPKI, or null for one that has none (an RS256 exponent not 65537). */
export async function shortest(alg: string, spki: Bytes): Promise<Bytes | null> {
  if (alg === "ES256") return compressedP256(spki)
  if (alg === "EdDSA") return rawEd25519(spki)
  return alg === "RS256" ? await rsaModulus(spki) : null
}

/** The pin line of a person's key list, or null when it lists no key or a key has no pin form. */
export async function pinLine(anchor: string, view: Pick<KeysView, "rp_id" | "origin" | "keys">): Promise<string | null> {
  if (!anchor || !view.rp_id || !view.origin || view.keys.length === 0) return null
  const keys = []
  for (const k of view.keys) {
    const pk = await shortest(k.alg, unb64u(k.public_key))
    if (pk === null) return null
    keys.push({ alg: k.alg, pk: b64u(pk) })
  }
  return PIN_PREFIX + b64u(canonical({ v: 1, anchor, rp_id: view.rp_id, origin: view.origin, keys }))
}
