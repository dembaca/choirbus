// Signed approvals (ADR-022 points 3 and 5, RT-6.11): what the console signs when a person answers an ask of
// class `effect` or `host`. Two keys: the person's passkey (one gesture a day certifies the session key, and one
// per `host` approval), and a session key (ECDSA P-256, made here by WebCrypto as not extractable) that signs
// `effect` approvals by a click for up to 8 hours. These two kinds belong to the approvals, not to the owner's
// key objects of `signedobj.ts`; the host reads them against `tests/vectors/signed-approval.json`.
import { envelope } from "./build"
import { canonical, b64u, SignedObjectError, V, type Bytes, type Json } from "./signedobj"
import { sign, type PinKey } from "./passkey"

export const APPROVAL_LIFE = 10 * 60 // `exp` at most this after `iat`
export const SESSION_LIFE = 8 * 3600 // a session key's certificate: at most 8 hours
export const HOMES_MAX = 16
export const CLASSES = ["approach", "effect", "host"] as const
export type AskClass = (typeof CLASSES)[number]

const nonce = (): string => b64u(crypto.getRandomValues(new Uint8Array(16)))
const sha256 = async (data: Bytes): Promise<Bytes> => new Uint8Array(await crypto.subtle.digest("SHA-256", data))

/** The id of a session key: base64url of SHA-256 of its public key as SPKI (`key` of an `effect` approval). */
export const sessionKeyId = async (spki: Bytes): Promise<string> => b64u(await sha256(spki))

/** A fresh session key: ECDSA P-256 whose private half the browser cannot export. */
export async function makeSessionKey(): Promise<{ pair: CryptoKeyPair; spki: Bytes }> {
  const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, false, ["sign", "verify"])
  return { pair, spki: new Uint8Array(await crypto.subtle.exportKey("spki", pair.publicKey)) }
}

export type CertificateIn = { anchor: string; signerCred: string | readonly string[]; spki: Bytes; homes: string[]; rp: string; now: number }

const validHomes = (homes: readonly string[]): boolean =>
  homes.length > 0 && homes.length <= HOMES_MAX && new Set(homes).size === homes.length

/** The session key's certificate (`kind: "session-key"`) signed by the person's passkey: one gesture. Only class
 * `effect`, never `host`; the homes it may approve in (at most 16). */
export async function certificateEnvelope(i: CertificateIn): Promise<Bytes> {
  if (!validHomes(i.homes)) {
    throw new SignedObjectError("homes", "a session key names one to 16 different homes")
  }
  const obj: Record<string, Json> = {
    v: V, kind: "session-key", pub: b64u(i.spki), signer: i.anchor, iat: i.now, exp: i.now + SESSION_LIFE,
    classes: ["effect"], homes: [...i.homes].sort(), nonce: nonce(),
  }
  return envelope(obj, { assertion: await sign(i.rp, i.signerCred, canonical(obj)) })
}

/** The typed action of an ask as its card v3 carries it (ADR-021 point 3). */
export type AskTyped = { ask: string; agent: string; card: string; class: AskClass; action: string; object: string; scope: string }

export type ApprovalIn = AskTyped & { answer: string; anchor: string; key: string; now: number }

/** The signed approval's object (`kind: "signed-approval"`): bound to the ask, the card's digest, the typed
 * action, the answer, the signer and the key; ten minutes at most. `approach` approves nothing and is never signed. */
export function approvalObject(i: ApprovalIn): Record<string, Json> {
  if (i.class !== "effect" && i.class !== "host") throw new SignedObjectError("class", "only an effect or host ask is signed")
  return {
    v: V, kind: "signed-approval", ask: i.ask, agent: i.agent, card: i.card, class: i.class, action: i.action,
    object: i.object, scope: i.scope, answer: i.answer, signer: i.anchor, key: i.key, iat: i.now,
    exp: i.now + APPROVAL_LIFE, nonce: nonce(),
  }
}

/** A `host` approval: the passkey itself signs this one approval, with the system's dialog. */
export async function hostApprovalEnvelope(i: ApprovalIn & { rp: string }): Promise<Bytes> {
  if (i.class !== "host") throw new SignedObjectError("class", "this is for a host ask")
  const obj = approvalObject(i)
  return envelope(obj, { assertion: await sign(i.rp, i.key, canonical(obj)) })
}

/** An `effect` approval: the session key signs the bytes (raw r‖s, as WebCrypto gives it) and the envelope
 * carries the session key's certificate (the envelope of `certificateEnvelope`, base64url). */
export async function effectApprovalEnvelope(i: ApprovalIn, session: CryptoKey, certificate: Bytes): Promise<Bytes> {
  if (i.class !== "effect") throw new SignedObjectError("class", "this is for an effect ask")
  const obj = approvalObject(i)
  const sig = new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, session, canonical(obj)))
  return envelope(obj, { session_signature: b64u(sig), certificate: b64u(certificate) })
}

export type { PinKey }
