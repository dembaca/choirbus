// A person's own setting without a signature (RT-6.64, #1494): when the page may send one, and what it says of one it
// sent. Only "Accept tasks from" and "Accept foreign requests from", only while the person never had a passkey.
import type { ConsoleApi, KeysView } from "../api/types"
import { canonical, checkObject, loads, SignedObjectError, unb64u, V, type Bytes, type Json, type Kind, type SignedObject } from "./signedobj"

/** In a credential id's place: the record goes out without a signature, since the person never had a passkey.
 * Never an empty text or null, so that a missing key cannot turn into it. */
export const UNSIGNED: unique symbol = Symbol("unsigned")
export type SignerKey = string | typeof UNSIGNED

/** The `signer_key` of a record without a signature; no credential id is empty. */
export const NO_KEY = ""
const STAND_IN = "AA" // a credential id in its place, so that the object meets its signed twin's schema
export const UNSIGNED_KINDS = ["follow", "foreign-requests"] as const
export type UnsignedKind = (typeof UNSIGNED_KINDS)[number]

/** Checks an object of the two kinds that names no key as strictly as its signed twin, or throws. */
export function checkUnsigned(obj: Record<string, Json>): void {
  if (!UNSIGNED_KINDS.some((k) => k === obj.kind)) throw new SignedObjectError("kind", "only a person's own settings come unsigned")
  if (obj.signer_key !== NO_KEY) throw new SignedObjectError("signer-key", "an unsigned record names no key")
  checkObject({ ...obj, signer_key: STAND_IN })
}

/** Its fields; a value that is no object has none that fit. */
const asRecord = (v: Json): Record<string, Json> => Object(v) as Record<string, Json>

/** The record of an envelope without a signature, read as the host reads it (`unsigned.parse`, the same vectors:
 * tests/vectors/unsigned-settings.json), or throws. */
export function parseUnsigned(raw: Bytes): [Kind, SignedObject] {
  const env = asRecord(loads(raw))
  const same = canonical({ v: V, kind: "envelope", object: env.object ?? null, proofs: {} })
  if (String(canonical(env)) !== String(same)) throw new SignedObjectError("envelope", "not an envelope of v 1 with empty proofs")
  const body = unb64u(env.object)
  const obj = asRecord(loads(body))
  checkUnsigned(obj)
  if (String(canonical(obj)) !== String(body)) throw new SignedObjectError("not-canonical", "the bytes are not the canonical ones")
  return [obj.kind as Kind, obj as SignedObject]
}

/** What the login service's key list says of a person: `never` had a passkey, has a `key`, had one and none is left
 * (`gone`), or `unread`. Only `never` lets a setting go out unsigned. */
export type KeyState = "never" | "key" | "gone" | "unread"

/** `stored`: the passkey this browser made for a host before 0.130.0, by which a host may once have pinned the
 * person: no `never` then, whatever the list says. */
export function keyState(view: Partial<Pick<KeysView, "keys" | "removed">> | null, stored: string | null): KeyState {
  if (view?.keys === undefined) return "unread"
  if (view.keys.length > 0) return "key"
  const none = view.removed?.length === 0
  return none && stored === null ? "never" : "gone"
}

/** Whether the first passkey (or the first after all were removed) was just added: never on a page that was only
 * opened, where the list was not read before. */
export const firstKeyCame = (was: KeyState, now: KeyState): boolean => now === "key" && ["never", "gone"].includes(was)

/** The word beside a setting that has no signature: `set` before the first passkey, `due` once one can sign it. */
export type Unsigned = "set" | "due"

export const unsignedMark = (unsigned: boolean | undefined, keys: KeyState): Unsigned | null => {
  if (!unsigned) return null
  return keys === "key" ? "due" : "set"
}

export const NEEDS_KEY = "Not sent: this needs your passkey's signature."
export const KEYS_UNREAD = "Not sent: your key list could not be read."

/** Asks the login service once more right before an unsigned record goes out: a passkey made in another tab ends it.
 * Throws where the list does not say `never` now. */
export async function stillNever(api: Pick<ConsoleApi, "keysList">, stored: string | null): Promise<void> {
  const view = await api.keysList().catch(() => null)
  const now = keyState(view, stored)
  if (now !== "never") throw new KeysChanged(view)
}

/** Nothing went out, since the key list says something else now, or, for a record without a signature, nothing. */
export class KeysChanged extends Error {
  constructor(readonly view: KeysView | null, text = view === null ? KEYS_UNREAD : NEEDS_KEY) {
    super(text)
    this.name = "KeysChanged"
  }
}
