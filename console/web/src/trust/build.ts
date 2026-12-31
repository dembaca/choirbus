// The objects the Manage page signs: the person's keys on the login service's key list (RT-6.55: the
// first one, another device's) and the follow record (ADR-030 point 3, RT-6.54); and the `chat-approvals`
// record (#1379) and the `foreign-requests` record (ADR-045, #1495), which the Manage page sends. Built here, checked by
// `checkObject` before anyone is asked for a gesture, signed by the person's own passkey (the follow and the
// `foreign-requests` record of a person who never had one: without a signature, RT-6.64) and sent as an
// envelope its reader judges again from its bytes. From 0.130.0 the page builds no `owner-key` and no
// `key-removed` (ADR-038): no host takes a key from its carrier, and a key leaves the list on "Your Passkeys".
import {
  LIFE, MAX_OBJECT_BYTES, OWNER_KEY_LIFE, V, b64u, canonical, KEY_ADDED_LIFE, checkObject,
  SignedObjectError, type Bytes, type Json, type Kind, type Pattern,
} from "./signedobj"
import { sign, type PinKey } from "./passkey"
import { checkUnsigned, NO_KEY, UNSIGNED, type SignerKey, type UnsignedKind } from "./unsigned"

export type Proofs = Record<string, Json>

const nonce = (): string => b64u(crypto.getRandomValues(new Uint8Array(16)))

/** The canonical bytes of an envelope, as `pinning.make_envelope` writes them. */
export function envelope(obj: Record<string, Json>, proofs: Proofs): Bytes {
  const raw = canonical({ v: V, kind: "envelope", object: b64u(canonical(obj)), proofs })
  if (raw.length > MAX_OBJECT_BYTES) throw new SignedObjectError("size", "the envelope is over 8 KiB")
  return raw
}

export const text = (raw: Bytes): string => new TextDecoder().decode(raw)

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

const owner = (i: { signer: string; signerKey: SignerKey; now: number }): Record<string, Json> => ({
  v: V, signer: i.signer, signer_key: i.signerKey === UNSIGNED ? NO_KEY : i.signerKey, iat: i.now, exp: i.now + KEY_ADDED_LIFE, nonce: nonce(),
})

async function signed(kind: string, obj: Record<string, Json>, rp: string, cred: string): Promise<Bytes> {
  const full = { ...obj, kind }
  checkObject(full)
  return envelope(full, { assertion: await sign(rp, cred, canonical(full)) })
}

/** A record of the person's signed once more by another key of theirs (RT-6.55 step 5, #1768): every field stays as
 * it is, its `until` too, but the times of the signature itself, the nonce and the key. */
export function signedAgain(kind: Kind, record: Record<string, Json>, by: { signerKey: string; now: number; rp: string }): Promise<Bytes> {
  return signed(kind, { ...record, signer_key: by.signerKey, iat: by.now, exp: by.now + LIFE[kind], nonce: nonce() }, by.rp, by.signerKey)
}

/** An envelope without a signature: the empty `signer_key` and empty proofs together, all else checked as in the
 * signed record. */
function unsigned(kind: UnsignedKind, obj: Record<string, Json>): Bytes {
  const full = { ...obj, kind }
  checkUnsigned(full)
  return envelope(full, {})
}

/** One of the two settings that a person without a passkey may send too. */
async function own(kind: UnsignedKind, obj: Record<string, Json>, by: { rp: string; signerKey: SignerKey }): Promise<Bytes> {
  return by.signerKey === UNSIGNED ? unsigned(kind, obj) : signed(kind, obj, by.rp, by.signerKey)
}

export type KeyAddedIn = { signer: string; signerKey: string; key: PinKey; now: number; rp: string }

/** A `key-added` (RT-6.55 step 5): a listed key of the person signs another device's new key in, and the new key
 * signs the same bytes as its proof of possession. */
