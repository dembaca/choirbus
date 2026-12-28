// What the page may say of one of the person's two whole settings, "Require Signed Approvals" and "Accept foreign
// requests from" (#1595, RT-6.52 step 1f): from the copy this browser keeps, the numbers the agents state and what was
// read back from the bus. Pure; the reading itself is ownRead.ts.
import type { MyAgent } from "../api/types"

/** What reading a setting back gave. `above`: a kept copy below this number is not the newest (0: nothing says so).
 * `full`: none was found, but a subject holds as many records as the stream keeps, so one may have been pushed out. */
export interface Side { state: "reading" | "unread" | "read"; above: number; full: boolean }

export const READING: Side = { state: "reading", above: 0, full: false }
export const UNREAD: Side = { state: "unread", above: 0, full: false }
/** Everything came, and no record of this setting. */
export const NONE_FOUND: Side = { state: "read", above: 0, full: false }

/** `known`: the kept copy is the newest. `unset`: the person never signed one. `elsewhere`: a newer one exists that
 * this page cannot show, or none can be ruled out. `reading`, `unread`: not known yet, or not to be known.
 * `started`: the person chose "Start over", so what they pick replaces whatever there is. */
export type Standing = "known" | "unset" | "elsewhere" | "reading" | "unread" | "started"

const LOCKED: readonly Standing[] = ["elsewhere", "reading", "unread"]
/** Whether nothing may be picked or signed. */
export const locked = (s: Standing): boolean => LOCKED.includes(s)

export interface Facts {
  /** The copy this browser keeps; one read back with a higher number is kept as well (ownRead.ts). */
  saved: { iat: number } | null
  /** The highest number an agent states, 0 for none. */
  stated: number
  /** The agents' list; undefined until it was read. */
  mine: readonly MyAgent[] | null | undefined
  side: Side
  /** The number the person chose to start over from; null: they did not. */
  over: number | null
}

/** The number a kept copy must reach to be the newest. */
export const newestKnown = ({ stated, side }: Pick<Facts, "stated" | "side">): number => Math.max(stated, side.above)

export function standingOf(f: Facts): Standing {
  if (f.side.state === "reading") return "reading"
  const newest = newestKnown(f)
  if (f.over !== null && newest <= f.over) return newest > (f.saved?.iat ?? 0) || f.saved === null ? "started" : "known"
  if (f.saved === null) return withoutCopy(f, newest)
  return newest > f.saved.iat ? "elsewhere" : "known"
}

function withoutCopy({ side, mine }: Facts, newest: number): Standing {
  if (side.state === "unread") return "unread"
  if (newest > 0 || side.full) return "elsewhere"
  return mine === undefined ? "reading" : "unset" // the agents may still state one
}
