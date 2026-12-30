// What ends when a passkey is removed (#1768, RT-6.55 step 5): the settings whose record in force it signed, home by
// home, with what the hosts do once the key is off the list. Pure: the reading and the gestures are removalSign.ts.
//
// The hosts' side: each host reads the records of its own home alone. A record by a key that is no longer listed counts
// for nothing. The newest record left at a home that says "Nobody" there holds, whoever of the person's keys signed it
// (`foreignrecord._nobody`). Only a key that counts for approvals signs the first two settings (approvalKeys.ts); with
// none left no approval counts, and a key added later counts for following only (ownerkeys.py). "Without" never names a
// stricter value than a host may apply.
import type { HomesAnswer, KeysView, MyAgent, PersonKey } from "../api/types"
import { approvalKeys } from "../trust/approvalKeys"
import { loadApprovals } from "../trust/approvalsStore"
import { followNumber, loadFollows } from "../trust/followStore"
import { loadForeign } from "../trust/foreignStore"
import { approvalsAt, ownSettings, requestsAt, type Delivered, type Found, type OwnSettings } from "../trust/ownSettings"
import { loadPattern } from "../trust/patternStore"
import { APPROVAL_LEVELS, loads, unb64u, type ApprovalLevel, type Json, type Kind } from "../trust/signedobj"
import { approvalHomes, goneHomes } from "./approvalsSign"
import { approvalNumbers, DEFAULT_LABEL, LEVEL_NAMES } from "./approvalsState"
import { FOREIGN_LABEL, FOREIGN_NAMES, foreignNumbers, publicHome, readLevel, WITHOUT_RECORD } from "./foreignState"
import { endedByRemoval, highest } from "./ownRead"
import { NONE_FOUND, statedTop } from "./standing"
import { FOLLOW_LABEL } from "./TrustFollow"

/** What holds where a setting stopped counting, in the hosts' own terms. */
export const FALLBACK = { approvals: LEVEL_NAMES.all, requests: WITHOUT_RECORD, follow: "Off", pattern: "Coordinator" } as const
export const NO_APPROVALS = "No approvals, even with a new passkey"
const AD_HOC = "No coordinator", UNKNOWN = "—"

/** One home of a setting, before and after. `lost`: nothing gives it back. */
export interface HomeChange { home: string; now: string; without: string; lost?: true }
/** A record to be signed once more by another key; `homes`: where it stands. */
export interface Again { id: string; kind: Kind; label: string; homes: string[]; record: Record<string, Json> & { iat: number; until: number } }
/** What one kind of setting loses. `ended`: what still holds of a record past its end, which is not signed again.
 * `unsure`: a newer record exists, or cannot be ruled out, that the page cannot judge. `noKey`: no other key could sign it. */
export interface Part { label: string; rows: HomeChange[]; signs: Again[]; ended?: true; unsure?: true; noKey?: true }

export interface RemovalFacts {
  anchor: string; key: PersonKey; keys: KeysView; records: Delivered[]; data: HomesAnswer; mine: MyAgent[] | null; now: number
}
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
    default: return 0
  }
}

type Whole = "chat-approvals" | "foreign-requests"
type Kinds = Whole | HomeKind
type HomeKind = "follow" | "pattern"

/** The highest number known of a setting: of the found record, of one by a key removed before, and of `others`.
 * Infinite where the found one cannot be judged. */
const topOf = (own: OwnSettings, kind: Kinds, found: Found<RecordOf>, others: readonly number[]): number =>
  found.state === "doubt" || found.state === "unknown" ? Infinity
    : Math.max("record" in found ? found.record.iat : 0, highest(endedByRemoval(own, kind)), ...others)

/** Whether nothing newer than the found record is known. */
const newest = (own: OwnSettings, kind: Kinds, found: Found<RecordOf>, others: readonly number[]): boolean =>
  topOf(own, kind, found, others) <= ("record" in found ? found.record.iat : highest(endedByRemoval(own, kind)))

