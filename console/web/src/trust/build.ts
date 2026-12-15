// The objects the Manage page signs: for the person's own key (ADR-024, RT-6.52 step 10) the
// first one at a host, another device's, a lost one's removal; and the follow record (ADR-030
// point 3, RT-6.54). Built here, checked by `checkObject` before anyone is asked for a gesture, signed
// by the person's own passkey and sent as an envelope the host judges again from its bytes.
import {
  MAX_OBJECT_BYTES, OWNER_KEY_LIFE, V, b64u, canonical, KEY_ADDED_LIFE, checkObject, normaliseCode, ownerKeyMac,
  SignedObjectError, type Bytes, type Json,
} from "./signedobj"
import { sign, type PinKey } from "./passkey"

export type Proofs = Record<string, Json>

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

export type FirstKeyIn = { anchor: string; key: PinKey; rp: string; origin: string; now: number }

/** A person's `first-key` (RT-6.55 step 4): the login service's own object for a list with no live key,
 * signed by the new key alone as its proof of possession; the relying party id and origin are the ones the
 * login service was told to accept. */
export async function firstKeyEnvelope(i: FirstKeyIn): Promise<Bytes> {
  const obj: Record<string, Json> = {
    v: V, kind: "first-key", anchor: i.anchor, key: { ...i.key }, rp: i.rp, origin: i.origin,
    iat: i.now, exp: i.now + OWNER_KEY_LIFE, nonce: nonce(),
  }
  // not one of the host's kinds (the Python and Go readers and the shared vectors know none such): the
  // login service reads it alone, with its own checks, and says why when it refuses
  if (i.anchor === "" || i.rp === "" || i.origin === "") throw new SignedObjectError("schema", "an anchor, a relying party id and an origin are needed")
  return envelope(obj, { new_key_assertion: await sign(i.rp, i.key.cred, canonical(obj)) })
}

const owner = (i: { signer: string; signerKey: string; now: number }): Record<string, Json> => ({
  v: V, signer: i.signer, signer_key: i.signerKey, iat: i.now, exp: i.now + KEY_ADDED_LIFE, nonce: nonce(),
})

async function signed(kind: string, obj: Record<string, Json>, rp: string, cred: string): Promise<Bytes> {
  const full = { ...obj, kind }
  checkObject(full)
  return envelope(full, { assertion: await sign(rp, cred, canonical(full)) })
}

export type KeyAddedIn = { signer: string; signerKey: string; key: PinKey; now: number; rp: string }

/** A `key-added` (point 5): a pinned key of the person signs another device's new key in, and the new key signs
 * the same bytes as its proof of possession. The host holds it pending until its owner confirms. */
export async function keyAddedEnvelope(i: KeyAddedIn): Promise<Bytes> {
  const obj: Record<string, Json> = { ...owner(i), kind: "key-added", key: { ...i.key } }
  checkObject(obj)
  const raw = canonical(obj)
  const assertion = await sign(i.rp, i.signerKey, raw)
  const newKeyAssertion = await sign(i.rp, i.key.cred, raw)
  return envelope(obj, { assertion, new_key_assertion: newKeyAssertion })
}

export type KeyRemovedIn = { signer: string; signerKey: string; target: string; now: number; rp: string }

/** A `key-removed` (point 5): another pinned key of the person takes one away, acted on at once. */
export function keyRemovedEnvelope(i: KeyRemovedIn): Promise<Bytes> {
  return signed("key-removed", { ...owner(i), target: i.target }, i.rp, i.signerKey)
}

export type FollowIn = {
  signer: string; signerKey: string; home: string; persons: string[]; anyOwner: boolean; sandboxed: boolean
  repo: string; hosts: string[]; now: number; until: number; rp: string
}

/** A `follow` (ADR-030 point 3, RT-6.54): the person's agents in `home`, a home of another person, follow
 * its crown under these conditions; with no person and not `anyOwner` it ends the follow. Signed by a pinned
 * key of the person; each host judges it against its own pin. */
export function followEnvelope(i: FollowIn): Promise<Bytes> {
  return signed("follow", {
    ...owner(i), home: i.home, persons: [...i.persons], owner: i.anyOwner ? "any" : "named",
    sandboxed: i.sandboxed ? "yes" : "no", repo: i.repo, hosts: [...i.hosts], until: i.until,
  }, i.rp, i.signerKey)
}
