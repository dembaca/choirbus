// The person's own settings, read back from their own trust subjects `<trust>.<home>.<anchor>` (#1595, RT-6.52
// step 10a) and checked here: nothing counts on the word of the console's server. The rules are the hosts'
// (mcp/src/choirbus: pinning.py, approvallevel.py, foreignrecord.py, follow.py), held to them by the shared vectors
// tests/vectors/own-settings.json. What a host knows and a browser does not is listed in the vectors' `about`.
//
// A `follow` counts only on the subject of the home it names. A `chat-approvals` and a `foreign-requests` hold the
// whole setting and name no home they were sent to, so nothing ties one to its subject but the sender's anchor.
import type { KeysView } from "../api/types"
import { checkSigner, dotted, parseEnvelope, type Checked, type Claim } from "./envelope"
import {
  chatApprovalLevel, checkSignedTimes, digest, foreignRequestLevel, FOREIGN_LEVELS, INT_MAX, loads, SignedObjectError, SKEW_SEC,
  unb64u, type ApprovalLevel, type Pattern, type Bytes, type ChatApprovals, type ForeignLevel, type ForeignRequests, type Json, type Kind,
} from "./signedobj"
import { parseUnsigned, type UnsignedKind } from "./unsigned"

/** How many records the stream keeps on one subject (`TrustMaxMsgsPerSubject` in the login service). */
export const SUBJECT_KEEPS = 32

/** One record as it came, in the stream's order; `home` from its subject, never from the record. */
export interface Delivered { home: string; raw: Bytes }

type Signed = { signer: string; signer_key: string; iat: number; until: number }
export type ApprovalsRecord = ChatApprovals & Signed
export type RequestsRecord = ForeignRequests & Signed
export type FollowRecord = Signed & {
  home: string; persons: string[]; owner: "named" | "any"; sandboxed: "yes" | "no"; repo: string; hosts: string[]
}

/** Why the newest record cannot be named as the setting, though the person signed one: two of one second, one of the
 * future, one this release cannot read, or a follow by a key that is not on the list. No older one counts then. */
export type Doubt = "same-second" | "future" | "unreadable" | "suspended"

/** What the hosts' rule selects. `at`: the record's place in what was delivered. `ended`: past its `until`, or a
 * follow that names nobody. `among`: the places of the records a whole setting's doubt is about. `unknown`: none was found, but a subject holds as many records as the stream keeps, so
 * an older one may have been pushed out. */
export type Found<R> =
  | { state: "in-force" | "ended"; record: R; at: number }
  | { state: "doubt"; why: Doubt; iat: number; among?: number[] }
  | { state: "none" | "unknown" }

/** A record that counts for nothing: `reason` is the short word of the rule it breaks. `gone`: when the key it names
 * was removed from the person's list, for one of the two whole settings that names them and such a key. Its signature
 * cannot be checked any more, since the list keeps no public key of a removed one. */
export interface Refused { at: number; home: string; kind: Kind | null; iat: number | null; reason: string; gone?: number }
/** A record without a signature (RT-6.64): never a setting here. */
export interface Bare { at: number; home: string; kind: UnsignedKind; iat: number }

export interface OwnSettings {
  approvals: Found<ApprovalsRecord>
  requests: Found<RequestsRecord>
  /** The newest `foreign-requests` that is not of the future, all of one second: where each says "Nobody" for a home,
   * that holds whatever `requests` says, after its end too (`requestsAt`). Empty where one cannot be read. */
  narrowing: RequestsRecord[]
  /** Per home a record came on. */
  follow: Map<string, Found<FollowRecord>>
  refused: Refused[]
  unsigned: Bare[]
  /** The homes whose subject held as many records as the stream keeps. */
  full: string[]
}

type Whole = "chat-approvals" | "foreign-requests"
const WHOLE: readonly string[] = ["chat-approvals", "foreign-requests"]
const FIELD_MAX = 1024 // bytes of a credential id, as the schema's

/** A verified `chat-approvals` or `foreign-requests`; `record` null: signed, but in no form this release reads. */
interface Kept { at: number; iat: number; digest: string; record: Signed | null }
interface FollowState { held: { record: FollowRecord; at: number } | null; suspended: number | null }

const ruleOf = (e: unknown): string => {
  if (e instanceof SignedObjectError) return e.rule
  throw e
}

/** The rule a check breaks, null when it holds. */
const broken = async (check: () => void | Promise<void>): Promise<string | null> => {
  try { await check(); return null } catch (e) { return ruleOf(e) }
}

