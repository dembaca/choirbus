import type { GoalBy, GroupBy, RangeKey, Scope } from "./api/types"

// What the console remembers per person (#283): whether the "At a glance"
// panel is open or folded, the grouping, the folded groups, the scope, the Stats page's
// time range (#284), whether the graph strip beside the list is unfolded (#353) and how tall the
// operator dragged it, and the
// Progress page's grouping, its folded goals, and its folded groups and state sections (#326,
// #785; the scope is the agents list's, one switch for both pages).
// Kept in this browser's localStorage under the operator's name (the login's
// own, so two people on one browser keep their own); storage can be missing
// or throw (a private window, blocked site data): then nothing is remembered
// and the console still works. A stored value that is no longer one of the
// known words is dropped, never trusted.

export interface Prefs {
  /** null: never picked, the window's width decides (folded when narrow). */
  panel: "open" | "folded" | null
  by: GroupBy
  scope: Scope
  /** `<by>:<group key>` to true (folded) or false (open): what the operator
   * picked; a group without an entry follows the scope's default. */
  folded: Record<string, boolean>
  /** The Stats page's time range (#284). */
  range: RangeKey
  /** The graph strip at the right edge of the Agents page (#353): folded at start. */
  graph: "open" | "folded"
  /** The height the operator dragged the unfolded graph to, in px; null: it fills the window
   * down to its bottom (GraphStrip.css). A stored value outside GRAPH_HEIGHT is dropped. */
  graphHeight: number | null
  /** The Progress page's grouping (#326). */
  goalsBy: GoalBy
  /** Goal key (`<home>/<id>`) to true (folded) or false (open), as the operator picked. */
  goalsFolded: Record<string, boolean>
  /** The Progress page's groups and their state sections (#785): Progress.tsx's `foldKey` (the
   * grouping, the group's key and the section, joined by U+001F) to true (folded) or false (open),
   * as the operator picked, at most MAX_FOLDED read back; without an entry a group is open, its
   * Active section open and the others folded. */
  goalSections: Record<string, boolean>
  /** The Asks page's grouping (#800), as the Progress page's. */
  asksBy: GoalBy
  /** The Asks page's folded groups (#800): `<asksBy>` U+001F `<group key>` to true (folded) or
   * false (open); without an entry a group is open. */
  asksFolded: Record<string, boolean>
  /** The Asks page's filter: the open asks (default), the answered ones, or all. */
  asksState: AskState
  /** The Agents page's list (#0134 lab find): "detailed" is the list as it was, one row per
   * agent in four columns; "condensed" is one line per agent. Remembered as `by` is. */
  density: Density
}

export type AskState = "open" | "answered" | "all"
export type Density = "detailed" | "condensed"

export const DEFAULT_PREFS: Prefs = {
  panel: null, by: "home", scope: "mine", folded: {}, range: "7d", graph: "folded",
  graphHeight: null,
  goalsBy: "home", goalsFolded: {}, goalSections: {}, asksBy: "home", asksFolded: {}, asksState: "open",
  density: "detailed",
}

const BYS: readonly string[] = ["home", "repo", "owner", "host", "version", "none"]
const SCOPES: readonly string[] = ["mine", "trusting", "everyone"]
const GOAL_BYS: readonly string[] = ["home", "repo", "owner", "none"]
const RANGE_KEYS: readonly string[] = ["24h", "7d", "30d", "90d", "12m"]
const DENSITIES: readonly string[] = ["condensed", "detailed"]
const MAX_FOLDED = 500
/** The bounds of the graph's dragged height, in px (the strip's CSS minimum is the lower one). */
export const GRAPH_HEIGHT = { min: 240, max: 2400 } as const

/** A graph height as the prefs keep it: a whole number of px within GRAPH_HEIGHT, else null
 * (a stored word, NaN or a window-sized absurdity is dropped, never trusted). */
export function graphHeightOf(v: unknown): number | null {
  if (typeof v !== "number" || !Number.isFinite(v)) return null
  const px = Math.round(v)
  return px >= GRAPH_HEIGHT.min && px <= GRAPH_HEIGHT.max ? px : null
}

const keyOf = (person: string): string => `choirbus.console.${person}`

/** A stored grouping of goals or asks, else home: an unknown word is dropped (#800). */
const goalBy = (v: unknown): GoalBy => (typeof v === "string" && GOAL_BYS.includes(v) ? v as GoalBy : "home")

