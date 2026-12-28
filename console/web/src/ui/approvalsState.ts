import type { AgentApprovals, MyAgent } from "../api/types"
import type { SavedApprovals } from "../trust/approvalsStore"
import { APPROVAL_LEVELS, type ApprovalLevel } from "../trust/signedobj"

export const LEVEL_NAMES: Record<ApprovalLevel, string> = { all: "All", most: "All but routine", host: "Host only", none: "Off" }

/** What holds by this browser's knowledge at `now` (seconds): its last record while it runs, else nothing ("All"). */
export function holding(saved: SavedApprovals | null, now: number): SavedApprovals | null {
  return saved !== null && now < saved.until ? saved : null
}

/** The highest number any agent states, 0 for none. One above the record kept here: a newer one was signed
 * elsewhere (point 11). The agents' word only ever locks the setting, it never puts anything into what is signed. */
export const highestApprovals = (mine: readonly MyAgent[] | null | undefined): number =>
  Math.max(0, ...(mine ?? []).map((a) => a.approvals?.iat ?? 0))

/** Whether `iat` is lower than a number an agent states. */
export const newerElsewhere = (saved: { iat: number }, mine: readonly MyAgent[] | null | undefined): boolean =>
  highestApprovals(mine) > saved.iat

/** What a home's row is drawn from. */
export interface RowFacts {
  home: string
  mine?: readonly MyAgent[] | null
  /** What this browser signed and still holds; null too where a newer record was signed elsewhere. */
  held: Pick<SavedApprovals, "iat" | "took"> | null
  base: Setting; now: number
}

type Stated = Pick<AgentApprovals, "level" | "iat">

/** What the person's agents in the home state; one whose presence is stale or states no level is not among them.
 * A level whose end has passed by this browser's clock is "All": a presence can be old, and nobody compared it
 * before. */
const statedIn = ({ mine, home, now }: Pick<RowFacts, "mine" | "home" | "now">): Stated[] =>
  (mine ?? []).flatMap(({ home: at, approvals: a }) => at !== home || a === undefined ? []
    : [{ level: a.until !== undefined && now >= a.until ? "all" : a.level, iat: a.iat }])

/** Each level in `said`, "Host only, All" for two that differ, a dash for none. */
function levelsText(said: readonly Stated[]): string {
  const levels = new Set(said.map((a) => a.level))
  if (levels.size === 0) return "—"
  return [...APPROVAL_LEVELS].reverse().filter((l) => levels.has(l)).map((l) => LEVEL_NAMES[l]).join(", ")
}

/** What the person's agents in `home` state, as a home's row says it. */
export function statedText(mine: readonly MyAgent[] | null | undefined, home: string, now: number): string {
  return levelsText(statedIn({ mine, home, now }))
}

/** The level in force in `home` as far as the console knows: what her agents there state, else what this
 * browser signed and the home has taken; null where neither tells. `own`: the home has a level of its own, by
 * this browser's record; null where this browser does not know (nothing it signed holds there). */
export function levelShown(
  stated: string, home: string, held: { took: string[] } | null, base: Setting,
): { text: string; own: boolean | null } | null {
  const known = held?.took.includes(home) === true
  const own = known ? base.homes[home] !== undefined : null
  if (stated !== "—") return { text: stated, own }
  return known ? { text: LEVEL_NAMES[levelIn(base, home)], own } : null
}

/** The agents in the home that still state an older number than the record this browser signed and the home took;
 * one that knows no number has taken over none. */
function behind(row: RowFacts): Stated[] {
  const { held, home } = row
  if (held === null || !held.took.includes(home)) return []
  return statedIn(row).filter((a) => (a.iat ?? 0) < held.iat)
}

/** A row's level: as `levelShown`, but what was signed as long as an agent there lags behind it (#1567). `still`
 * then says which level such an agent works with; null once none does. */
export function rowLevel(row: RowFacts): { text: string; own: boolean | null; still: string | null } | null {
  const late = behind(row)
  const shown = levelShown(late.length > 0 ? "—" : levelsText(statedIn(row)), row.home, row.held, row.base)
  if (shown === null) return null
  const where = late.length > 1 ? "agents" : "an agent"
  return { ...shown, still: late.length > 0 ? `Still ${levelsText(late)} at ${where} there` : null }
}

