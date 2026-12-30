// What ends when a passkey is removed (#1768, RT-6.55 step 5): the settings whose record in force it signed, home by
// home, with what the hosts do once the key is off the list. Pure: the reading and the gestures are removalSign.ts.
//
// The hosts' side: a record by a key that is no longer listed counts for nothing. The newest record left at a home that
// says "Nobody" there holds, whoever of the person's keys signed it (`foreignrecord._nobody`). With no key left, no
// approval counts, and a key added later counts for following only (ownerkeys.py). "Without" never names a stricter
// value than a host may apply: signing again before the removal keeps the setting on every host.
import type { HomesAnswer, KeysView, MyAgent, PersonKey } from "../api/types"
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
 * `unsure`: a newer record exists, or cannot be ruled out, that the page cannot judge. */
export interface Part { label: string; rows: HomeChange[]; signs: Again[]; ended?: true; unsure?: true }

export interface RemovalFacts {
  anchor: string; key: PersonKey; keys: KeysView; records: Delivered[]; data: HomesAnswer; mine: MyAgent[] | null; now: number
}
export interface RemovalPlan { parts: Part[]; signs: Again[]; last: boolean }

type RecordOf = { signer_key: string; iat: number; until: number }

interface Judged extends RemovalFacts {
  own: OwnSettings
  last: boolean
  /** Of a home: what its hosts find there without the key. */
  after: Map<string, OwnSettings>
  /** Of a home: the least strict approval level a remaining key's own newest record gives there. */
  loosest: Map<string, ApprovalLevel>
  /** The homes a setting can hold in: the person's own and those they belong to, none retired. */
  live: ReadonlySet<string>
}

const text = (raw: Uint8Array): string => new TextDecoder().decode(raw)