export async function keyAddedEnvelope(i: KeyAddedIn): Promise<Bytes> {
  const obj: Record<string, Json> = { ...owner(i), kind: "key-added", key: { ...i.key } }
  checkObject(obj)
  const raw = canonical(obj)
  const assertion = await sign(i.rp, i.signerKey, raw)
  const newKeyAssertion = await sign(i.rp, i.key.cred, raw)
  return envelope(obj, { assertion, new_key_assertion: newKeyAssertion })
}

export type FollowIn = {
  signer: string; signerKey: SignerKey; home: string; persons: string[]; anyOwner: boolean; sandboxed: boolean
  repo: string; hosts: string[]; now: number; until: number; rp: string
}

/** A `follow` (ADR-030 point 3, RT-6.54): the person's agents in `home`, a home of another person, follow
 * its crown under these conditions; with no person and not `anyOwner` it ends the follow. Signed by a listed
 * key of the person, or unsigned; each host judges it against its own pin (the key list, or `CB_OWNER_PIN`). */
export function followEnvelope(i: FollowIn): Promise<Bytes> {
  return own("follow", {
    ...owner(i), home: i.home, persons: [...i.persons], owner: i.anyOwner ? "any" : "named",
    sandboxed: i.sandboxed ? "yes" : "no", repo: i.repo, hosts: [...i.hosts], until: i.until,
  }, i)
}

export type PatternIn = {
  signer: string; signerKey: string; home: string; pattern: Pattern; now: number; until: number; rp: string
  /** "Designated Reviewers: Yes" (RT-6.70 step 8); the key is left out for No. */
  reviewers?: boolean
}

/** A `pattern` (ADR-026 point 3, #807): the organisation pattern a home's owner sets for it, signed by their own
 * passkey. `partners` is `none`, the safer value: nobody reads it yet. */
export function patternEnvelope(i: PatternIn): Promise<Bytes> {
  return signed("pattern", { ...owner(i), home: i.home, pattern: i.pattern, partners: "none", until: i.until,
    ...(i.reviewers ? { reviewers: "designated" } : {}) }, i.rp, i.signerKey)
}

export type MandateIn = {
  signer: string; signerKey: string; home: string; coordinator: string; note: string
  now: number; until: number; rp: string
}

/** A `mandate` (ADR-025's amendment of 2026-12-30, #1383): whose crown's tasks the home's agents accept —
 * `coordinator`, the name of that home, '' ending the mandate ("this home's coordinator"). Signed by the
 * home owner's own passkey alone: a person without one keeps setting it over the login service, unsigned. */
export function mandateEnvelope(i: MandateIn): Promise<Bytes> {
  return signed("mandate", {
    ...owner(i), home: i.home, coordinator: i.coordinator, note: i.note, until: i.until,
  }, i.rp, i.signerKey)
}

export type ChatApprovalsIn = {
  signer: string; signerKey: string; default: string; homes: { home: string; level: string }[]
  now: number; until: number; rp: string
}

/** A `chat-approvals` (ADR-025's amendment of 2026-12-23, point 2; #1379): which approvals of the person's agents
 * need a signature, for all homes and per home. One record holds the whole setting. No page calls it yet. */
export function chatApprovalsEnvelope(i: ChatApprovalsIn): Promise<Bytes> {
  return signed("chat-approvals", {
    ...owner(i), default: i.default, homes: i.homes.map(({ home, level }) => ({ home, level })), until: i.until,
  }, i.rp, i.signerKey)
}

export type ForeignRequestsIn = {
  signer: string; signerKey: SignerKey; default: string; homes: { home: string; level: string; people: string[] }[]
  now: number; until: number; rp: string
}

/** A `foreign-requests` (ADR-045 point 2; #1495): whose foreign requests the person's agents answer without an
 * ask, a default, per home a level and the approved persons. It replaces the whole record before. Signed, or unsigned. */
export function foreignRequestsEnvelope(i: ForeignRequestsIn): Promise<Bytes> {
  return own("foreign-requests", {
    ...owner(i), default: i.default, homes: i.homes.map(({ home, level, people }) => ({ home, level, people: [...people] })),
    until: i.until,
  }, i)
}
