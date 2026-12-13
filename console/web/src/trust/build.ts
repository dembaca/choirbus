// The objects the Manage page signs (ADR-024, RT-6.52 step 10): an owner's key at a host and an
// invitation. Built here, checked by `checkObject` before anyone is asked for a gesture, signed
// by the person's own passkey and sent as an envelope the host judges again from its bytes.
import {
  CODE_LEN, INVITATION_LIFE, MAX_OBJECT_BYTES, OWNER_KEY_LIFE, SALT_LEN, TERM_MAX, V, b64u, canonical,
  checkObject, deriveCodeKey, normaliseCode, ownerKeyMac, SignedObjectError, type Bytes, type Json,
} from "./signedobj"
import { sign, type PinKey } from "./passkey"

export type Proofs = Record<string, Json>

const BASE32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"

/** A random one-time text of `n` characters of A-Z and 2-7 (an invitation's code is 26). The
 * rejection step keeps every character equally likely. */
export function randomCode(n: number = CODE_LEN): string {
  let out = ""
  while (out.length < n) {
    for (const b of crypto.getRandomValues(new Uint8Array(n))) {
      if (b < 224 && out.length < n) out += BASE32[b % 32]
    }
  }
  return out
}

/** The code as a person reads it: groups of five, a hyphen between. */
export const spaced = (code: string): string => code.replace(/(.{5})(?=.)/g, "$1-")

const nonce = (): string => b64u(crypto.getRandomValues(new Uint8Array(16)))

/** The canonical bytes of an envelope, as `pinning.make_envelope` writes them. */
export function envelope(obj: Record<string, Json>, proofs: Proofs): Bytes {
  const raw = canonical({ v: V, kind: "envelope", object: b64u(canonical(obj)), proofs })
  if (raw.length > MAX_OBJECT_BYTES) throw new SignedObjectError("size", "the envelope is over 8 KiB")
  return raw
}

export const text = (raw: Bytes): string => new TextDecoder().decode(raw)

export type OwnerKeyIn = { anchor: string; host: string; key: PinKey; code: string; rp: string; origin: string; now: number }

/** The `owner-key` (ADR-024 point 3): the person's own key at one host, with the host's
 * one-time code as a MAC over the bytes and the key's own gesture over them. */
export async function ownerKeyEnvelope(i: OwnerKeyIn): Promise<Bytes> {
  const obj: Record<string, Json> = {
    v: V, kind: "owner-key", anchor: i.anchor, host: i.host, key: { ...i.key }, rp: i.rp, origin: i.origin,
    iat: i.now, exp: i.now + OWNER_KEY_LIFE, nonce: nonce(),
  }
  checkObject(obj)
  const raw = canonical(obj)
  const mac = await ownerKeyMac(normaliseCode(i.code, 16), raw)
  const assertion = await sign(i.rp, i.key.cred, raw)
  return envelope(obj, { assertion, mac: b64u(mac) })
}

export type InviteIn = {
  signer: string; signerKey: string; person: string; agents: string[]; homes: string[]
  classes: string[]; days: number; now: number; rp: string
}

/** The `invitation` (ADR-024 point 4) and the code that goes to the person outside the bus.
 * The code is shown once and never leaves the page: only its key is in the object. */
export async function inviteEnvelope(i: InviteIn): Promise<{ raw: Bytes; code: string }> {
  if (!(i.days >= 1 && i.days <= TERM_MAX / 86400)) throw new SignedObjectError("term", "1 to 90 days")
  const code = randomCode()
  const salt = crypto.getRandomValues(new Uint8Array(SALT_LEN))
  const { pub } = await deriveCodeKey(code, salt)
  const obj: Record<string, Json> = {
    v: V, kind: "invitation", signer: i.signer, signer_key: i.signerKey, person: i.person, agents: i.agents,
    homes: i.homes, classes: i.classes, until: i.now + i.days * 86400, salt: b64u(salt), code_key: b64u(pub),
    class: "host", action: "trust", iat: i.now, exp: i.now + INVITATION_LIFE, nonce: nonce(),
  }
  checkObject(obj)
  const assertion = await sign(i.rp, i.signerKey, canonical(obj))
  return { raw: envelope(obj, { assertion }), code }
}
