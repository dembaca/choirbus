// What the Asks page needs to answer the server's ask about a foreign request (ADR-045, RT-6.63 step 7):
// who asks, looked up and never read from the ask; the host's record, verified against the person's own keys;
// and the next record, which adds that one person and keeps every other entry.
import type { ForeignInfo, HomesAnswer, KeysView } from "../api/types"
import type { SavedForeign } from "./foreignStore"
import { parseUnsigned } from "./unsigned"
import { checkSigner, parseEnvelope } from "./envelope"
import { b64u, normalAnchor, unb64u, type ForeignRequests } from "./signedobj"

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

/** The card's record, only where `me` signed it with a key still on their list and it has the card's number. */
export async function heldRecord(f: ForeignInfo, me: string, keys: KeysView, now: number): Promise<HeldRecord | null> {
  try {
    const c = parseEnvelope(unb64u(f.record))
    const obj = c.obj as unknown as HeldRecord
    if (c.kind !== "foreign-requests" || obj.iat !== f.iat || obj.iat > now + AHEAD_SEC) return null
    await checkSigner(c, me, keys)
    return obj
  } catch { return null }
}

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

/** Everyone the login service names an anchor for: the members of the person's own homes, the owners of others. */
const everyone = (data: HomesAnswer): Listed[] => [
  ...Object.entries(data.member_anchors ?? {}),
  ...(data.member ?? []).map((h): Listed => [h.owner, h.owner_anchor]),
]

/** The names the login service gives for the anchors it names. */
export function namesByAnchor(data: HomesAnswer): Map<string, string> {
  return new Map(everyone(data).flatMap(([sub, anchor]) => {
    const name = data.names[sub]
    return name ? [[normalAnchor(anchor), name] as const] : []
  }))
}
