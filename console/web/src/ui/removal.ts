// What ends when a passkey is removed (#1768, RT-6.55 step 5): the settings whose record in force it signed, home by
// home, with what the hosts do once the key is off the list. Pure: the reading and the gestures are removalSign.ts.
//
// The hosts' side: each host reads the records of its own home alone. A record by a key that is no longer listed counts
// for nothing. The newest record left at a home that says "Nobody" there holds, whoever of the person's keys signed it
// (`foreignrecord._nobody`). Only a key that counts for approvals signs the first two settings (approvalKeys.ts); with
// none left no approval counts, and a key added later counts for following only (ownerkeys.py). "Without" never names a
// stricter value than a host may apply.
import type { HomesAnswer, KeysView, PersonKey } from "../api/types"
import { approvalKeys } from "../trust/approvalKeys"
import { loadApprovals } from "../trust/approvalsStore"
import { followNumber, loadFollows } from "../trust/followStore"
import { loadForeign } from "../trust/foreignStore"
import { approvalsAt, ownSettings, requestsAt, type ApprovalsRecord, type Delivered, type Found, type HomeKind, type MandateRecord, type OwnSettings, type PatternRecord, type RequestsRecord } from "../trust/ownSettings"
import { endNotedAt, loadMandate } from "../trust/mandateStore"
import { loadPattern } from "../trust/patternStore"
import { APPROVAL_LEVELS, chatApprovalLevel, foreignRequestLevel, loads, unb64u, type ApprovalLevel, type Json, type Kind } from "../trust/signedobj"
import { approvalHomes, goneHomes } from "./approvalsSign"
import { approvalNumbers, DEFAULT_LABEL, LEVEL_NAMES, NUMBER_AHEAD_SEC } from "./approvalsState"
import { FOREIGN_LABEL, FOREIGN_NAMES, foreignNumbers, publicHome, readLevel, WITHOUT_RECORD } from "./foreignState"
import { endedByRemoval, highest, listRead } from "./ownRead"
import { NONE_FOUND, statedTop } from "./standing"
import { FOLLOW_LABEL } from "./TrustFollow"
import { agentIn, maySave, waitsIn, type Mine } from "./useMyAgents"

/** What holds where a setting stopped counting, in the hosts' own terms. */
export const FALLBACK = { approvals: LEVEL_NAMES.all, requests: WITHOUT_RECORD, follow: "Off", pattern: "Coordinator", mandate: "This home's coordinator" } as const
export const NO_APPROVALS = "No approvals, even with a new passkey"
const AD_HOC = "No coordinator", REVIEWERS = "Designated Reviewers", NO_REVIEWERS = "No designated reviewers", UNKNOWN = "—"

/** One home of a setting, before and after. `lost`: nothing gives it back. */
export interface HomeChange { home: string; now: string; without: string; lost?: true }
/** A record to be signed once more by another key; `homes`: where it stands. */
export interface Again { id: string; kind: Kind; label: string; homes: string[]; record: Record<string, Json> & { iat: number; until: number } }
/** Why the bus takes no record for a home from this person: the home is halted, or no agent of theirs runs there (and,
 * for the two whole settings, the login may not write it without one). */
export type Bar = "halted" | "agent"
/** Why a home gets no new signature. `ended`: the person ended the setting there. */
type Why = Bar | "ended"
/** What one kind of setting loses; `label` may be another kind's too. `sets`: the homes where signing it again brings another value (`without`) than
 * holds there now, the same one with other people included. `ended`: what still holds of a record past its end, which is not signed again.
 * `unsure`: a newer record exists, or cannot be ruled out, that the page cannot judge. `unsureIn`: the homes that is so in, where the setting has one record a home.
 * `noKey`: no other key could sign it.
 * `held`: the homes that a new signature would not reach, or shall not. `nowhere`: a whole setting that would reach none, so it is not signed. */
export interface Part { kind: Kind; label: string; rows: HomeChange[]; signs: Again[]; sets?: HomeChange[]; ended?: true; unsure?: true; unsureIn?: string[]; noKey?: true; held?: { home: string; why: Why }[]; nowhere?: Bar }

