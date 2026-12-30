// What the page may say of one of the person's two whole settings, "Require Signed Approvals" and "Accept foreign
// requests from" (#1595, RT-6.52 step 1f): from the copy this browser keeps, the numbers the agents state and what was
// read back from the bus. Pure; the reading itself is ownRead.ts.
import type { MyAgent, Operator } from "../api/types"
import { NUMBER_AHEAD_SEC } from "./approvalsState"

/** What reading a setting back gave. `above`, `full` and what follows outlive a later reading that failed (`sideAfter`). */
export interface Side {
  state: "reading" | "unread" | "read"
  /** A kept copy below this number is not the newest (0: nothing says so). */
  above: number
  /** None was found, but a subject holds as many records as the stream keeps, so one may have been pushed out. */
  full: boolean
  /** The records, as they came, that `above` stands on. */
  from?: readonly string[]
  /** The highest number of the records of this setting that the hosts' rules refuse; undefined where none came. It
   * never says that a copy is old: hosts ignore such a record. */
  refused?: number
  /** The kept copy that no key on the person's list signed any more, by its envelope: it does not count. Null: the
   * copy was checked and counts, or there is none; undefined: the key list was not read, so nothing is known anew. */
  lost?: string | null
  /** The highest number of a record by a key removed since, at most `NUMBER_AHEAD_SEC` after the removal by the login
   * service's clock: the next number goes above it, also where this browser's clock is slow. */
  ended?: number
  /** Of the foreign requests: the newest record that is left says "Nobody" for a home, and that holds there. */
  nobody?: boolean
}

export const READING: Side = { state: "reading", above: 0, full: false }
export const UNREAD: Side = { state: "unread", above: 0, full: false }
/** Everything came, and no record of this setting. */
export const NONE_FOUND: Side = { state: "read", above: 0, full: false }

/** What is known of a setting once `got` came after `was`. A reading that failed or still runs takes nothing back, and
 * a complete one lowers the number only where the records it stood on (`came`) were judged again. The kept copy was
 * checked apart from the records (`lost`). */
export function sideAfter(was: Side, got: Side, came: ReadonlySet<string>): Side {
  const lost = got.lost === undefined ? was.lost : got.lost
  const ended = Math.max(was.ended ?? 0, got.ended ?? 0)
  return { ...recordsAfter(was, got, came), lost, ended: ended || undefined }
}

function recordsAfter(was: Side, got: Side, came: ReadonlySet<string>): Side {
  if (got.state !== "read") return got.state === "reading" && was.state === "read" ? was : { ...was, state: got.state }
  const full = got.full || (was.full && got.above === 0)
  const explained = was.from?.length ? was.from.every((e) => came.has(e)) : was.above === 0
  if (explained || got.above >= was.above) return { ...got, full }
  return { ...got, full, above: was.above, ...(was.from ? { from: was.from } : {}) }
}

/** The copy this browser keeps, where it counts. */
export const copyOf = <C extends { envelope: string }>(saved: C | null, side: Side): C | null =>
  saved !== null && saved.envelope === side.lost ? null : saved

/** The highest of the numbers the agents state that says a newer record exists. Once everything was read, the bus
 * itself shows what is newest, so a number of the far future says nothing; before that it counts, since this browser's
 * clock may be the one that is wrong. */
export const statedTop = (stated: readonly number[], side: Side, now: number): number =>
  Math.max(0, ...stated.filter((iat) => side.state !== "read" || iat <= now + NUMBER_AHEAD_SEC))

/** `known`: the kept copy is the newest. `unset`: the person never signed one. `elsewhere`: a newer one exists that
 * this page cannot show, or none can be ruled out. `reading`, `unread`: not known yet, or not to be known.
 * `started`: the person chose "Start over", so what they pick replaces whatever there is. */
export type Standing = "known" | "unset" | "elsewhere" | "reading" | "unread" | "started"

const LOCKED: readonly Standing[] = ["elsewhere", "reading", "unread"]
/** Whether nothing may be picked or signed. */
export const locked = (s: Standing): boolean => LOCKED.includes(s)

export interface Facts {
  /** The copy this browser keeps, where it counts (`copyOf`); one read back with a higher number is kept as well (ownRead.ts). */
  saved: { iat: number } | null
  /** The highest number an agent states, 0 for none (`statedTop`). */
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
  if (f.over !== null && newest <= f.over) return startedOver(f, newest)
  if (f.saved === null) return withoutCopy(f, newest)
  return newest > f.saved.iat ? "elsewhere" : "known"
}

/** After "Start over", while nothing newer came. A reading that says since that there never was a setting settles it. */
function startedOver(f: Facts, newest: number): Standing {
  if (f.saved === null) return withoutCopy(f, newest) === "unset" ? "unset" : "started"
  return newest > f.saved.iat ? "started" : "known"
}

function withoutCopy({ side, mine }: Facts, newest: number): Standing {
  if (typeof side.lost === "string") return "elsewhere" // whatever became of the records
  if (side.state === "unread") return "unread"
  if (newest > 0 || side.full || side.refused !== undefined) return "elsewhere"
  return mine === undefined ? "reading" : "unset" // the agents may still state one
}

/** Whether nothing holds only because the passkey that signed the newest record was removed (#1768): then the page can
 * say what the hosts do without one. Not where the records could not be read, or where an older "Nobody" still holds.
 * `copy`: this browser's copy, also one that no longer counts. `signs`: it is that newest record, so it can be signed
 * once more. */
export function keyRemoved(standing: Standing, f: Pick<Facts, "stated" | "side">, copy: { iat: number; envelope: string } | null): { signs: boolean } | null {
  const { side } = f, lost = copy !== null && copy.envelope === side.lost ? copy.iat : 0
  const top = Math.max(side.ended ?? 0, lost), newest = newestKnown(f)
  if (standing !== "elsewhere" || side.state !== "read" || side.nobody || top === 0 || newest > top) return null
  return { signs: lost === top }
}

/** Whether the person started over and picked nothing yet: what holds is still not shown, so no level is drawn as
 * chosen. */
export const undecided = (s: { standing: Standing; pending: boolean }): boolean => s.standing === "started" && !s.pending

/** What a gesture rests on: whose page it is, how the setting stands there and the record it was drawn from. A click
 * signs only while this is still the same (RT-6.52 step 1b). */
export const basisOf = (me: Operator, standing: Standing, saved: { iat: number; envelope: string } | null): string =>
  JSON.stringify([me.username, me.anchor ?? "", standing, saved?.iat ?? 0, saved?.envelope ?? ""])

/** Beside the button whose click signed and sent nothing, since `basisOf` changed. */
export const CHANGED_TEXT = "Changed meanwhile: nothing was sent."
