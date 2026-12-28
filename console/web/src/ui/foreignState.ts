import type { HomesAnswer, MyAgent } from "../api/types"
import type { SavedForeign } from "../trust/foreignStore"
import { NUMBER_AHEAD_SEC } from "./approvalsState"
import { FOREIGN_LEVELS, normalAnchor, type ForeignLevel } from "../trust/signedobj"

export const FOREIGN_NAMES: Record<ForeignLevel, string> = { nobody: "Nobody", approved: "People I approve", members: "Home members" }

/** What the page preselects where this browser knows no record (ADR-045 point 1, the owner's decision). Not in
 * force until signed. */
export const PRESELECTED: ForeignLevel = "approved"

const statedNumbers = (mine: readonly MyAgent[] | null | undefined): number[] =>
  (mine ?? []).map((a) => a.foreign_requests?.iat ?? 0)

/** The highest number any agent states, 0 for none. */
export const highestStated = (mine: readonly MyAgent[] | null | undefined): number => Math.max(0, ...statedNumbers(mine))

/** The highest of them, or of what was read back (`above`), that the next number goes above: as for signed approvals,
 * one further ahead of this browser's clock than `NUMBER_AHEAD_SEC` drives no number. */
export const statedForeign = (mine: readonly MyAgent[] | null | undefined, now: number, above = 0): number =>
  Math.max(0, ...[above, ...statedNumbers(mine)].filter((iat) => iat <= now + NUMBER_AHEAD_SEC))

/** Whether an agent states a record newer than the one kept here, or any where none is, or one was read back that
 * is (`above`, standing.ts). By the record's number (`iat`), never by a clock. `over`: the number the person chose
 * to start over from. */
export function foreignElsewhere(saved: SavedForeign | null, mine: readonly MyAgent[] | null | undefined, over = 0, above = 0): boolean {
  return Math.max(highestStated(mine), above) > Math.max(saved?.iat ?? 0, over)
}

/** A default, the homes with a level of their own, and the approved persons of each home. */
export interface ForeignSetting { def: ForeignLevel; own: Record<string, ForeignLevel>; people: Record<string, string[]> }

/** What the person picked and has not signed: the default, per home a level or "" ("Default"), and the persons
 * taken back per home. */
export interface ForeignPicks {
  def: ForeignLevel | null
  homes: Record<string, ForeignLevel | "">
  removed: Record<string, string[]>
}
export const NO_FOREIGN_PICKS: ForeignPicks = { def: null, homes: {}, removed: {} }

/** An expired record's setting and people still count here: the next record keeps them. */
export function settingOfRecord(saved: SavedForeign | null): ForeignSetting {
  const entries = saved?.homes ?? []
  const own = new Set(saved?.own ?? entries.filter((e) => e.level !== saved?.default).map((e) => e.home))
  return {
    def: saved?.default ?? PRESELECTED,
    own: Object.fromEntries(entries.filter((e) => own.has(e.home)).map((e) => [e.home, e.level])),
    people: Object.fromEntries(entries.filter((e) => e.people.length > 0).map((e) => [e.home, e.people])),
  }
}

export function applied(base: ForeignSetting, picks: ForeignPicks): ForeignSetting {
  const own = Object.entries({ ...base.own, ...picks.homes }).filter((e): e is [string, ForeignLevel] => e[1] !== "")
  const people = Object.entries(base.people)
    .map(([home, list]): [string, string[]] => [home, list.filter((p) => !picks.removed[home]?.includes(p))])
    .filter(([, list]) => list.length > 0)
  return { def: picks.def ?? base.def, own: Object.fromEntries(own), people: Object.fromEntries(people) }
}

export const foreignLevelIn = (s: ForeignSetting, home: string): ForeignLevel => s.own[home] ?? s.def

/** The record's entries: a home with a level of its own or with approved persons. One that is there for its
 * persons only gets the default's level. */
export function entriesOf(s: ForeignSetting): SavedForeign["homes"] {
  return [...new Set([...Object.keys(s.own), ...Object.keys(s.people)])]
    .map((home) => ({ home, level: foreignLevelIn(s, home), people: s.people[home] ?? [] }))
}

export function changedForeignHomes(a: ForeignSetting, b: ForeignSetting): string[] {
  const names = new Set([a.own, b.own, a.people, b.people].flatMap((m) => Object.keys(m)))
  return [...names].filter((h) => a.own[h] !== b.own[h] || String(a.people[h] ?? []) !== String(b.people[h] ?? []))
}

