// A software authenticator for the tests (#1117, ADR-022 point 3): `navigator.credentials` as a browser's
// passkey answers it, with P-256 keys made by WebCrypto, so the page's own `createKey` and `sign` run
// unchanged without a real authenticator. Used by tests only; nothing in the app imports it.
import { b64u, type Bytes } from "./signedobj"

const sha256 = async (data: Bytes): Promise<Bytes> => new Uint8Array(await crypto.subtle.digest("SHA-256", data))

/** WebCrypto signs ECDSA as r‖s; a passkey's signature is the ASN.1 DER of the two integers. */
export function derOfP1363(raw: Bytes): Bytes {
  const half = raw.length / 2
  const int = (part: Bytes): Bytes => {
    let i = 0
    while (i < part.length - 1 && part[i] === 0) i++
    const body = part.slice(i)
    return body[0] >= 0x80 ? Uint8Array.of(0x02, body.length + 1, 0, ...body) : Uint8Array.of(0x02, body.length, ...body)
  }
  const r = int(raw.slice(0, half))
  const s = int(raw.slice(half))
  return Uint8Array.of(0x30, r.length + s.length, ...r, ...s)
}

export type SoftPasskey = {
  /** `navigator.credentials` to stub in. */
  credentials: { create(o: CredentialCreationOptions): Promise<unknown>; get(o: CredentialRequestOptions): Promise<unknown> }
  /** The credential ids made so far, in order. */
  made: string[]
}

/** The authenticator for a page at `origin` (its relying party id is the one the page asks for). A gesture
 * has presence and user verification (flags 0x05), as the login service requires. */
export function softPasskey(origin: string): SoftPasskey {
  const keys = new Map<string, CryptoKeyPair>()
  const made: string[] = []
  return {
    made,
    credentials: {
      async create(o) {
        const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"])
        const rawId = crypto.getRandomValues(new Uint8Array(16))
        const id = b64u(rawId)
        keys.set(id, pair)
        made.push(id)
        void o
        const spki = await crypto.subtle.exportKey("spki", pair.publicKey)
        return {
          rawId: rawId.buffer,
          response: {
            getPublicKey: () => spki,
            getPublicKeyAlgorithm: () => -7,
          },
        }
      },
      async get(o) {
        const pk = o.publicKey
        if (pk === undefined) throw new Error("a public key request is needed")
        const held = (pk.allowCredentials ?? []).map((c) => b64u(new Uint8Array(c.id as ArrayBuffer))).find((id) => keys.has(id))
        const pair = held === undefined ? undefined : keys.get(held)
        if (pair === undefined) throw new Error("no credential of this authenticator is allowed")
        const challenge = new Uint8Array(pk.challenge as ArrayBuffer)
        const rpHash = await sha256(new TextEncoder().encode(pk.rpId ?? ""))
        const authenticatorData = Uint8Array.of(...rpHash, 0x05, 0, 0, 0, 1)
        const clientDataJSON = new TextEncoder().encode(JSON.stringify(
          { type: "webauthn.get", challenge: b64u(challenge), origin, crossOrigin: false }))
        const signed = Uint8Array.of(...authenticatorData, ...(await sha256(clientDataJSON)))
        const sig = new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, pair.privateKey, signed))
        return {
          response: {
            authenticatorData: authenticatorData.buffer, clientDataJSON: clientDataJSON.buffer,
            signature: derOfP1363(sig).buffer,
          },
        }
      },
    },
  }
}