export interface RemovalFacts {
  anchor: string; key: PersonKey; keys: KeysView; records: Delivered[]; data: HomesAnswer; mine: Mine; now: number
  /** By an `Again`'s id the number this dialog sent: its copy kept here says nothing new, though it may not have come back. */
  sent?: Sent
}
export type Sent = ReadonlyMap<string, number>
/** `last`: no other key is listed. `lost`: none is left that counts for approvals. `top`: by an `Again`'s id the highest
 * number known of that setting, infinite where that cannot be told. */
export interface RemovalPlan { parts: Part[]; signs: Again[]; last: boolean; lost: boolean; top: ReadonlyMap<string, number> }

type RecordOf = { signer_key: string; iat: number; until: number }

interface Judged extends RemovalFacts {
  own: OwnSettings
  last: boolean
  lost: boolean
  /** Of a home: what its hosts find there now. */
  at: (home: string) => OwnSettings
  /** Of a home: the least strict approval level a remaining key's own newest record gives there. */
  loosest: (home: string) => ApprovalLevel
  /** Of a home: how many of the remaining keys that count for approvals have "Nobody" as their own newest word there. */
  nobody: (home: string) => "every" | "some" | "none"
  /** The homes a setting can hold in: the person's own and those they belong to, none retired. */
  live: string[]
  top: Map<string, number>
}

/** The number of this browser's own copy, where a listed key signed it; one without a signature is none. */
function copyNumber(copy: { envelope: string; iat: number; unsigned?: true } | null, keys: KeysView): number {
  if (copy === null || copy.unsigned) return 0
  try {
    const { signer_key } = loads(unb64u((loads(new TextEncoder().encode(copy.envelope)) as { object: string }).object)) as { signer_key: string }
    return keys.keys.some((k) => k.credential_id === signer_key) ? copy.iat : 0
  } catch { return 0 }
}

/** The highest number this browser keeps for a setting: its own signature may be newer than what came back. */
export function keptNumber(anchor: string, kind: Kind, home: string, keys: KeysView): number {
  switch (kind) {
    case "chat-approvals": return copyNumber(loadApprovals(anchor), keys)
    case "foreign-requests": return copyNumber(loadForeign(anchor), keys)
    case "follow": return followNumber(loadFollows(anchor)[home])
    case "pattern": return loadPattern(anchor, home)?.iat ?? 0
    case "mandate": return loadMandate(anchor, home)?.iat ?? 0
    default: return 0
  }
}

/** Whether the home is halted: no agent logs in there, and nobody may send for it (`Persons.TrustHomes`). */
export const isHalted = (data: HomesAnswer, home: string): boolean =>
  data.owned.some((h) => h.name === home && h.halt !== undefined) || (data.member ?? []).some((m) => m.name === home && m.state === "halted")

type Whole = "chat-approvals" | "foreign-requests"
type Kinds = Whole | HomeKind
const isWhole = (kind: Kind): kind is Whole => kind === "chat-approvals" || kind === "foreign-requests"

/** Whether a record of `kind` waits in `home` though no agent of the person's runs there (#1902): only the two whole
 * settings, and only where the login service gives the login the right without an agent (`waitsIn`). */
export const waitsThere = ({ mine, now }: Pick<RemovalFacts, "mine" | "now">, kind: Kind, home: string): boolean =>
  isWhole(kind) && waitsIn(mine, home, now * 1000) === true

/** Whether a record of a whole setting may get into `home`, as far as the page knows: not where no agent of the person's
 * runs and the login may not write without one. A home without an agent whose trust state is not read may take it:
 * nothing says that the publish is refused, so it is sent there and a refusal counts (`removalSign.targetsOfReading`). */
export const mayTake = (mine: Mine, home: string, now = Date.now()): boolean =>
  agentIn(mine, home, now) !== false || waitsIn(mine, home, now) !== false

/** By the rule of the page's Save buttons (`maySave`, for the two whole settings `mayWait`); null where a record may
 * go, and where that cannot be told. Where only the login's right is still to come an agent of the person's runs, whose
 * host would lose the setting, or the record waits there for one: it is signed, and a refusal stops the removal. */
