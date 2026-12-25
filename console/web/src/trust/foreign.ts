// What the Asks page needs to answer the server's ask about a foreign request (ADR-045, RT-6.63 step 7):
// who asks, looked up and never read from the ask; the host's record, verified against the person's own keys;
// and the next record, which adds that one person and keeps every other entry.
import type { ForeignInfo, HomesAnswer, KeysView } from "../api/types"
import type { SavedForeign } from "./foreignStore"
import { parseUnsigned } from "./unsigned"
import {
  b64u, loads, normalAnchor, parse, unb64u, verifyAssertion, type ForeignRequests,
} from "./signedobj"

const AHEAD_SEC = 300

export interface Requester { anchor: string; name: string }

type Listed = [sub: string, anchor: string | undefined]

/** The members of the asked home by its own `members`; undefined where the person owns no such home. */
const ownMembers = (f: ForeignInfo, data: HomesAnswer): Listed[] | undefined =>
  data.owned.find((h) => h.name === f.home && !h.retired)
    ?.members?.map((sub) => [sub, data.member_anchors?.[sub]])

/** The owner of the asked home where the person belongs to it, and nobody else of it. */
const homeOwner = (f: ForeignInfo, data: HomesAnswer): Listed[] =>
  (data.member ?? []).filter((h) => h.name === f.home && h.state !== "retired").map((h) => [h.owner, h.owner_anchor])

/** A member of a home the person owns, or the owner of one they belong to, by the anchor the card names. */
function person(f: ForeignInfo, data: HomesAnswer): Requester | null {
  const who = normalAnchor(f.who)
  const found = (ownMembers(f, data) ?? homeOwner(f, data)).find(([, anchor]) => normalAnchor(anchor) === who)
  const name = found && data.names[found[0]]
  return name ? { anchor: who, name } : null
}

/** The person behind an agent, by the server's word from its attestation. */
const behindAgent = (f: ForeignInfo): Requester | null =>
  f.anchor !== undefined && f.name ? { anchor: normalAnchor(f.anchor), name: f.name } : null

/** Who asks, or null where nothing but the card says so. Never the person signing. */
export function requester(f: ForeignInfo, me: string, data: HomesAnswer | null): Requester | null {
  const got = f.from === "agent" ? behindAgent(f) : data && person(f, data)
  return got === null || ["", normalAnchor(me)].includes(got.anchor) ? null : got
}

export type HeldRecord = ForeignRequests & { iat: number; signer: string; signer_key: string }

async function verified(record: string, keys: KeysView): Promise<HeldRecord | null> {
  const env = loads(unb64u(record)) as { object?: unknown; proofs?: { assertion?: Record<string, unknown> } }
  const raw = unb64u(env.object)
  const [kind, parsed] = parse(raw)
  const obj = parsed as unknown as HeldRecord
  const key = keys.keys.find((k) => k.credential_id === obj.signer_key)
  const proof = env.proofs?.assertion
  if (kind !== "foreign-requests" || key === undefined || proof === undefined) return null
  await verifyAssertion({
    public: unb64u(key.public_key), alg: key.alg, authenticatorData: unb64u(proof.authenticator_data),
    clientDataJSON: unb64u(proof.client_data_json), signature: unb64u(proof.signature),
    challengeBytes: raw, rpId: keys.rp_id, origin: keys.origin,
  })
  return obj
}

/** The card's record, only where `me` signed it with a key still on their list and it has the card's number. */
export async function heldRecord(f: ForeignInfo, me: string, keys: KeysView, now: number): Promise<HeldRecord | null> {
  try {
    const obj = await verified(f.record, keys)
    const fits = obj !== null && normalAnchor(obj.signer) === normalAnchor(me) && obj.iat === f.iat
      && obj.iat <= now + AHEAD_SEC
    return fits ? obj : null
  } catch { return null }
}

/** Everyone the login service names an anchor for: the members of the person's own homes, the owners of others. */
const everyone = (data: HomesAnswer): Listed[] => [
  ...Object.entries(data.member_anchors ?? {}),
  ...(data.member ?? []).map((h): Listed => [h.owner, h.owner_anchor]),
]

/** The card's record where it has no signature (RT-6.64): `own` when it is, byte for byte, the setting this browser
 * sent before the first passkey, which the next record then signs whole. Any other could be a host's making and
 * cannot be told from the person's: `foreign`. null: it is not without a signature. */
export function unsignedRecord(f: ForeignInfo, last: SavedForeign | null): { own: HeldRecord } | "foreign" | null {
  try {
    const [, obj] = parseUnsigned(unb64u(f.record))
    const own = last?.unsigned === true && b64u(new TextEncoder().encode(last.envelope)) === f.record
    return own ? { own: obj as unknown as HeldRecord } : "foreign"
  } catch { return null }
}

/** The names the login service gives for the anchors it names. */
export function namesByAnchor(data: HomesAnswer): Map<string, string> {
  return new Map(everyone(data).flatMap(([sub, anchor]) => {
    const name = data.names[sub]
    return name ? [[normalAnchor(anchor), name] as const] : []
  }))
}
