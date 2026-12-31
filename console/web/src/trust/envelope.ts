// The envelope of a signed object and who signed it, as a host checks them (`parse_envelope` and `_signer` in
// mcp/src/choirbus/pinning.py): the strict form first, then the signature by a key on the person's own list.
// `foreign.ts` reads the record on a card with it, `ownSettings.ts` what the person's own trust subject holds.
import type { KeysView } from "../api/types"
import {
  loads, parse, SignedObjectError, unb64u, V, verifyAssertion, type Bytes, type Json, type Kind, type SignedObject,
} from "./signedobj"

type Obj = Record<string, Json>

/** An object whose bytes parsed and whose signature is still to be checked (`checkSigner`). */
export interface Checked { kind: Kind; obj: SignedObject; raw: Bytes; proofs: Obj }

/** What `checkSigner` needs: also of a record whose form this release cannot read. */
export interface Claim { obj: Obj; raw: Bytes; proofs: { assertion?: Json } }

// The proofs each kind's envelope holds, exactly (pinning.PROOFS).
const PROOFS: Record<Kind, readonly string[]> = {
  "owner-key": ["assertion", "mac"], "key-added": ["assertion", "new_key_assertion"], "key-removed": ["assertion"],
  follow: ["assertion"], "chat-approvals": ["assertion"], "foreign-requests": ["assertion"],
  pattern: ["assertion"], mandate: ["assertion"],
}
const ASSERTION = ["authenticator_data", "client_data_json", "signature"] as const

/** `v` where it is an object with exactly these keys, else null. */
function exactly(v: Json | undefined, keys: readonly string[]): Obj | null {
  if (typeof v !== "object" || v === null || Array.isArray(v)) return null
  return Object.keys(v).length === keys.length && keys.every((k) => Object.hasOwn(v, k)) ? v : null
}

function assertionOf(proof: Json | undefined): Record<(typeof ASSERTION)[number], Bytes> {
  const a = exactly(proof, ASSERTION)
  if (a === null) throw new SignedObjectError("proof", `an assertion has exactly ${ASSERTION.join(", ")}`)
  return {
    authenticator_data: unb64u(a.authenticator_data), client_data_json: unb64u(a.client_data_json),
    signature: unb64u(a.signature),
  }
}

/** The envelope's object parsed strictly (canonical bytes, exactly its kind's keys) and its proofs' shape: exactly
 * those its kind needs, each well formed. No signature is checked here. Throws a SignedObjectError. */
export function parseEnvelope(raw: Bytes): Checked {
  const env = exactly(loads(raw), ["v", "kind", "object", "proofs"])
  if (env === null || env.v !== V || env.kind !== "envelope") throw new SignedObjectError("envelope", "not an envelope of v 1")
  const body = unb64u(env.object)
  const [kind, obj] = parse(body)
  const proofs = exactly(env.proofs, PROOFS[kind])
  if (proofs === null) throw new SignedObjectError("proof", `a ${kind} carries exactly ${PROOFS[kind].join(", ")}`)
  for (const [name, proof] of Object.entries(proofs)) {
    if (name === "mac") unb64u(proof)
    else assertionOf(proof)
  }
  return { kind, obj, raw: body, proofs }
}

/** An anchor as records spell it: with dots. A NATS subject's token writes `~` for each. */
export const dotted = (anchor: string): string => anchor.replaceAll("~", ".")

/** Whether signatures can be judged by the list: one with keys, or with removed ones, names what they were made for. */
export const listUsable = (keys: KeysView): boolean => keys.rp_id !== "" && keys.origin !== ""

/** Throws unless `me` signed the claim's bytes with a passkey on their list now. A key the list names as removed
 * counts for nothing, listed or not. */
export async function checkSigner(c: Claim, me: string, keys: KeysView): Promise<void> {
  const live = keys.keys.filter((k) => !keys.removed.some((r) => r.credential_id === k.credential_id))
  if (live.length === 0 || !listUsable(keys)) throw new SignedObjectError("not-pinned", "no key on the list")
  if (c.obj.signer !== dotted(me)) throw new SignedObjectError("signer", "signed for another person")
  const key = live.find((k) => k.credential_id === c.obj.signer_key)
  if (key === undefined) throw new SignedObjectError("signer-key", "the key is not on the list")
  const a = assertionOf(c.proofs.assertion)
  await verifyAssertion({
    public: unb64u(key.public_key), alg: key.alg, authenticatorData: a.authenticator_data,
    clientDataJSON: a.client_data_json, signature: a.signature, challengeBytes: c.raw,
    rpId: keys.rp_id, origin: keys.origin,
  })
}