/** A record that says it is one of the two whole settings and breaks its form (a later release's), with only who
 * signed it and when, as the host's `_unreadable`: signed by the person it may be the newest. */
function unreadable(raw: Bytes): (Claim & { kind: Whole; iat: number }) | null {
  try {
    const env = loads(raw) as { object?: Json; proofs?: { assertion?: Json } }
    const body = unb64u(env.object)
    const { kind, signer, signer_key, iat } = loads(body) as Record<string, Json>
    const key = unb64u(signer_key)
    const fits = WHOLE.includes(kind as string) && typeof signer === "string" && key.length > 0 && key.length <= FIELD_MAX
      && typeof iat === "number" && iat >= 0 && iat <= INT_MAX && env.proofs?.assertion !== undefined
    if (!fits) return null
    return { kind: kind as Whole, iat: iat as number, raw: body, proofs: { assertion: env.proofs?.assertion },
      obj: { signer: signer as string, signer_key: signer_key as string } }
  } catch { return null }
}

const endsFollow = (r: FollowRecord): boolean => r.persons.length === 0 && r.owner !== "any"

/** By `iat`; of two of the same second the one that ends the follow wins, else the one that came first stays. */
const replaces = (next: FollowRecord, held: FollowRecord): boolean =>
  next.iat === held.iat ? endsFollow(next) : next.iat > held.iat

/** Reads the records one after the other, in their order. */
class Reading {
  readonly refused: Refused[] = []
  readonly unsigned: Bare[] = []
  readonly kept: Record<Whole, Kept[]> = { "chat-approvals": [], "foreign-requests": [] }
  readonly follows = new Map<string, FollowState>()

  constructor(private readonly me: string, private readonly keys: KeysView, private readonly now: number) {}

  async take(d: Delivered, at: number): Promise<void> {
    if (!this.follows.has(d.home)) this.follows.set(d.home, { held: null, suspended: null })
    let c: Checked
    try { c = parseEnvelope(d.raw) } catch (e) {
      await this.unparsed(d, at, ruleOf(e))
      return
    }
    if (c.kind === "follow") await this.follow(c, d.home, at)
    else if (WHOLE.includes(c.kind)) await this.whole(c, d.home, at)
    else this.refuse(d.home, at, c, "kind") // a home's `pattern` is none of these settings (`ownPatterns`); a key's object no host takes from here (ADR-038)
  }

  private refuse(home: string, at: number, c: { kind: Kind; obj: { iat: number } } | null, reason: string): void {
    this.refused.push({ at, home, kind: c?.kind ?? null, iat: c?.obj.iat ?? null, reason })
  }

  /** `signer-key` says that the record names the person themselves and a key that is not on their list. */
  private gone(c: Claim | null, reason: string | null): { gone?: number } {
    const key = reason === "signer-key" ? this.keys.removed.find((k) => k.credential_id === c?.obj.signer_key) : undefined
    return key === undefined ? {} : { gone: key.at }
  }

  private async unparsed(d: Delivered, at: number, reason: string): Promise<void> {
    if (this.bare(d, at)) return
    const u = unreadable(d.raw)
    const signer = u === null ? null : await broken(() => checkSigner(u, this.me, this.keys))
    this.refused.push({ at, home: d.home, kind: u?.kind ?? null, iat: u?.iat ?? null, reason, ...this.gone(u, signer) })
    if (u !== null && signer === null) {
      this.kept[u.kind].push({ at, iat: u.iat, digest: await digest(u.raw), record: null })
    }
  }

  /** Whether it is a record without a signature: listed as one, or refused. */
  private bare(d: Delivered, at: number): boolean {
    let c: { kind: Kind; obj: Signed & { home?: string } }
    try {
      const [kind, obj] = parseUnsigned(d.raw)
      c = { kind, obj: obj as unknown as Signed & { home?: string } }
    } catch (e) { ruleOf(e); return false }
    const reason = this.bareFault(c.obj, d.home)
    if (reason === null) this.unsigned.push({ at, home: d.home, kind: c.kind as UnsignedKind, iat: c.obj.iat })
    else this.refuse(d.home, at, c, reason)
    return true
  }

  private bareFault(o: Signed & { home?: string }, home: string): string | null {
    if (o.signer !== dotted(this.me)) return "signer"
    if (o.home !== undefined && o.home !== home) return "home"
    return o.iat > this.now + SKEW_SEC ? "iat-future" : null
  }