/** What else says how new a whole setting is: the agents, and the copy kept here. `home`: only what is about that home. */
function others(j: Judged, kind: Whole, home?: string): number[] {
  const approvals = kind === "chat-approvals"
  const mine = home === undefined ? j.mine : (j.mine ?? []).filter((a) => a.home === home)
  const copy = approvals ? loadApprovals(j.anchor) : loadForeign(j.anchor)
  const here = home === undefined || copy?.took.includes(home)
  return [statedTop(approvals ? approvalNumbers(mine) : foreignNumbers(mine), NONE_FOUND, j.now), here ? copyNumber(copy, j.keys) : 0]
}

const byKey = <R extends RecordOf>(found: Found<R>, j: Judged): { record: R; runs: boolean } | null =>
  "record" in found && found.record.signer_key === j.key.credential_id
    ? { record: found.record, runs: found.state === "in-force" } : null

const idOf = (kind: Kind, home: string): string => kind === "follow" || kind === "pattern" ? `${kind} ${home}` : kind
const again = (kind: Kind, label: string, homes: string[], record: RecordOf): Again =>
  ({ id: idOf(kind, homes[0]), kind, label, homes, record: record as unknown as Again["record"] })

const changes = (rows: HomeChange[]): boolean => rows.some((r) => r.now !== r.without)

/** The part of a whole setting whose `rows` end. Signed again is the person's newest record, whoever of their keys signed
 * it, and it goes to every home: one that lagged behind gets it too. */
function whole(j: Judged, kind: Whole, label: string, rows: HomeChange[], unsure: boolean): Part {
  const found: Found<RecordOf> = kind === "chat-approvals" ? j.own.approvals : j.own.requests, more = others(j, kind)
  j.top.set(kind, topOf(j.own, kind, found, more))
  const sure = newest(j.own, kind, found, more)
  const part: Part = { label, rows, signs: [], ...(unsure || (rows.length > 0 && !sure) ? { unsure: true } : {}) }
  if (rows.length === 0 || j.last) return part
  if (j.lost) return { ...part, noKey: true }
  if (!sure || !("record" in found)) return part
  if (found.state === "ended") return { ...part, ended: true }
  return { ...part, signs: [again(kind, label, rows.map((r) => r.home), found.record)] }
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
  return whole(j, kind, DEFAULT_LABEL, j.lost || changes(rows) || narrows ? rows : [], unsure)
}

/** Past its end a record still holds its "Nobody" (ADR-045 point 1), and that goes with the key. */
function requests(j: Judged): Part {
  const kind = "foreign-requests", rows: HomeChange[] = []
  const left = { every: FOREIGN_NAMES.nobody, some: `${FOREIGN_NAMES.nobody} or ${FALLBACK.requests}`, none: FALLBACK.requests }
  let unsure = false
  for (const home of j.live) {
    const own = j.at(home), sure = newest(own, kind, own.requests, others(j, kind, home)), mine = byKey(own.requests, j)
    const [level] = requestsAt(own, home)
    unsure ||= !sure
    if (!sure || mine === null || !(mine.runs || level === "nobody")) continue
    const now = level === "as-today" ? FALLBACK.requests : FOREIGN_NAMES[readLevel(level, publicHome(j.data, home))]
    rows.push({ home, now, without: left[j.nobody(home)] })
  }
  return whole(j, kind, FOREIGN_LABEL, changes(rows) ? rows : [], unsure)
}

interface PerHome<R> {
  kind: HomeKind; label: string; now: string; without: string; found: Map<string, Found<R>>
  /** Whether the kind can hold in the home at all, and whether the record does anything there. */
  holds: (home: string) => boolean
  counts: (home: string, r: R) => boolean
  /** Whether the copy kept here says that something holds there now. */
  kept: (home: string) => boolean
}

/** A setting with one record a home. One that only this browser knows, or that a full subject may have pushed out, is
 * said to be unsure. */