/** The homes whose subject holds the very record at `at`. */
const homesWith = ({ records, live }: Judged, at: number): string[] => {
  const it = text(records[at].raw)
  return [...new Set(records.filter((r) => text(r.raw) === it).map((r) => r.home))].filter((h) => live.has(h)).sort()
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

/** Whether nothing newer than the found record is known, neither of the agents (`stated`), nor kept here, nor by a key
 * removed before. */
function newest(j: Judged, kind: "chat-approvals" | "foreign-requests", found: Found<RecordOf>, stated: readonly number[]): boolean {
  if (found.state === "doubt" || found.state === "unknown") return false
  const gone = highest(endedByRemoval(j.own, kind))
  const known = Math.max(statedTop(stated, NONE_FOUND, j.now), keptNumber(j.anchor, kind, "", j.keys))
  return "record" in found ? Math.max(known, gone) <= found.record.iat : known <= gone
}

const byKey = <R extends RecordOf>(found: Found<R>, j: Judged): { record: R; at: number; runs: boolean } | null =>
  "record" in found && found.record.signer_key === j.key.credential_id
    ? { record: found.record, at: found.at, runs: found.state === "in-force" } : null

const again = (kind: Kind, label: string, homes: string[], record: RecordOf): Again =>
  ({ id: kind === "follow" || kind === "pattern" ? `${kind} ${homes[0]}` : kind, kind, label, homes, record: record as unknown as Again["record"] })

const changes = (rows: HomeChange[]): boolean => rows.some((r) => r.now !== r.without)

/** What approvals need without the key: "All", or what a remaining key's record says less strictly. */
const orLooser = (level: ApprovalLevel): string => level === "all" ? FALLBACK.approvals : `${LEVEL_NAMES[level]} or ${FALLBACK.approvals}`

/** With the last key every approval ends, also where none of the settings was ever signed. */
function approvals(j: Judged): Part {
  const label = DEFAULT_LABEL, found = j.own.approvals
  const sure = newest(j, "chat-approvals", found, approvalNumbers(j.mine))
  const mine = sure ? byKey(found, j) : null
  const holds = mine?.runs ? homesWith(j, mine.at) : []
  const level = (home: string): string => holds.includes(home) ? LEVEL_NAMES[approvalsAt(j.own, home)] : FALLBACK.approvals
  const unsure = sure ? {} : { unsure: true as const }
  if (j.last) {
    const rows = [...j.live].sort().map((home): HomeChange => ({ home, now: sure ? level(home) : UNKNOWN, without: NO_APPROVALS, lost: true }))
    return { label, rows, signs: [], ...unsure }
  }
  const rows = holds.map((home): HomeChange => ({ home, now: level(home), without: orLooser(j.loosest.get(home) ?? "all") }))
  const ends = mine !== null && (changes(rows) || (rows.length > 0 && mine.record.default !== "all"))
  return { label, rows: ends ? rows : [], signs: ends ? [again("chat-approvals", label, holds, mine.record)] : [], ...unsure }
}

/** Past its end a record still holds its "Nobody" (ADR-045 point 1), and that goes with the key. */
function requests(j: Judged): Part {
  const found = j.own.requests
  const sure = newest(j, "foreign-requests", found, foreignNumbers(j.mine))
  const mine = sure ? byKey(found, j) : null
  if (mine === null) return { label: FOREIGN_LABEL, rows: [], signs: [], ...(sure ? {} : { unsure: true }) }
  const holds = homesWith(j, mine.at).filter((h) => mine.runs || requestsAt(j.own, h)[0] === "nobody")
  const rows = holds.map((home): HomeChange => {
    const [level] = requestsAt(j.own, home), left = j.after.get(home)
    return {
      home, now: level === "as-today" ? FALLBACK.requests : FOREIGN_NAMES[readLevel(level, publicHome(j.data, home))],
      without: left !== undefined && requestsAt(left, home)[0] === "nobody" ? FOREIGN_NAMES.nobody : FALLBACK.requests,
    }
  })
  if (!changes(rows)) return { label: FOREIGN_LABEL, rows: [], signs: [] }
  return { label: FOREIGN_LABEL, rows, ...(mine.runs ? { signs: [again("foreign-requests", FOREIGN_LABEL, holds, mine.record)] } : { signs: [], ended: true }) }
}

type HomeKind = "follow" | "pattern"
interface PerHome<R> { kind: HomeKind; label: string; now: string; without: string; found: Map<string, Found<R>>; counts: (home: string, r: R) => boolean }

/** A setting with one record a home; `counts`: whether the record does anything there. */
function perHome<R extends RecordOf>(j: Judged, { kind, label, now, without, found, counts }: PerHome<R>): Part {
  const part: Part = { label, rows: [], signs: [] }
  for (const [home, f] of [...found].sort(([a], [b]) => a.localeCompare(b))) {
    const mine = byKey(f, j)
    if (mine === null || !mine.runs || !j.live.has(home) || !counts(home, mine.record)) continue
    if (keptNumber(j.anchor, kind, home, j.keys) > mine.record.iat) { part.unsure = true; continue }
    part.rows.push({ home, now, without })
    part.signs.push(again(kind, label, [home], mine.record))
  }
  return part
}

/** A follow holds while the person it names owns the home (RT-6.54 step 4). */
const follows = (j: Judged): Part => perHome(j, {
  kind: "follow", label: FOLLOW_LABEL, now: "Coordinator", without: FALLBACK.follow, found: j.own.follow,
  counts: (home, r) => (j.data.member ?? []).some((m) => m.name === home && (r.owner === "any" || m.owner_anchor === undefined || r.persons.includes(m.owner_anchor))),
})

/** Without a record that counts a home has a coordinator, so one that says so loses nothing. */
const patterns = (j: Judged): Part => perHome(j, {
  kind: "pattern", label: "Coordinator", now: AD_HOC, without: FALLBACK.pattern, found: j.own.pattern,
  counts: (home, r) => r.pattern === "ad-hoc" && j.data.owned.some((h) => h.name === home),
})

/** The dialog's sections, in their order: a further kind of signed setting is one more entry. */
const SECTIONS: readonly ((j: Judged) => Part)[] = [approvals, requests, follows, patterns]

/** Per home, what its records say to a host that counts only `left`. */
async function byHome({ keys, records, anchor, now }: RemovalFacts, left: PersonKey[]): Promise<Map<string, OwnSettings>> {
  const view: KeysView = {
    ...keys, keys: left,
    removed: [...keys.removed, ...keys.keys.filter((k) => !left.includes(k)).map((k) => ({ credential_id: k.credential_id, at: now }))],
  }
  const homes = [...new Set(records.map((r) => r.home))]
  return new Map(await Promise.all(homes.map(async (home) =>
    [home, await ownSettings(records.filter((r) => r.home === home), anchor, view, now)] as const)))
}

/** Which of the remaining keys count for approvals differs by host, so each key's own newest record is asked. */
async function loosest(f: RemovalFacts, left: PersonKey[]): Promise<Map<string, ApprovalLevel>> {
  const out = new Map<string, ApprovalLevel>()
  for (const found of await Promise.all(left.map((k) => byHome(f, [k])))) {
    for (const [home, own] of found) {
      const level = approvalsAt(own, home), had = out.get(home) ?? "all"
      out.set(home, APPROVAL_LEVELS.indexOf(level) > APPROVAL_LEVELS.indexOf(had) ? level : had)
    }
  }
  return out
}

/** Everything that removing `key` ends, and what another key can sign once more. Throws where a record cannot be
 * judged. */
export async function planRemoval(f: RemovalFacts): Promise<RemovalPlan> {
  const own = await ownSettings(f.records, f.anchor, f.keys, f.now)
  const left = f.keys.keys.filter((k) => k.credential_id !== f.key.credential_id), last = left.length === 0
  const gone = goneHomes(f.data, f.anchor)
  const j: Judged = { ...f, own, last, after: await byHome(f, left), loosest: await loosest(f, left), live: new Set(approvalHomes(f.data).filter((h) => !gone(h))) }
  const parts = SECTIONS.map((section) => section(j)).filter((p) => p.rows.length > 0 || p.unsure)
  return { parts, last, signs: last ? [] : parts.flatMap((p) => p.signs) }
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
