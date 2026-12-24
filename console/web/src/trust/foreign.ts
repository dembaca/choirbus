// What the Asks page needs to answer the server's ask about a foreign request (ADR-045, RT-6.63 step 7):
// who asks, looked up and never read from the ask; the host's record, verified against the person's own keys;
// and the next record, which adds that one person and keeps every other entry.
import type { ForeignInfo, HomesAnswer, KeysView } from "../api/types"
import {
  b64u, checkObject, loads, normalAnchor, parse, unb64u, verifyAssertion, KEY_ADDED_LIFE, V, type ForeignRequests,
} from "./signedobj"

/** How long the page signs for: 30 days from now, as "Renew" does. */
export const FOREIGN_TERM = 30 * 24 * 3600
const AHEAD_SEC = 300

export interface Requester { anchor: string; name: string }

/** A member of a home the person owns, or the owner of one they belong to, by the anchor the card names. */
function person(who: string, home: string, data: HomesAnswer): Requester | null {
  const owned = data.owned.find((h) => h.name === home && !h.retired)
  const member = (data.member ?? []).find((h) => h.name === home && h.state !== "retired")
  const listed: [string, string | undefined][] = owned
    ? Object.entries(owned.member_anchors ?? {})
    : member ? [[member.owner, member.owner_anchor]] : []
  const sub = listed.find(([, anchor]) => normalAnchor(anchor) === who)?.[0]
  const name = sub === undefined ? undefined : data.names[sub]
  return name ? { anchor: who, name } : null
}

/** Who asks, or null where nothing but the card says so. Never the person signing. */
export function requester(f: ForeignInfo, me: string, data: HomesAnswer | null): Requester | null {
  const got = f.from === "agent"
    ? f.anchor !== undefined && f.name ? { anchor: normalAnchor(f.anchor), name: f.name } : null
    : data === null ? null : person(normalAnchor(f.who), f.home, data)
  return got === null || got.anchor === "" || got.anchor === normalAnchor(me) ? null : got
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

/** `old`'s homes with `anchor` approved in `home`; a home without an entry gets one with the default's level. */
export function withPerson(old: ForeignRequests, home: string, anchor: string): ForeignRequests["homes"] {
  const homes = old.homes.map((e) => ({ ...e, people: [...e.people] }))
  let entry = homes.find((e) => e.home === home)
  if (entry === undefined) homes.push(entry = { home, level: old.default, people: [] })
  if (!entry.people.some((p) => normalAnchor(p) === anchor)) entry.people.push(anchor)
  return homes
}

/** Whether a record of these homes keeps the schema's bounds (16 homes, 32 persons, 5 KiB). */
export function fitsRecord(def: string, homes: ForeignRequests["homes"], signer: string, signerKey: string): boolean {
  try {
    checkObject({
      v: V, kind: "foreign-requests", signer, signer_key: signerKey, default: def, homes, iat: 1,
      until: 1 + FOREIGN_TERM, exp: 1 + KEY_ADDED_LIFE, nonce: b64u(new Uint8Array(16)),
    })
    return true
  } catch { return false }
}

export interface PreviewLine { home: string; here: boolean; people: { name: string; added: boolean }[] }

/** The names the login service gives for the anchors it names. */
function namesByAnchor(data: HomesAnswer | null): Map<string, string> {
  const listed: [string | undefined, string][] = [
    ...(data?.owned ?? []).flatMap((h) => Object.entries(h.member_anchors ?? {}).map(
      ([sub, anchor]): [string, string] => [anchor, sub])),
    ...(data?.member ?? []).map((h): [string | undefined, string] => [h.owner_anchor, h.owner]),
  ]
  return new Map(listed.flatMap(([anchor, sub]) => {
    const name = data?.names[sub]
    return name ? [[normalAnchor(anchor), name] as const] : []
  }))
}

/** Who is approved once the record is signed, one line a home, the asked home first. A person without a name
 * here stands with their anchor. */
export function preview(homes: ForeignRequests["homes"], here: string, who: Requester,
                        data: HomesAnswer | null): PreviewLine[] {
  const names = namesByAnchor(data).set(who.anchor, who.name)
  const line = (e: ForeignRequests["homes"][number]): PreviewLine => ({
    home: e.home, here: e.home === here,
    people: e.people.map((p) => ({
      name: names.get(normalAnchor(p)) ?? p, added: e.home === here && normalAnchor(p) === who.anchor })),
  })
  return homes.filter((e) => e.people.length > 0).map(line)
    .sort((a, b) => Number(b.here) - Number(a.here) || a.home.localeCompare(b.home))
}

const KEY = (anchor: string): string => `cb.trust.foreign.${anchor}`

/** The number of the record this browser signed last, 0 for none. */
export function signedNumber(anchor: string): number {
  try { return Number(localStorage.getItem(KEY(anchor))) || 0 } catch { return 0 }
}

export function noteSigned(anchor: string, iat: number): void {
  if (iat <= signedNumber(anchor)) return
  try { localStorage.setItem(KEY(anchor), String(iat)) } catch { /* private mode */ }
}