function perHome<R extends RecordOf>(j: Judged, { kind, label, now, without, found, holds, counts, kept }: PerHome<R>): Part {
  const part: Part = { label, rows: [], signs: [] }
  for (const home of j.live.filter(holds)) {
    const f: Found<R> = found.get(home) ?? { state: "none" }, copy = keptNumber(j.anchor, kind, home, j.keys), id = idOf(kind, home)
    j.top.set(id, topOf(j.at(home), kind, f, [copy]))
    if (!("record" in f)) {
      if (f.state === "unknown" || (kept(home) && copy > (f.state === "doubt" ? f.iat : 0))) part.unsure = true
      continue
    }
    const mine = byKey(f, j)
    if (copy > f.record.iat) { part.unsure = true; continue }
    if (mine === null || !mine.runs || !counts(home, mine.record)) continue
    part.rows.push({ home, now, without })
    if (!j.last) part.signs.push(again(kind, label, [home], mine.record))
  }
  return part
}

/** A follow holds while the person it names owns the home (RT-6.54 step 4). */
const follows = (j: Judged): Part => perHome(j, {
  kind: "follow", label: FOLLOW_LABEL, now: "Coordinator", without: FALLBACK.follow, found: j.own.follow,
  holds: (home) => (j.data.member ?? []).some((m) => m.name === home),
  counts: (home, r) => (j.data.member ?? []).some((m) => m.name === home && (r.owner === "any" || m.owner_anchor === undefined || r.persons.includes(m.owner_anchor))),
  kept: (home) => { const s = loadFollows(j.anchor)[home]; return s?.on && !s.unsigned && s.until > j.now },
})

/** Without a record that counts a home has a coordinator, so one that says so loses nothing. */
const patterns = (j: Judged): Part => perHome(j, {
  kind: "pattern", label: "Coordinator", now: AD_HOC, without: FALLBACK.pattern, found: j.own.pattern,
  holds: (home) => j.data.owned.some((h) => h.name === home), counts: (_home, r) => r.pattern === "ad-hoc",
  kept: (home) => { const s = loadPattern(j.anchor, home); return s?.pattern === "ad-hoc" && s.until > j.now },
})

/** The dialog's sections, in their order: a further kind of signed setting is one more entry. */
const SECTIONS: readonly ((j: Judged) => Part)[] = [approvals, requests, follows, patterns]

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

const nobodyOf = (each: ByHome[]) => (home: string): "every" | "some" | "none" => {
  const n = each.filter((at) => requestsAt(at(home), home)[0] === "nobody").length
  if (n === 0) return "none"
  return n === each.length ? "every" : "some"
}

/** The keys that are left without `key`, and those of them that count for approvals. */
export function leftWithout(keys: KeysView, key: Pick<PersonKey, "credential_id">): { left: PersonKey[]; able: PersonKey[] } {
  const others = (of: PersonKey[]): PersonKey[] => of.filter((k) => k.credential_id !== key.credential_id)
  return { left: others(keys.keys), able: others(approvalKeys(keys)) }
}

/** Everything that removing `key` ends, and what another key can sign once more. Throws where a record cannot be
 * judged. */
export async function planRemoval(f: RemovalFacts): Promise<RemovalPlan> {
  const { left, able } = leftWithout(f.keys, f.key), gone = goneHomes(f.data, f.anchor)
  const live = approvalHomes(f.data).filter((h) => !gone(h)).sort()
  const [own, at, ...each] = await Promise.all([
    ownSettings(f.records, f.anchor, f.keys, f.now), byHome(f, live, f.keys.keys), ...left.map((k) => byHome(f, live, [k]))])
  const j: Judged = {
    ...f, own, at, live, last: left.length === 0, lost: able.length === 0, top: new Map(),
    loosest: loosestOf(each), nobody: nobodyOf(each.filter((_, i) => able.includes(left[i]))),
  }
  const parts = SECTIONS.map((section) => section(j)).filter((p) => p.rows.length > 0 || p.unsure)
  return { parts, last: j.last, lost: j.lost, signs: parts.flatMap((p) => p.signs), top: j.top }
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