  private async whole(c: Checked, home: string, at: number): Promise<void> {
    const reason = await broken(() => checkSigner(c, this.me, this.keys))
    if (reason !== null) this.refused.push({ at, home, kind: c.kind, iat: c.obj.iat, reason, ...this.gone(c, reason) })
    else this.kept[c.kind as Whole].push({ at, iat: c.obj.iat, digest: await digest(c.raw), record: c.obj as unknown as Signed })
  }

  private async follow(c: Checked, home: string, at: number): Promise<void> {
    const record = c.obj as unknown as FollowRecord
    const state = this.follows.get(home) as FollowState
    const reason = record.home !== home ? "home" : await broken(async () => {
      checkSignedTimes(record, this.now)
      await checkSigner(c, this.me, this.keys)
    })
    if (reason !== null) {
      this.refuse(home, at, c, reason)
      // the person's own record by a key this list does not hold: it may be the end of the follow, so no older one counts
      if (reason === "signer-key" && record.iat >= (state.held?.record.iat ?? 0)) {
        state.suspended = Math.max(record.iat, state.suspended ?? 0)
      }
      return
    }
    if (state.held !== null && !replaces(record, state.held.record)) return
    state.held = { record, at }
    if (state.suspended !== null && state.suspended <= record.iat) state.suspended = null
  }
}

/** The records of the highest `iat`, one per content. */
function newest(kept: Kept[]): Kept[] {
  const iat = Math.max(...kept.map((k) => k.iat))
  return [...new Map(kept.filter((k) => k.iat === iat).map((k) => [k.digest, k])).values()]
}

/** The one record that holds a whole setting, over all homes. */
function chosen<R extends Signed>(kept: Kept[], now: number, missing: "none" | "unknown"): Found<R> {
  if (kept.length === 0) return { state: missing }
  const top = newest(kept)
  const { iat, at, record } = top[0]
  const doubt = (why: Doubt): Found<R> => ({ state: "doubt", why, iat, among: top.map((k) => k.at) })
  if (iat > now + SKEW_SEC) return doubt("future")
  if (top.length > 1) return doubt("same-second")
  if (record === null) return doubt("unreadable")
  return { state: record.until <= now ? "ended" : "in-force", record: record as R, at }
}

function narrowing(kept: Kept[], now: number): RequestsRecord[] {
  const records = newest(kept.filter((k) => k.iat <= now + SKEW_SEC)).map((k) => k.record)
  return records.includes(null) ? [] : records as RequestsRecord[]
}

function followed({ held, suspended }: FollowState, now: number, missing: "none" | "unknown"): Found<FollowRecord> {
  if (suspended !== null) return { state: "doubt", why: "suspended", iat: suspended }
  if (held === null) return { state: missing }
  return { state: endsFollow(held.record) || held.record.until <= now ? "ended" : "in-force", ...held }
}

function fullHomes(records: Delivered[]): string[] {
  const count = new Map<string, number>()
  for (const { home } of records) count.set(home, (count.get(home) ?? 0) + 1)
  return [...count].filter(([, n]) => n >= SUBJECT_KEEPS).map(([home]) => home)
}

export type PatternRecord = Signed & { home: string; pattern: Pattern; partners: string; reviewers?: "designated" }

/** Per home of the person's, the `pattern` record that counts (RT-6.70 step 8), and the homes whose subject held
 * as many records as the stream keeps. */
export interface OwnPatterns { found: Map<string, Found<PatternRecord>>; full: string[] }

interface PatternState {
  held: { record: PatternRecord; at: number; digest: string } | null
  suspended: number | null
  future: number | null // the highest number of a verified record dated ahead of this clock
  unread: boolean // a record came and there is no key to check it with
}

/** The order of the hosts (`pattern._newer`): by `iat`; of one second `coordinator`, then partners `none`, then no
 * reviewers, then the lower digest. */
function newerPattern(record: PatternRecord, hash: string, held: NonNullable<PatternState["held"]>): boolean {
  const rank = (r: PatternRecord): number[] =>
    [r.iat, Number(r.pattern === "coordinator"), Number(r.partners === "none"), Number(r.reviewers !== "designated")]
  const [a, b] = [rank(record), rank(held.record)]
  const at = a.findIndex((v, i) => v !== b[i])
  return at < 0 ? hash < held.digest : a[at] > b[at]
}

/** One delivery judged for its home's state: nothing where it is no `pattern` of this home by the person. One by a
 * key this list does not hold suspends the home as the hosts do, so no older one counts; one dated ahead of `now`
 * puts the home in doubt, as for the approvals; with an empty key list nothing can be told. */
