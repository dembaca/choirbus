// The person's own settings, read back from their own trust subjects `<trust>.<home>.<anchor>` (#1595, RT-6.52
// step 10a) and checked here: nothing counts on the word of the console's server. The rules are the hosts'
// (mcp/src/choirbus: pinning.py, approvallevel.py, foreignrecord.py, follow.py, pattern.py, mandate.py), held to them by the shared vectors
// tests/vectors/own-settings.json. What a host knows and a browser does not is listed in the vectors' `about`.
//
// A `follow`, a `pattern` and a `mandate` count only on the subject of the home they name. A `chat-approvals` and a `foreign-requests` hold the
// whole setting and name no home they were sent to, so nothing ties one to its subject but the sender's anchor.
import type { KeysView } from "../api/types"
import { checkSigner, dotted, listUsable, parseEnvelope, type Checked, type Claim } from "./envelope"
import {
  chatApprovalLevel, checkSignedTimes, digest, foreignRequestLevel, FOREIGN_LEVELS, INT_MAX, loads, SignedObjectError, SKEW_SEC,
  unb64u, type ApprovalLevel, type Bytes, type ChatApprovals, type ForeignLevel, type ForeignRequests, type Json, type Kind, type Pattern,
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

export type PatternRecord = Signed & { home: string; pattern: Pattern; partners: "allowed" | "none"; reviewers?: "designated" }
export type MandateRecord = Signed & { home: string; coordinator: string; note: string }

/** Why the newest record cannot be named as the setting, though the person signed one: two of one second, one of the
 * future, one this release cannot read, or one of a single home by a key that is not on the list. No older one counts then. */
export type Doubt = "same-second" | "future" | "unreadable" | "suspended"

/** What the hosts' rule selects. `at`: the record's place in what was delivered. `ended`: past its `until`, or a
 * follow or a mandate that names nobody. `among`: the places of the records a whole setting's doubt is about. `unknown`: none was found, but a subject holds as many records as the stream keeps, so
 * an older one may have been pushed out. */
export type Found<R> =
  | { state: "in-force" | "ended"; record: R; at: number }
  | { state: "doubt"; why: Doubt; iat: number; among?: number[] }
  | { state: "none" | "unknown" }

/** A record that counts for nothing: `reason` is the short word of the rule it breaks. `gone`: when the key it names
 * was removed from the person's list, for a record that names them and such a key. Its signature
 * cannot be checked any more, since the list keeps no public key of a removed one. */
export interface Refused {
  at: number; home: string; kind: Kind | null; iat: number | null; reason: string; gone?: number
  /** Of a record of one home refused as `iat-future`: null where its signature checked, else the rule it breaks. Its
   * time is checked first, as the hosts do, so only this says whether the person signed it. */
  checked?: string | null
}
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
  /** Per home a record came on; it counts in a home the person owns, which the records do not say. */
  pattern: Map<string, Found<PatternRecord>>
  /** Per home a record came on: whose coordinator gives the person's agents there tasks. */
  mandate: Map<string, Found<MandateRecord>>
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
/** The record held for one home and one kind, and the number of a newer one by a key that is not on the list.
 * `unlisted`: the held one is itself by such a key (`JUDGED_LATE`). */
interface Held<R> { record: R; at: number; digest: string; unlisted?: true }
interface HomeState<R> { held: Held<R> | null; suspended: number | null }
type HomeRecord = Signed & { home: string }
export type HomeKind = "follow" | "pattern" | "mandate"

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

/** Whether a follow's record ends the follow: it names nobody. */
export const endsFollow = (r: Pick<FollowRecord, "persons" | "owner">): boolean => r.persons.length === 0 && r.owner !== "any"

/** Of two follows of the same second the one that ends the follow wins, else the one that came first stays. */
const followWins = (next: Held<FollowRecord>): boolean => endsFollow(next.record)

/** Of two patterns of the same second, whatever came first: `coordinator`, then partners `none`, then no reviewers
 * (`pattern._newer`, RT-6.70 step 8), then the lower digest. */
function patternWins(next: Held<PatternRecord>, held: Held<PatternRecord>): boolean {
  const rank = ({ record }: Held<PatternRecord>): number =>
    (record.pattern === "coordinator" ? 4 : 0) + (record.partners === "none" ? 2 : 0) + (record.reviewers !== "designated" ? 1 : 0)
  return rank(next) === rank(held) ? next.digest < held.digest : rank(next) > rank(held)
}

/** Whether a mandate's record ends the mandate: it names no home. */
export const endsMandate = (r: Pick<MandateRecord, "coordinator">): boolean => r.coordinator === ""

/** Of two mandates of the same second the one that ends the mandate wins, else the one that came first stays
 * (`mandate._newer_person`). */
const mandateWins = (next: Held<MandateRecord>): boolean => endsMandate(next.record)

/** The kinds of which a host keeps a record by a key it does not list like any other, and asks for the key only where
 * the record is used (`mandate.offer`): it is chosen among the rest, and nothing holds where it is the newest. Of the
 * others such a record sets the older ones aside. */
const JUDGED_LATE: readonly HomeKind[] = ["mandate"]

/** The kinds whose record names one home, each with its rule for two of the same second. */
const WINS: Record<HomeKind, (next: Held<never>, held: Held<never>) => boolean> = {
  follow: followWins, pattern: patternWins, mandate: mandateWins,
}
const perHome = (kind: Kind): kind is HomeKind => Object.hasOwn(WINS, kind)

const newer = (next: Held<HomeRecord>, held: Held<HomeRecord>, kind: HomeKind): boolean =>
  next.record.iat === held.record.iat ? WINS[kind](next as Held<never>, held as Held<never>) : next.record.iat > held.record.iat

/** Reads the records one after the other, in their order. */
class Reading {
  readonly refused: Refused[] = []
  readonly unsigned: Bare[] = []
  readonly kept: Record<Whole, Kept[]> = { "chat-approvals": [], "foreign-requests": [] }
  readonly homes: Record<HomeKind, Map<string, HomeState<HomeRecord>>> = { follow: new Map(), pattern: new Map(), mandate: new Map() }

  constructor(private readonly me: string, private readonly keys: KeysView, private readonly now: number) {}

  async take(d: Delivered, at: number): Promise<void> {
    for (const states of Object.values(this.homes)) {
      if (!states.has(d.home)) states.set(d.home, { held: null, suspended: null })
    }
    let c: Checked
    try { c = parseEnvelope(d.raw) } catch (e) {
      await this.unparsed(d, at, ruleOf(e))
      return
    }
    if (perHome(c.kind)) await this.oneHome(c, c.kind, d.home, at)
    else if (WHOLE.includes(c.kind)) await this.whole(c, d.home, at)
    else this.refuse(d.home, at, c, "kind") // a key's object: no host takes one from here (ADR-038)
  }

  private refuse(home: string, at: number, c: { kind: Kind; obj: { iat: number } }, reason: string, more: Pick<Refused, "gone" | "checked"> = {}): void {
    this.refused.push({ at, home, kind: c.kind, iat: c.obj.iat, reason, ...more })
  }

  /** Whether the record names the person themselves and a key that is not on their list: `signer-key` says so, and
   * `not-pinned` where the list is usable but no key is left on it. */
  private offList(c: Claim | null, reason: string | null): boolean {
    return reason === "signer-key" || (reason === "not-pinned" && listUsable(this.keys) && c?.obj.signer === dotted(this.me))
  }

  private gone(c: Claim | null, reason: string | null): { gone?: number } {
    const key = this.offList(c, reason) ? this.keys.removed.find((k) => k.credential_id === c?.obj.signer_key) : undefined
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
    if (reason !== null) this.refuse(home, at, c, reason, this.gone(c, reason))
    else this.kept[c.kind as Whole].push({ at, iat: c.obj.iat, digest: await digest(c.raw), record: c.obj as unknown as Signed })
  }

  private async oneHome(c: Checked, kind: HomeKind, home: string, at: number): Promise<void> {
    const record = c.obj as unknown as HomeRecord
    const state = this.homes[kind].get(home) as HomeState<HomeRecord>
    const reason = record.home !== home ? "home" : await broken(async () => {
      checkSignedTimes(record, this.now)
      await checkSigner(c, this.me, this.keys)
    })
    if (reason !== null) {
      const checked = reason === "iat-future" ? { checked: await broken(() => checkSigner(c, this.me, this.keys)) } : {}
      this.refuse(home, at, c, reason, { ...this.gone(c, reason), ...checked })
      if (this.offList(c, reason)) await this.unlisted(state, c, kind, at)
      return
    }
    if (await this.hold(state, c, kind, at) && state.suspended !== null && state.suspended <= record.iat) state.suspended = null
  }

  /** The person's own record by a key this list does not hold: it may be the end of the setting, so no older one counts. */
  private async unlisted(state: HomeState<HomeRecord>, c: Checked, kind: HomeKind, at: number): Promise<void> {
    const { iat } = c.obj
    if (JUDGED_LATE.includes(kind)) await this.hold(state, c, kind, at, { unlisted: true })
    else if (iat >= (state.held?.record.iat ?? 0)) state.suspended = Math.max(iat, state.suspended ?? 0)
  }

  /** Takes the held record's place where this one goes before it; whether it did. */
  private async hold(state: HomeState<HomeRecord>, c: Checked, kind: HomeKind, at: number, by: { unlisted?: true } = {}): Promise<boolean> {
    const next = { record: c.obj as unknown as HomeRecord, at, digest: await digest(c.raw), ...by }
    if (state.held !== null && !newer(next, state.held, kind)) return false
    state.held = next
    return true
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

/** What holds in each home a record came on; `ends`: whether a record of the kind ends its setting itself. */
function byHome<R extends HomeRecord>(states: Map<string, HomeState<HomeRecord>>, now: number, full: string[], ends: (r: R) => boolean): Map<string, Found<R>> {
  const found = ({ held, suspended }: HomeState<R>, home: string): Found<R> => {
    if (suspended !== null) return { state: "doubt", why: "suspended", iat: suspended }
    if (held?.unlisted) return { state: "doubt", why: "suspended", iat: held.record.iat }
    if (held === null) return { state: full.includes(home) ? "unknown" : "none" }
    return { state: ends(held.record) || held.record.until <= now ? "ended" : "in-force", record: held.record, at: held.at }
  }
  return new Map([...states].map(([home, s]) => [home, found(s as HomeState<R>, home)]))
}

function fullHomes(records: Delivered[]): string[] {
  const count = new Map<string, number>()
  for (const { home } of records) count.set(home, (count.get(home) ?? 0) + 1)
  return [...count].filter(([, n]) => n >= SUBJECT_KEEPS).map(([home]) => home)
}

/** Per home of the person's, the `pattern` record that counts (RT-6.70 step 8), and the homes whose subject held
 * as many records as the stream keeps. */
export interface OwnPatterns { found: Map<string, Found<PatternRecord>>; full: string[] }

/** The person's `pattern` records out of the same deliveries as `ownSettings`. */
export async function ownPatterns(records: Delivered[], me: string, keys: KeysView, now: number): Promise<OwnPatterns> {
  return patternsOf(await ownSettings(records, me, keys, now))
}

/** The rule a refused record's signature breaks, as far as it was checked; null where it checked. */
const signatureRule = (r: Refused): string | null | undefined => r.reason === "iat-future" ? r.checked : r.reason

/** The patterns of what `ownSettings` judged, for the switch (RT-6.70 step 8). A record dated ahead of this clock
 * whose signature checked puts its home in doubt, numbered by it, so no older one is signed over it; one whose
 * signature did not check counts for nothing, for the number neither. Where a record came that no key on the list
 * could check (`not-pinned`: a list that cannot be used, or an empty one and a record not by a removed key of the
 * person's) and nothing else holds, nothing can be told: `unknown`, never `none`. A record of the person's by a key
 * not on a usable list, an empty one too, puts its home in doubt already (`suspended`, #1768, `ownSettings`). */
export function patternsOf(own: OwnSettings): OwnPatterns {
  const found = new Map(own.pattern)
  const ahead = new Map<string, number>()
  for (const r of own.refused) {
    if (r.kind !== "pattern") continue
    const rule = signatureRule(r)
    if (r.reason === "iat-future" && rule === null && r.iat !== null) ahead.set(r.home, Math.max(r.iat, ahead.get(r.home) ?? 0))
    else if (rule === "not-pinned" && found.get(r.home)?.state === "none") found.set(r.home, { state: "unknown" })
  }
  for (const [home, iat] of ahead) {
    const was = found.get(home)
    found.set(home, { state: "doubt", why: "future", iat: Math.max(iat, was?.state === "doubt" ? was.iat : 0) })
  }
  return { found, full: own.full }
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
    follow: byHome<FollowRecord>(r.homes.follow, now, full, endsFollow),
    pattern: byHome<PatternRecord>(r.homes.pattern, now, full, () => false),
    mandate: byHome<MandateRecord>(r.homes.mandate, now, full, endsMandate),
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