function barOf(f: Pick<RemovalFacts, "data" | "mine" | "now">, home: string, kind: Kind): Bar | null {
  const { data, mine, now } = f
  if (isHalted(data, home)) return "halted"
  if (waitsThere(f, kind, home)) return null
  return maySave(mine, home, now * 1000) === false && agentIn(mine, home, now * 1000) === false ? "agent" : null
}

/** The highest number known of a setting: of the found record, of one by a key removed before, and of `others`.
 * Infinite where the found one cannot be judged. */
const topOf = (own: OwnSettings, kind: Kinds, found: Found<RecordOf>, others: readonly number[]): number =>
  found.state === "doubt" || found.state === "unknown" ? Infinity
    : Math.max("record" in found ? found.record.iat : 0, highest(endedByRemoval(own, kind)), ...others)

/** Whether nothing newer than the found record is known. */
const newest = (own: OwnSettings, kind: Kinds, found: Found<RecordOf>, others: readonly number[]): boolean =>
  topOf(own, kind, found, others) <= ("record" in found ? found.record.iat : highest(endedByRemoval(own, kind)))

/** A kept copy's number, or one an agent states, 0 where this dialog sent it. */
const unsent = (j: Judged, id: string, iat: number): number => j.sent?.get(id) === iat ? 0 : iat

/** What else says how new a whole setting is: the agents, and the copy kept here. `home`: only what is about that home. */
function others(j: Judged, kind: Whole, home?: string): number[] {
  const approvals = kind === "chat-approvals"
  const mine = home === undefined ? j.mine.agents : (j.mine.agents ?? []).filter((a) => a.home === home)
  const copy = approvals ? loadApprovals(j.anchor) : loadForeign(j.anchor)
  const here = home === undefined || copy?.took.includes(home)
  const stated = (approvals ? approvalNumbers(mine) : foreignNumbers(mine)).map((iat) => unsent(j, kind, iat))
  return [statedTop(stated, NONE_FOUND, j.now), here ? unsent(j, kind, copyNumber(copy, j.keys)) : 0]
}

const byKey = <R extends RecordOf>(found: Found<R>, j: Judged): { record: R; runs: boolean } | null =>
  "record" in found && found.record.signer_key === j.key.credential_id
    ? { record: found.record, runs: found.state === "in-force" } : null

const idOf = (kind: Kind, home: string): string => kind === "chat-approvals" || kind === "foreign-requests" ? kind : `${kind} ${home}`
const again = (kind: Kind, label: string, homes: string[], record: RecordOf): Again =>
  ({ id: idOf(kind, homes[0]), kind, label, homes, record: record as unknown as Again["record"] })

const changes = (rows: HomeChange[]): boolean => rows.some((r) => r.now !== r.without)

/** A setting's value in a home: what is shown of it, and with whom it stands for. */
interface Value { name: string; people?: string[] }
interface Values { now: (home: string) => Value; by: (home: string, record: RecordOf) => Value }

/** The homes with a host of the person's, with a record, or where one waits for an agent or may (#1902, `mayTake`),
 * where `record` brings another value than holds now. None that it does not reach. */
function setsOf(j: Judged, kind: Whole, record: RecordOf, { now, by }: Values): HomeChange[] {
  return j.live.flatMap((home): HomeChange[] => {
    const own = j.at(home), found: Found<RecordOf> = kind === "chat-approvals" ? own.approvals : own.requests
    if (barOf(j, home, kind) !== null) return []
    if (found.state === "none" && !mayTake(j.mine, home, j.now * 1000)) return []
    const was = now(home), next = by(home, record), known = newest(own, kind, found, others(j, kind, home))
    if (known && was.name === next.name && was.people?.join() === next.people?.join()) return []
    return [{ home, now: known ? was.name : UNKNOWN, without: next.name }]
  })
}

/** Why no home takes a whole setting, undefined where one may. "halted" only where an agent of the person's surely
 * runs in a halted home: a list that is not read names no home of their agents. */
function nowhereOf(j: Judged, kind: Whole): Bar | undefined {
  const bars = j.live.map((home) => barOf(j, home, kind))
  if (bars.includes(null)) return undefined
  return j.live.some((home) => isHalted(j.data, home) && agentIn(j.mine, home, j.now * 1000) === true) ? "halted" : "agent"
}