async function takePattern(state: PatternState, d: Delivered, at: number, me: string, keys: KeysView, now: number): Promise<void> {
  let c: Checked
  try { c = parseEnvelope(d.raw) } catch (e) { ruleOf(e); return }
  const record = c.obj as unknown as PatternRecord
  if (c.kind !== "pattern" || record.home !== d.home) return
  if (keys.keys.length === 0) {
    state.unread = true
    return
  }
  const reason = await broken(async () => {
    await checkSigner(c, me, keys)
    checkSignedTimes(record, now)
  })
  if (reason !== null) {
    refusedPattern(state, reason, record.iat)
    return
  }
  const hash = await digest(c.raw)
  if (state.held !== null && !newerPattern(record, hash, state.held)) return
  state.held = { record, at, digest: hash }
  if (state.suspended !== null && state.suspended <= record.iat) state.suspended = null
}

/** What a refused record says of its home: nothing, or a doubt. */
function refusedPattern(state: PatternState, reason: string, iat: number): void {
  if (reason === "iat-future") state.future = Math.max(iat, state.future ?? 0)
  if (reason === "signer-key" && iat >= (state.held?.record.iat ?? 0)) state.suspended = Math.max(iat, state.suspended ?? 0)
}

function patternState({ held, suspended, future, unread }: PatternState, now: number,
  missing: "none" | "unknown"): Found<PatternRecord> {
  if (future !== null) return { state: "doubt", why: "future", iat: Math.max(future, suspended ?? 0) }
  if (suspended !== null) return { state: "doubt", why: "suspended", iat: suspended }
  if (held === null) return { state: unread ? "unknown" : missing }
  return { state: held.record.until <= now ? "ended" : "in-force", record: held.record, at: held.at }
}

/** The person's `pattern` records out of the same deliveries as `ownSettings`. */
export async function ownPatterns(records: Delivered[], me: string, keys: KeysView, now: number): Promise<OwnPatterns> {
  const states = new Map<string, PatternState>()
  for (const [at, d] of records.entries()) {
    const state = states.get(d.home) ?? { held: null, suspended: null, future: null, unread: false }
    states.set(d.home, state)
    await takePattern(state, d, at, me, keys, now)
  }
  const full = fullHomes(records)
  return { found: new Map([...states].map(([home, s]) => [home, patternState(s, now, full.includes(home) ? "unknown" : "none")])), full }
}

/** A home no record came on has none. */
export const patternOf = (p: OwnPatterns, home: string): Found<PatternRecord> =>
  p.found.get(home) ?? { state: p.full.includes(home) ? "unknown" : "none" }

/** The person's settings out of everything their trust subjects delivered, in the stream's order. `me`: their
 * anchor, in either spelling; `keys`: their own key list; `now`: seconds. The caller knows whether everything came. */
export async function ownSettings(records: Delivered[], me: string, keys: KeysView, now: number): Promise<OwnSettings> {
  const r = new Reading(me, keys, now)
  for (const [at, d] of records.entries()) await r.take(d, at)
  const full = fullHomes(records)
  const missing = full.length > 0 ? "unknown" : "none"
  const requests = r.kept["foreign-requests"]
  return {
    approvals: chosen<ApprovalsRecord>(r.kept["chat-approvals"], now, missing),
    requests: chosen<RequestsRecord>(requests, now, missing),
    narrowing: narrowing(requests, now),
    follow: new Map([...r.follows].map(([home, f]) => [home, followed(f, now, full.includes(home) ? "unknown" : "none")])),
    refused: r.refused, unsigned: r.unsigned, full,
  }
}

/** Which approvals need a signature in `home` by what was found: `all`, the strictest, unless a record is in force. */
export const approvalsAt = (s: OwnSettings, home: string): ApprovalLevel =>
  s.approvals.state === "in-force" ? chatApprovalLevel(s.approvals.record, home) : "all"

/** Whose requests the person's agents in `home` answer, with the persons approved there: `as-today` where no record
 * counts. "Nobody" holds without a term and in doubt; a level this release does not know reads as "approved". */
export function requestsAt(s: OwnSettings, home: string): [ForeignLevel | "as-today", string[]] {
  const nobody = s.narrowing.length > 0 && s.narrowing.every((r) => foreignRequestLevel(r, home)[0] === "nobody")
  if (nobody) return ["nobody", []]
  if (s.requests.state !== "in-force") return ["as-today", []]
  const [level, people] = foreignRequestLevel(s.requests.record, home)
  return [FOREIGN_LEVELS.find((known) => known === level) ?? "approved", people]
}