/** Whether the default of a record is over: past its end only a signed "Nobody" still counts (ADR-045 point 1). */
export const foreignOver = (saved: SavedForeign | null, now: number): boolean =>
  saved !== null && now >= saved.until && (saved.default !== "nobody" || saved.unsigned === true)

/** The record once its end has passed, where it said anything that ended. */
export function endedForeign(saved: SavedForeign | null, now: number): SavedForeign | null {
  if (saved === null || now < saved.until) return null
  return foreignOver(saved, now) || saved.homes.some((h) => h.level !== "nobody") ? saved : null
}

/** What the page shows: the setting picked and whether it waits for a signature. `over`: the record has ended, so
 * picking what it said is a change too. */
export function foreignBox(saved: SavedForeign | null, picks: ForeignPicks, over = false) {
  const base = settingOfRecord(saved)
  const draft = applied(base, picks)
  const touched = picks.def !== null || Object.keys(picks.homes).length > 0 || Object.keys(picks.removed).length > 0
  const changed = draft.def !== base.def || changedForeignHomes(base, draft).length > 0
  return { base, draft, pending: touched && (changed || saved === null || over) }
}

/** The level in force in a home as far as this browser knows: of its own record, where the home took it. An
 * expired record holds only its "Nobody" (ADR-045 point 1), and an unsigned one nothing (RT-6.64). null: not known. */
export function foreignInForce(saved: SavedForeign | null, home: string, now: number): ForeignLevel | null {
  if (saved === null || !saved.took.includes(home)) return null
  const level = foreignLevelIn(settingOfRecord(saved), home)
  const endless = level === "nobody" && !saved.unsigned
  return now < saved.until || endless ? level : null
}

/** In a public home "Home members" is not offered and reads as "People I approve" (ADR-045 point 6). */
export const readLevel = (level: ForeignLevel, open: boolean): ForeignLevel => open && level === "members" ? "approved" : level

export const offeredLevels = (open: boolean): readonly ForeignLevel[] => FOREIGN_LEVELS.filter((l) => !(open && l === "members"))

/** Whether the homes answer says the home is public, the person's own or one they belong to. Only an explicit
 * `true` counts: a login service before 0.133.0 sends none for a member home (#1518). */
export const publicHome = (data: HomesAnswer | null, home: string): boolean =>
  [...(data?.owned ?? []), ...(data?.member ?? [])].some((h) => h.name === home && h.public === true)

/** A person's name by anchor, from the member anchors the login service gives a home's owner; else the anchor. */
export function anchorNames(data: HomesAnswer): (anchor: string) => string {
  const names = new Map(Object.entries(data.member_anchors ?? {})
    .flatMap(([sub, a]) => data.names[sub] === undefined ? [] : [[normalAnchor(a), data.names[sub]] as const]))
  return (anchor) => names.get(anchor) ?? anchor
}

/** Who is approved once `s` is signed, one line per home: the page's homes and any other the record names. */
export function approvedAfter(s: ForeignSetting, homes: readonly string[], open: (home: string) => boolean) {
  return [...new Set([...homes, ...Object.keys(s.own), ...Object.keys(s.people)])]
    .map((home) => ({ home, level: readLevel(foreignLevelIn(s, home), open(home)), people: s.people[home] ?? [] }))
}

/** A home's name, as the records and `GET /v1/homes` give it. */
export type HomeName = string
/** A person in a record: their anchor (on the Asks page shown by name once looked up). */
export type Person = string
/** Whether a home is public (offered no "Home members"). */
export type IsPublic = (home: HomeName) => boolean
/** How two spellings of a person compare. */
export type SamePerson = (p: Person) => Person

/** How a line marks a person or "Home members": "" before and after, "+" new, "−" no longer. */
export type Mark = "" | "+" | "−"
export interface Marked { who: Person; mark: Mark }
/** A home's line, or with `home` null the default's ("Other homes"); `members`: "Home members" there, null: not. */
export interface ApprovalLine { home: HomeName | null; members: Mark | null; people: Marked[] }

interface HomeAfter { people: Person[]; members: boolean }
/** Each home once `s` is signed: the persons approved there (none at "Nobody"), and whether "Home members" holds. */
const approvedIn = (s: ForeignSetting, homes: readonly HomeName[], open: IsPublic): Map<HomeName, HomeAfter> =>
  new Map(approvedAfter(s, homes, open).map((h) => [h.home, { people: h.level === "nobody" ? [] : h.people, members: h.level === "members" }]))

