import type { MyAgent } from "../api/types"
import type { SavedApprovals } from "../trust/approvalsStore"
import { APPROVAL_LEVELS, type ApprovalLevel } from "../trust/signedobj"

export const LEVEL_NAMES: Record<ApprovalLevel, string> = { all: "All", most: "All but routine", host: "Host only", none: "Off" }

/** What holds by this browser's knowledge at `now` (seconds): its last record while it runs, else nothing ("All"). */
export function holding(saved: SavedApprovals | null, now: number): SavedApprovals | null {
  return saved !== null && now < saved.until ? saved : null
}

/** Whether an agent states a higher number than this browser signed last: a newer record was signed elsewhere,
 * so this browser knows nothing about what holds (point 11). Only ever stricter: the agents' word puts "All"
 * on the page and takes "Renew" away, never anything into what is signed. */
export function newerElsewhere(saved: SavedApprovals | null, mine: readonly MyAgent[] | null | undefined): boolean {
  return saved !== null && (mine ?? []).some((a) => (a.approvals?.iat ?? 0) > saved.iat)
}

/** What a home's row says: each level the person's agents there state, "Host only, All" for two that differ,
 * a dash where none states one. A level whose end has passed by this browser's clock is "All": a presence can
 * be old, and nobody compared it before. */
export function statedText(mine: readonly MyAgent[] | null | undefined, home: string, now: number): string {
  const said = new Set((mine ?? []).flatMap((a) => {
    if (a.home !== home || a.approvals === undefined) return []
    const { level, until } = a.approvals
    return [until !== undefined && now >= until ? "all" as const : level]
  }))
  if (said.size === 0) return "—"
  return [...APPROVAL_LEVELS].reverse().filter((l) => said.has(l)).map((l) => LEVEL_NAMES[l]).join(", ")
}

/** What the person picked on the page and has not signed: the default, and per home a level or "" ("Default"). */
export interface Picks { def: ApprovalLevel | null; homes: Record<string, ApprovalLevel | ""> }
export const NO_PICKS: Picks = { def: null, homes: {} }

/** A default and the homes with a level of their own. */
export interface Setting { def: ApprovalLevel; homes: Record<string, ApprovalLevel> }

export const levelIn = (s: Setting, home: string): ApprovalLevel => s.homes[home] ?? s.def

function settingOf(held: SavedApprovals | null): Setting {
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

const turnsOff = (from: Setting, to: Setting): boolean => (to.def === "none" && from.def !== "none")
  || Object.keys(to.homes).some((h) => to.homes[h] === "none" && levelIn(from, h) !== "none")

/** What the page shows: what holds, the setting picked, whether it waits for a signature and whether signing
 * it asks first. `newer`: a record signed elsewhere, so nothing this browser signed counts as known. Where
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

/** Whether the open home holds the change, so "Sign" and "Discard" stand in its forms and not in the box. */
export function pairInRow(s: ReturnType<typeof boxState>, open: string | null): boolean {
  return s.pending && open !== null && s.draft.def === s.base.def && changedHomes(s.base, s.draft).includes(open)
}
