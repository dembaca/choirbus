// The objects the Manage page signs (ADR-024, RT-6.52 step 10): an owner's key at a host and an
// invitation. Built here, checked by `checkObject` before anyone is asked for a gesture, signed
// by the person's own passkey and sent as an envelope the host judges again from its bytes.
import {
  CODE_LEN, INVITATION_LIFE, MAX_OBJECT_BYTES, OWNER_KEY_LIFE, SALT_LEN, TERM_MAX, V, b64u, canonical,
  KEY_ADDED_LIFE, checkObject, deriveCodeKey, digest, loads, normaliseCode, ownerKeyMac, parse, signEd25519, unb64u,
  SignedObjectError, type Bytes, type Json,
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
  const { seed, pub } = await deriveCodeKey(code, salt)
  seed.fill(0) // only the public half goes into the object
  const obj: Record<string, Json> = {
    v: V, kind: "invitation", signer: i.signer, signer_key: i.signerKey, person: i.person, agents: i.agents,
    homes: i.homes, classes: i.classes, until: i.now + i.days * 86400, salt: b64u(salt), code_key: b64u(pub),
    class: "host", action: "trust", iat: i.now, exp: i.now + INVITATION_LIFE, nonce: nonce(),
  }
  checkObject(obj)
  const assertion = await sign(i.rp, i.signerKey, canonical(obj))
  return { raw: envelope(obj, { assertion }), code }
}

const owner = (i: { signer: string; signerKey: string; now: number }): Record<string, Json> => ({
  v: V, signer: i.signer, signer_key: i.signerKey, iat: i.now, exp: i.now + KEY_ADDED_LIFE, nonce: nonce(),
})

async function signed(kind: string, obj: Record<string, Json>, rp: string, cred: string): Promise<Bytes> {
  const full = { ...obj, kind }
  checkObject(full)
  return envelope(full, { assertion: await sign(rp, cred, canonical(full)) })
}

export type RenewIn = { signer: string; signerKey: string; persons: string[]; days: number; now: number; rp: string }

/** A `renewal` (ADR-024 point 6): other people's pins to a new `until`; the host caps it at 90 days
 * after each pin's last confirmation at its own terminal. */
export function renewalEnvelope(i: RenewIn): Promise<Bytes> {
  if (!(i.days >= 1 && i.days <= TERM_MAX / 86400)) throw new SignedObjectError("term", "1 to 90 days")
  return signed("renewal", { ...owner(i), persons: i.persons, until: i.now + i.days * 86400, class: "host", action: "trust" },
    i.rp, i.signerKey)
}

export type RemoveIn = { signer: string; signerKey: string; person: string; target: string; now: number; rp: string }

/** A `removal` (point 7): a person (empty `target`) or one of their keys, acted on at once. */
export function removalEnvelope(i: RemoveIn): Promise<Bytes> {
  return signed("removal", { ...owner(i), person: i.person, target: i.target, class: "host", action: "trust" }, i.rp, i.signerKey)
}

export type KeyAddedIn = { signer: string; signerKey: string; key: PinKey; now: number; rp: string }

/** A `key-added` (point 5): a pinned key signs another device's new key in, and the new key signs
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

/** A `key-removed` (point 5): another pinned key takes one away, acted on at once. */
export function keyRemovedEnvelope(i: KeyRemovedIn): Promise<Bytes> {
  return signed("key-removed", { ...owner(i), target: i.target }, i.rp, i.signerKey)
}

export type WithdrawIn = { signer: string; signerKey: string; now: number; rp: string }

/** A `withdrawal`: the person leaves, signed with any key pinned for them. */
export function withdrawalEnvelope(i: WithdrawIn): Promise<Bytes> {
  return signed("withdrawal", owner(i), i.rp, i.signerKey)
}

/** What an invitation text says, read from its own bytes: shown to the person before any gesture. */
export type Described = { signer: string; person: string; homes: string[]; agents: string[]; classes: string[]; iat: number; exp: number; until: number }
export function describeInvitation(invitation: string): Described {
  const env = loads(new TextEncoder().encode(invitation)) as { object?: string }
  const [kind, inv] = parse(unb64u(env.object))
  if (kind !== "invitation") throw new SignedObjectError("kind", "that text is no invitation")
  return { signer: inv.signer as string, person: inv.person as string, homes: inv.homes as string[], agents: inv.agents as string[],
    classes: inv.classes as string[], iat: inv.iat as number, exp: inv.exp as number, until: inv.until as number }
}

export type AcceptIn = { invitation: string; code: string; person: string; key: PinKey; now: number; rp: string }

/** An `acceptance` (point 4): the person's new key signs its own acceptance of an invitation, and
 * the code key (from the code and the invitation's salt) signs the same bytes, which proves they
 * know a code that never crossed the bus. `invitation` is the text the owner handed over. */
export async function acceptEnvelope(i: AcceptIn): Promise<Bytes> {
  const env = loads(new TextEncoder().encode(i.invitation)) as { object?: string }
  const raw = unb64u(env.object)
  const [kind, inv] = parse(raw)
  if (kind !== "invitation") throw new SignedObjectError("kind", "that text is no invitation")
  if (inv.person !== i.person) throw new SignedObjectError("person", "this invitation is for another person")
  if (i.now < (inv.iat as number) || i.now > (inv.exp as number)) throw new SignedObjectError("time", "the invitation is not live")
  const { seed, pub } = await deriveCodeKey(i.code, unb64u(inv.salt as string))
  if (b64u(pub) !== inv.code_key) throw new SignedObjectError("code", "this code does not open the invitation")
  const obj: Record<string, Json> = {
    v: V, kind: "acceptance", invitation: await digest(raw), signer: i.person, key: { ...i.key },
    iat: i.now, exp: inv.exp as number, nonce: nonce(),
  }
  checkObject(obj)
  const bytes = canonical(obj)
  const codeSig = b64u(await signEd25519(seed, bytes))
  seed.fill(0)
  return envelope(obj, { assertion: await sign(i.rp, i.key.cred, bytes), code_sig: codeSig })
}