/** The part of a whole setting whose `rows` end. Signed again is the person's newest record, whoever of their keys signed
 * it, and it goes to every home: one that lagged behind gets it too, which `sets` says. */
function whole(j: Judged, kind: Whole, label: string, rows: HomeChange[], unsure: boolean, values: Values): Part {
  const found: Found<RecordOf> = kind === "chat-approvals" ? j.own.approvals : j.own.requests, more = others(j, kind)
  j.top.set(kind, topOf(j.own, kind, found, more))
  const sure = newest(j.own, kind, found, more)
  const part: Part = { kind, label, rows, signs: [], ...(unsure || (rows.length > 0 && !sure) ? { unsure: true } : {}) }
  if (rows.length === 0 || j.last) return part
  if (j.lost) return { ...part, noKey: true }
  if (!sure || !("record" in found)) return part
  if (found.state === "ended") return { ...part, ended: true }
  const nowhere = nowhereOf(j, kind)
  if (nowhere !== undefined) return { ...part, nowhere }
  const held = rows.flatMap(({ home }) => { const why = barOf(j, home, kind); return why === null ? [] : [{ home, why }] })
  if (held.length > 0) part.held = held
  const sets = setsOf(j, kind, found.record, values)
  return { ...part, signs: [again(kind, label, rows.map((r) => r.home), found.record)], ...(sets.length > 0 ? { sets } : {}) }
}

/** What approvals need without the key: "All", or what a remaining key's record says less strictly. */
const orLooser = (level: ApprovalLevel): string => level === "all" ? FALLBACK.approvals : `${LEVEL_NAMES[level]} or ${FALLBACK.approvals}`

/** With the last key that counts for them every approval ends, also where none of the settings was ever signed. */
function approvals(j: Judged): Part {
  const kind = "chat-approvals", rows: HomeChange[] = []
  let unsure = false, narrows = false
  for (const home of j.live) {
    const own = j.at(home), sure = newest(own, kind, own.approvals, others(j, kind, home)), mine = byKey(own.approvals, j)
    const now = LEVEL_NAMES[approvalsAt(own, home)]
    unsure ||= !sure
    if (j.lost) rows.push({ home, now: sure ? now : UNKNOWN, without: NO_APPROVALS, lost: true })
    else if (sure && mine?.runs) {
      rows.push({ home, now, without: orLooser(j.loosest(home)) })
      narrows ||= mine.record.default !== "all"
    }
  }
  return whole(j, kind, DEFAULT_LABEL, j.lost || changes(rows) || narrows ? rows : [], unsure, {
    now: (home) => ({ name: LEVEL_NAMES[approvalsAt(j.at(home), home)] }),
    by: (home, r) => ({ name: LEVEL_NAMES[chatApprovalLevel(r as ApprovalsRecord, home)] }),
  })
}

/** Past its end a record still holds its "Nobody" (ADR-045 point 1), and that goes with the key. */
function requests(j: Judged): Part {
  const kind = "foreign-requests", rows: HomeChange[] = []
  const left = { every: FOREIGN_NAMES.nobody, some: `${FOREIGN_NAMES.nobody} or ${FALLBACK.requests}`, none: FALLBACK.requests }
  const value = (home: string, [level, people]: ReturnType<typeof requestsAt>): Value =>
    level === "as-today" ? { name: FALLBACK.requests } : { name: FOREIGN_NAMES[readLevel(level, publicHome(j.data, home))], people: [...people].sort() }
  let unsure = false
  for (const home of j.live) {
    const own = j.at(home), sure = newest(own, kind, own.requests, others(j, kind, home)), mine = byKey(own.requests, j)
    unsure ||= !sure
    if (!sure || mine === null || !(mine.runs || requestsAt(own, home)[0] === "nobody")) continue
    rows.push({ home, now: value(home, requestsAt(own, home)).name, without: left[j.nobody(home)] })
  }
  return whole(j, kind, FOREIGN_LABEL, changes(rows) ? rows : [], unsure, {
    now: (home) => value(home, requestsAt(j.at(home), home)),
    by: (home, r) => value(home, foreignRequestLevel(r as RequestsRecord, home) as ReturnType<typeof requestsAt>),
  })
}