/** What the person picked on the page and has not signed: the default, and per home a level or "" ("Default"). */
export interface Picks { def: ApprovalLevel | null; homes: Record<string, ApprovalLevel | ""> }
export const NO_PICKS: Picks = { def: null, homes: {} }

/** A default and the homes with a level of their own. */
export interface Setting { def: ApprovalLevel; homes: Record<string, ApprovalLevel> }

export const levelIn = (s: Setting, home: string): ApprovalLevel => s.homes[home] ?? s.def

export function settingOf(held: Pick<SavedApprovals, "default" | "homes"> | null): Setting {
  return { def: held?.default ?? "all", homes: Object.fromEntries((held?.homes ?? []).map((h) => [h.home, h.level])) }
}

function applied(base: Setting, picks: Picks): Setting {
  const homes = Object.entries({ ...base.homes, ...picks.homes })
    .filter((e): e is [string, ApprovalLevel] => e[1] !== "")
  return { def: picks.def ?? base.def, homes: Object.fromEntries(homes) }
}

/** The homes whose own entry differs between the two. */
const changedHomes = (a: Setting, b: Setting): string[] =>
  [...new Set([...Object.keys(a.homes), ...Object.keys(b.homes)])].filter((h) => a.homes[h] !== b.homes[h])

/** Whether a home, or the default, newly gets "Off". The homes of both settings count: one that loses its own
 * level to "Default" turns off where the default is "Off". */
export function turnsOff(from: Setting, to: Setting): boolean {
  const newly = (a: ApprovalLevel, b: ApprovalLevel): boolean => b === "none" && a !== "none"
  return newly(from.def, to.def)
    || Object.keys({ ...from.homes, ...to.homes }).some((h) => newly(levelIn(from, h), levelIn(to, h)))
}

/** The record kept here once its end has passed, where it said anything that ended ("All" holds without one). */
export function endedOf(saved: SavedApprovals | null, now: number): SavedApprovals | null {
  if (saved === null || now < saved.until) return null
  return [saved.default, ...saved.homes.map((h) => h.level)].some((l) => l !== "all") ? saved : null
}

/** What the page shows: what holds, the setting picked, whether it waits for a signature and whether signing
 * it asks first. `newer`: a record signed elsewhere or not known yet, so nothing this browser signed counts as known. Where
 * nothing holds here, picking what is shown is a change too: it withdraws what another browser signed. */
export function boxState(saved: SavedApprovals | null, picks: Picks, now: number, newer: boolean) {
  const held = newer ? null : holding(saved, now)
  const base = settingOf(held)
  const draft = applied(base, picks)
  const touched = picks.def !== null || Object.keys(picks.homes).length > 0
  const changed = draft.def !== base.def || changedHomes(base, draft).length > 0
  const pending = touched && (changed || held === null)
  return { held, base, draft, pending, asks: pending && turnsOff(base, draft) }
}

/** The home whose forms hold "Sign" and "Discard": the first of the open ones with a change of its own, while
 * the default is unchanged; null for the box. So the pair stands in one place only. */
export function pairHome(s: ReturnType<typeof boxState>, open: readonly (string | null)[]): string | null {
  if (!s.pending || s.draft.def !== s.base.def) return null
  const changed = changedHomes(s.base, s.draft)
  return open.find((h): h is string => h !== null && changed.includes(h)) ?? null
}

/** How far ahead of the browser's clock a number an agent states may be and still be counted past: an agent's
 * word never drives the next number further than that. */
export const NUMBER_AHEAD_SEC = 300

/** The highest number (`iat`) the agents state, or that was read back (`above`), that is not further ahead than
 * that, 0 for none. */
export function statedNumber(mine: readonly MyAgent[] | null | undefined, now: number, above = 0): number {
  return Math.max(0, ...[above, ...(mine ?? []).map((a) => a.approvals?.iat ?? 0)].filter((iat) => iat <= now + NUMBER_AHEAD_SEC))
}
