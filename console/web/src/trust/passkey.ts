// The browser's passkey, as ADR-024 needs it (RT-6.52): one to make (the owner's key, pinned at
// a host with the owner-key object) and one to sign (an assertion over an object's canonical
// bytes, whose challenge is their SHA-256: what `verifyAssertion` checks). The page reads
// nothing of the assertion; the host judges it.
import { ALGS, b64u, unb64u, type Alg, type Bytes } from "./signedobj"

/** COSE algorithm numbers of the three the host takes (ADR-022 point 5). */
const COSE: Record<number, Alg> = { [-7]: "ES256", [-8]: "EdDSA", [-257]: "RS256" }

/** A key as a pin holds it (ADR-024 point 1): credential id, SPKI, algorithm, label. */
export type PinKey = { cred: string; pub: string; alg: Alg; label: string }

/** What the host reads of one gesture (RT-6.52 step 10, the `assertion` proof). */
export type AssertionProof = { authenticator_data: string; client_data_json: string; signature: string }

export class PasskeyError extends Error {
  constructor(readonly rule: string, text: string) {
    super(text)
    this.name = "PasskeyError"
  }
}

const sha256 = async (data: Bytes): Promise<Bytes> =>
  new Uint8Array(await crypto.subtle.digest("SHA-256", data))

const supported = (): CredentialsContainer => {
  if (typeof navigator === "undefined" || navigator.credentials === undefined || typeof PublicKeyCredential === "undefined") {
    throw new PasskeyError("unsupported", "this browser has no passkeys")
  }
  return navigator.credentials
}

/** Makes a passkey for `rpId` that holds the person (user verification required) and returns
 * it as a pin's key. `label` names the device for the owner at the host. */
export async function createKey(rpId: string, user: string, label: string): Promise<PinKey> {
  const cred = await supported().create({ publicKey: {
    rp: { id: rpId, name: "Choirbus" },
    user: { id: crypto.getRandomValues(new Uint8Array(16)), name: user, displayName: user },
    challenge: crypto.getRandomValues(new Uint8Array(32)),
    pubKeyCredParams: [{ type: "public-key", alg: -7 }, { type: "public-key", alg: -8 }, { type: "public-key", alg: -257 }],
    authenticatorSelection: { userVerification: "required", residentKey: "preferred" },
    attestation: "none",
  } }) as PublicKeyCredential | null
  if (cred === null) throw new PasskeyError("cancelled", "no passkey was made")
  const response = cred.response as AuthenticatorAttestationResponse
  const spki = response.getPublicKey()
  const alg = COSE[response.getPublicKeyAlgorithm()]
  if (spki === null || alg === undefined || !ALGS.includes(alg)) {
    throw new PasskeyError("algorithm", "the passkey's algorithm is not one a host takes")
  }
  return { cred: b64u(new Uint8Array(cred.rawId)), pub: b64u(new Uint8Array(spki)), alg, label }
}

/** One gesture of the passkey `cred` over `raw` (an object's canonical bytes): the challenge
 * is SHA-256 of them, so the host can tell that no other wording was signed. Several
 * credential ids let the browser take whichever of them it holds (a session key's
 * certificate names no key id; the host tries the person's keys). */
export async function sign(rpId: string, cred: string | readonly string[], raw: Bytes): Promise<AssertionProof> {
  const ids = typeof cred === "string" ? [cred] : cred
  const got = await supported().get({ publicKey: {
    rpId, challenge: await sha256(raw), userVerification: "required", timeout: 120_000,
    allowCredentials: ids.map((id) => ({ type: "public-key" as const, id: unb64u(id) })),
  } }) as PublicKeyCredential | null
  if (got === null) throw new PasskeyError("cancelled", "no gesture was made")
  const r = got.response as AuthenticatorAssertionResponse
  return {
    authenticator_data: b64u(new Uint8Array(r.authenticatorData)),
    client_data_json: b64u(new Uint8Array(r.clientDataJSON)),
    signature: b64u(new Uint8Array(r.signature)),
  }
}