interface PerHome<R> {
  kind: HomeKind; label: string; now: (r: R) => string; without: (r: R) => string; found: Map<string, Found<R>>
  /** Whether the kind can hold in the home at all, and whether the record does anything there. */
  holds: (home: string) => boolean
  counts: (home: string, r: R) => boolean
  /** Whether the copy kept here says that something holds there now. */
  kept: (home: string) => boolean
  /** Whether the person ended it there already. */
  ended?: (home: string, r: R) => boolean
}

/** Whether something may hold though no record counts: a full subject may have pushed it out, or this browser's `copy` is newer. */
const mayHold = (f: Exclude<Found<RecordOf>, { record: RecordOf }>, copy: number): boolean =>
  f.state === "unknown" || copy > (f.state === "doubt" ? f.iat : 0)

/** A setting with one record a home. One that only this browser knows, or that a full subject may have pushed out, is
 * said to be unsure. A home that takes no record is not signed and does not stop the removal: the dialog says so before
 * the click. */
function perHome<R extends RecordOf>(j: Judged, { kind, label, now, without, found, holds, counts, kept, ended = () => false }: PerHome<R>): Part {
  const whyNot = (home: string, r: R): Why | null => ended(home, r) ? "ended" : barOf(j, home, kind)
  const part: Part = { kind, label, rows: [], signs: [] }
  const unsure = (home: string): void => { part.unsure = true; part.unsureIn = [...part.unsureIn ?? [], home] }
  for (const home of j.live.filter(holds)) {
    const f: Found<R> = found.get(home) ?? { state: "none" }, id = idOf(kind, home), copy = unsent(j, id, keptNumber(j.anchor, kind, home, j.keys))
    j.top.set(id, topOf(j.at(home), kind, f, [copy]))
    if (!("record" in f)) {
      if (mayHold(f, kept(home) ? copy : 0)) unsure(home)
      continue
    }
    const mine = byKey(f, j)
    if (copy > f.record.iat) { unsure(home); continue }
    if (mine === null || !mine.runs || !counts(home, mine.record)) continue
    part.rows.push({ home, now: now(mine.record), without: without(mine.record) })
    if (j.last) continue
    const why = whyNot(home, mine.record)
    if (why === null) part.signs.push(again(kind, label, [home], mine.record))
    else part.held = [...part.held ?? [], { home, why }]
  }
  return part
}

/** A follow holds while the person it names owns the home (RT-6.54 step 4). */
const follows = (j: Judged): Part => perHome(j, {
  kind: "follow", label: FOLLOW_LABEL, now: () => "Coordinator", without: () => FALLBACK.follow, found: j.own.follow,
  holds: (home) => (j.data.member ?? []).some((m) => m.name === home),
  counts: (home, r) => (j.data.member ?? []).some((m) => m.name === home && (r.owner === "any" || m.owner_anchor === undefined || r.persons.includes(m.owner_anchor))),
  kept: (home) => { const s = loadFollows(j.anchor)[home]; return s?.on && !s.unsigned && s.until > j.now },
})

/** What a pattern record sets that a home without one lacks: "No coordinator", "Designated Reviewers" (RT-6.70 step 8). */
const patternSays = (r: Pick<PatternRecord, "pattern" | "reviewers">): string =>
  [r.pattern === "ad-hoc" ? AD_HOC : "", r.reviewers === "designated" ? REVIEWERS : ""].filter(Boolean).join(", ")

/** What the home has instead of what the record set: a coordinator, no designated reviewers, or both. */
const patternLacks = (r: Pick<PatternRecord, "pattern" | "reviewers">): string =>
  [r.pattern === "ad-hoc" ? FALLBACK.pattern : "", r.reviewers === "designated" ? NO_REVIEWERS : ""].filter(Boolean).join(", ")

/** Without a record that counts a home has a coordinator and no designated reviewers, so one that says so loses
 * nothing. One that is signed again keeps both of its switches as they stand (`signedAgain`). */