/** The setting before a signature and the one it signs. */
export interface Change { before: ForeignSetting; after: ForeignSetting }
/** The homes to list, which are public, and how persons compare (an anchor's spelling on the Asks page). */
export interface LineHomes { homes: readonly HomeName[]; open: IsPublic; same?: SamePerson }

/** Whether something holds after and before. */
interface Held { after: boolean; before: boolean }
/** "" both, "+" only after, "−" only before, null neither. */
const markOf = ({ after, before }: Held): Mark | null => (after ? (before ? "" : "+") : before ? "−" : null)

/** "Home members" in a home's own line: not where the default alone gives it, which the "Other homes" line says. */
const ownMembers = (home: HomeName, { before, after }: Change, { now, was }: { now?: HomeAfter; was?: HomeAfter }): Mark | null =>
  after.own[home] === undefined && before.own[home] === undefined ? null : markOf({ after: now?.members === true, before: was?.members === true })

/** One home's persons: those approved after, marked "+" where new, then those lost, marked "−". */
function marked({ after, before }: { after: Person[]; before: Person[] }, same: SamePerson): Marked[] {
  const had = new Set(before.map(same)), has = new Set(after.map(same))
  return [
    ...after.map((who): Marked => ({ who, mark: had.has(same(who)) ? "" : "+" })),
    ...before.filter((p) => !has.has(same(p))).map((who): Marked => ({ who, mark: "−" })),
  ]
}

/** The lines before a signature (#1594, ADR-045 point 2: the record replaces the whole list): every home where
 * someone is approved after it or someone is lost, everyone in it, only the changes marked; a home with nobody
 * before or after is left out. */
export function approvalLines(change: Change, { homes, open, same = (p) => p }: LineHomes): ApprovalLine[] {
  const { before, after } = change
  const was = approvedIn(before, homes, open), now = approvedIn(after, homes, open)
  const lines: ApprovalLine[] = [...new Set([...now.keys(), ...was.keys()])].map((home) => ({
    home, members: ownMembers(home, change, { now: now.get(home), was: was.get(home) }),
    people: marked({ after: now.get(home)?.people ?? [], before: was.get(home)?.people ?? [] }, same),
  }))
  // "Home members" as the default for all homes: one line, not one per home
  const others = markOf({ after: after.def === "members", before: before.def === "members" })
  return [...lines, { home: null, members: others, people: [] }].filter((l) => l.people.length > 0 || l.members !== null)
}

/** A home row's cell: what is in force and how it looks, and the level a pick would move it to (null: none). */
export function cellOf(
  f: { saved: SavedForeign | null; base: ForeignSetting; draft: ForeignSetting; pending: boolean; now: number },
  home: string, open: boolean,
): { was: string; look: "" | " home-row__value--own" | " home-row__value--default"; to: string | null; known: boolean } {
  const read = (s: ForeignSetting): ForeignLevel => readLevel(foreignLevelIn(s, home), open)
  const level = foreignInForce(f.saved, home, f.now)
  const to = f.pending && read(f.draft) !== read(f.base) ? FOREIGN_NAMES[read(f.draft)] : null
  if (level === null) return { was: "—", look: "", to, known: false }
  const look = f.base.own[home] === undefined ? " home-row__value--default" : " home-row__value--own"
  return { was: FOREIGN_NAMES[readLevel(level, open)], look, to, known: true }
}

/** The end the box's top shows: the earlier of the two settings' (null: none). Signed approvals count while
 * looser than "All", foreign requests unless all they say is a signed "Nobody", which holds past its end. */
export function earliestEnd(
  approvals: { default: string; homes: { level: string }[]; until: number } | null,
  foreign: SavedForeign | null, now: number,
): number | null {
  const ends = [endOf(approvals, ENDLESS.approvals, now), endOf(foreign, foreign?.unsigned ? NOTHING : ENDLESS.foreign, now)]
    .filter((e): e is number => e !== null)
  return ends.length > 0 ? Math.min(...ends) : null
}

/** The levels that hold without an end. */
const NOTHING: ReadonlySet<string> = new Set()
const ENDLESS = { approvals: new Set(["all"]), foreign: new Set(["nobody"]) }

/** A record's end while it runs and says anything that ends. */
function endOf(
  r: { default: string; homes: { level: string }[]; until: number } | null, endless: ReadonlySet<string>, now: number,
): number | null {
  if (r === null || now >= r.until) return null
  return [r.default, ...r.homes.map((h) => h.level)].some((l) => !endless.has(l)) ? r.until : null
}