/** A stored word that is one of `words`, else `dflt`: an unknown word is dropped. */
const wordOf = <T extends string>(v: unknown, words: readonly string[], dflt: T): T =>
  (typeof v === "string" && words.includes(v) ? v as T : dflt)

/** A stored map of folded or unfolded flags: only booleans, at most MAX_FOLDED of them. */
function flagsOf(value: unknown): Record<string, boolean> {
  const out: Record<string, boolean> = {}
  if (typeof value === "object" && value !== null) {
    for (const [k, v] of Object.entries(value).slice(0, MAX_FOLDED)) {
      if (typeof v === "boolean") out[k] = v
    }
  }
  return out
}

/** The stored record as the prefs read it, field by field, each with its default. */
function prefsOf(r: Record<string, unknown>): Prefs {
  return {
    panel: r.panel === "open" || r.panel === "folded" ? r.panel : null,
    by: wordOf<GroupBy>(r.by, BYS, DEFAULT_PREFS.by),
    scope: wordOf<Scope>(r.scope, SCOPES, DEFAULT_PREFS.scope),
    folded: flagsOf(r.folded),
    range: wordOf<RangeKey>(r.range, RANGE_KEYS, DEFAULT_PREFS.range),
    graph: r.graph === "open" ? "open" : "folded",
    graphHeight: graphHeightOf(r.graphHeight),
    goalsBy: goalBy(r.goalsBy),
    goalsFolded: flagsOf(r.goalsFolded),
    goalSections: flagsOf(r.goalSections),
    asksBy: goalBy(r.asksBy),
    asksFolded: flagsOf(r.asksFolded),
    asksState: wordOf<AskState>(r.asksState, ["answered", "all"], "open"),
    density: wordOf<Density>(r.density, DENSITIES, DEFAULT_PREFS.density),
  }
}

/** The remembered choices of `person`, or the defaults. */
export function loadPrefs(person: string | null): Prefs {
  if (!person) return DEFAULT_PREFS
  try {
    const raw: unknown = JSON.parse(window.localStorage.getItem(keyOf(person)) ?? "null")
    if (typeof raw !== "object" || raw === null) return DEFAULT_PREFS
    return prefsOf(raw as Record<string, unknown>)
  } catch {
    return DEFAULT_PREFS
  }
}

export function savePrefs(person: string | null, prefs: Prefs): void {
  if (!person) return
  try {
    window.localStorage.setItem(keyOf(person), JSON.stringify(prefs))
  } catch {
    // a storage that refuses is no error: the choice lasts until the reload
  }
}

/** A channel header's deep link as the prefs read it (nav.ts DeepLink). */
export type Linked = { group: GroupBy; open?: string }

/** The prefs shown with a deep link's choice (RT-6.6 step 7, #541): its grouping, and
 * its group unfolded under it, for this page load only: never stored, since anyone who
 * may edit a channel header can write such a link. `prefs` itself without a link. */
export function linkedPrefs(prefs: Prefs, link: Linked | null): Prefs {
  if (!link) return prefs
  const next: Prefs = { ...prefs, by: link.group }
  if (link.open !== undefined) next.folded = { ...prefs.folded, [`${link.group}:${link.open}`]: false }
  return next
}

/** An operator's pick while a deep link shows (`patch` made from the shown prefs):
 * what is stored, the stored prefs with the pick but never the link's own choice, and
 * what is left of the link. A new grouping ends the link; folding its group is the
 * operator's pick and ends its unfold; its unfold left as it was is not stored. */
export function picked(stored: Prefs, link: Linked | null, patch: Partial<Prefs>):
  { stored: Prefs; link: Linked | null } {
  const next: Prefs = { ...stored, ...patch }
  if (!link) return { stored: next, link }
  if (patch.by !== undefined) return { stored: next, link: null }
  if (patch.folded === undefined || link.open === undefined) return { stored: next, link }
  const key = `${link.group}:${link.open}`
  if (patch.folded[key] !== false) return { stored: next, link: { group: link.group } }
  const folded = { ...patch.folded }
  if (key in stored.folded) folded[key] = stored.folded[key]
  else delete folded[key]
  return { stored: { ...next, folded }, link }
}

/** The group's folded state: the operator's pick, else the scope's default —
 * in "Everyone" the groups start folded, except those that need the operator. */
export function isFolded(prefs: Prefs, key: string, needsYou: boolean): boolean {
  const own = prefs.folded[`${prefs.by}:${key}`]
  return own ?? (prefs.scope === "everyone" && !needsYou)
}