const patterns = (j: Judged): Part => perHome<PatternRecord>(j, {
  kind: "pattern", label: "Coordinator", now: patternSays, without: patternLacks, found: j.own.pattern,
  holds: (home) => j.data.owned.some((h) => h.name === home), counts: (_home, r) => patternSays(r) !== "",
  kept: (home) => {
    const s = loadPattern(j.anchor, home)
    return s !== null && (s.pattern === "ad-hoc" || s.reviewers === true) && s.until > j.now
  },
})

const dayOf = (sec: number): string => new Date(sec * 1000).toISOString().slice(0, 10)

/** Whether an end of the home's mandate is noted here whose signed record did not arrive (`noteEnd`): signing a mandate up
 * to that end again would prolong what the person ended. One numbered later was given since, maybe in another browser,
 * whose clock may be ahead. */
export function endStands(anchor: string, home: string, iat: number, now: number): boolean {
  const at = endNotedAt(anchor, home, now)
  return at !== null && iat <= at + NUMBER_AHEAD_SEC
}

/** Whose coordinator gives the person's agents in a home tasks. A host asks for its own person's record alone, whoever
 * owns the home. */
const mandates = (j: Judged): Part => perHome<MandateRecord>(j, {
  kind: "mandate", label: FOLLOW_LABEL, now: (r) => `Coordinator of ${r.coordinator} until ${dayOf(r.until)}`,
  without: () => FALLBACK.mandate, found: j.own.mandate, holds: () => true, counts: () => true,
  kept: (home) => { const s = loadMandate(j.anchor, home); return s !== null && s.coordinator !== "" && s.until > j.now },
  ended: (home, r) => endStands(j.anchor, home, r.iat, j.now),
})

/** The dialog's sections, in their order: a further kind of signed setting is one more entry. */
const SECTIONS: readonly ((j: Judged) => Part)[] = [approvals, requests, follows, mandates, patterns]

type ByHome = (home: string) => OwnSettings

/** Per home, what its records say to a host that counts only `left`. */
async function byHome({ keys, records, anchor, now }: RemovalFacts, homes: string[], left: PersonKey[]): Promise<ByHome> {
  const view: KeysView = {
    ...keys, keys: left,
    removed: [...keys.removed, ...keys.keys.filter((k) => !left.includes(k)).map((k) => ({ credential_id: k.credential_id, at: now }))],
  }
  const read = await Promise.all(homes.map((home) => ownSettings(records.filter((r) => r.home === home), anchor, view, now)))
  return (home) => read[homes.indexOf(home)]
}

/** Which of the remaining keys count differs by host, so each key's own newest record is asked. */
const loosestOf = (each: ByHome[]) => (home: string): ApprovalLevel =>
  APPROVAL_LEVELS[Math.max(0, ...each.map((at) => APPROVAL_LEVELS.indexOf(approvalsAt(at(home), home))))]

/** `every` only where each host counts one of the keys for sure. */
const nobodyOf = (each: ByHome[], sure: boolean) => (home: string): "every" | "some" | "none" => {
  const n = each.filter((at) => requestsAt(at(home), home)[0] === "nobody").length
  if (n === 0) return "none"
  return sure && n === each.length ? "every" : "some"
}

/** The keys that are left without `key`, and those of them that count for approvals: `sure` on every host that knows
 * the person's keys, `able` maybe not on all. */
export function leftWithout(keys: KeysView, key: Pick<PersonKey, "credential_id">): { left: PersonKey[]; sure: PersonKey[]; able: PersonKey[] } {
  const { sure, maybe } = approvalKeys(keys, key.credential_id)
  return { left: keys.keys.filter((k) => k.credential_id !== key.credential_id), sure, able: [...sure, ...maybe] }
}

/** Whether `now` ends or changes something that `shown` did not say. */
export function endsMore(now: RemovalPlan, shown: RemovalPlan): boolean {
  const missing = (rows: HomeChange[] = [], of: HomeChange[] = []): boolean =>
    rows.some((r) => !of.some((o) => o.home === r.home && o.now === r.now && o.without === r.without))
  return now.parts.some((p) => {
    const was = shown.parts.find((o) => o.kind === p.kind)
    return (p.unsure && !was?.unsure) || missing(p.rows, was?.rows) || missing(p.sets, was?.sets)
  })
}

/** Whether a home that still loses its setting gets a new signature in one of the plans only: what the dialog said of it
 * does not hold any more. */
export function reachesOther(now: RemovalPlan, shown: RemovalPlan): boolean {
  const heldIn = (p: Part | undefined, home: string): boolean => p?.nowhere !== undefined || p?.held?.some((h) => h.home === home) === true
  return now.parts.some((p) => {
    const was = shown.parts.find((o) => o.kind === p.kind)
    return p.rows.some(({ home }) => heldIn(p, home) !== heldIn(was, home)) || (p.nowhere === undefined) !== (was?.nowhere === undefined)
  })
}

/** Everything that removing `key` ends, and what another key can sign once more. Throws where a record or the key list
 * cannot be judged. */
export async function planRemoval(f: RemovalFacts): Promise<RemovalPlan> {
  listRead(f.keys)
  const { left, sure, able } = leftWithout(f.keys, f.key), gone = goneHomes(f.data, f.anchor)
  const live = approvalHomes(f.data).filter((h) => !gone(h)).sort()
  const [own, at, ...each] = await Promise.all([
    ownSettings(f.records, f.anchor, f.keys, f.now), byHome(f, live, f.keys.keys), ...left.map((k) => byHome(f, live, [k]))])
  const j: Judged = {
    ...f, own, at, live, last: left.length === 0, lost: able.length === 0, top: new Map(),
    loosest: loosestOf(each), nobody: nobodyOf(each.filter((_, i) => able.includes(left[i])), sure.length > 0),
  }
  const parts = SECTIONS.map((section) => section(j)).filter((p) => p.rows.length > 0 || p.unsure)
  return { parts, last: j.last, lost: j.lost, signs: parts.flatMap((p) => p.signs), top: j.top }
}

/** The rows the dialog shows of a part: the homes where something changes, and those whose value signing would change.
 * All of them where nothing does: what is signed is never without a row. */
export function shownRows({ rows, sets = [] }: Part): HomeChange[] {
  const signed = sets.filter((s) => !rows.some((r) => r.home === s.home)).map(({ home, now }) => ({ home, now, without: now }))
  const all = [...rows, ...signed].sort((a, b) => a.home < b.home ? -1 : 1)
  const some = all.filter((r) => r.now !== r.without || sets.some((s) => s.home === r.home))
  return some.length > 0 ? some : all
}

/** What signing sets, a line per new value. A home that has the value already gets it with other people. */
export function setLines(sets: HomeChange[] = []): { homes: string[]; to: string }[] {
  const by = new Map<string, string[]>()
  for (const { home, now, without } of sets) {
    const to = `“${without}”${now === without ? " (other people)" : ""}`
    by.set(to, [...(by.get(to) ?? []), home])
  }
  return [...by].map(([to, homes]) => ({ homes, to }))
}

/** What the dialog says of the homes that get no new signature, a line per reason. */
export function heldLines({ held = [], nowhere, kind }: Part): string[] {
  if (nowhere !== undefined) return [`${{ agent: "No agent of yours runs in any home", halted: "The homes of your agents are halted" }[nowhere]}: not signed again.`]
  const whole = kind === "chat-approvals" || kind === "foreign-requests"
  return (["ended", "agent", "halted"] as const).flatMap((why) => {
    const homes = held.filter((h) => h.why === why).map((h) => h.home), names = homes.join(", ")
    if (homes.length === 0) return []
    const says = { ended: `You ended it in ${names}`, agent: `No agent of yours runs in ${names}`, halted: `${names} ${homes.length === 1 ? "is" : "are"} halted` }[why]
    return [`${says}: not ${whole ? "sent there" : "signed again"}.`]
  })
}

/** The homes with the same values share a row. */
export function grouped(rows: HomeChange[]): (Omit<HomeChange, "home"> & { homes: string[] })[] {
  const by = new Map<string, Omit<HomeChange, "home"> & { homes: string[] }>()
  for (const { home, ...r } of rows) {
    const row = by.get(`${r.now}\n${r.without}`)
    if (row) row.homes.push(home)
    else by.set(`${r.now}\n${r.without}`, { ...r, homes: [home] })
  }
  return [...by.values()]
}
