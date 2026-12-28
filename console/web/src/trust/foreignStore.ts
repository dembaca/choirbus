import { readKept, writeKept } from "./kept"
import { FOREIGN_LEVELS, normalAnchor, type ForeignLevel } from "./signedobj"

/** The newest `foreign-requests` this browser knows (ADR-045 point 2, #1495), kept per anchor: signed here, or from
 * 0.134.0 read back from the bus and verified (ui/ownRead.ts, RT-6.52 step 1f). The next record is built from this
 * and from what the person picks, so nobody approved earlier is dropped unsaid. */
export interface SavedForeign {
  default: ForeignLevel
  /** The record's entries as signed; `people` in the dot form of an anchor. */
  homes: { home: string; level: ForeignLevel; people: string[] }[]
  /** Homes whose level the person picked themselves. An entry of a home not named here is there for its
   * people only and follows the default at the next signature. The record itself cannot say which is which. */
  own?: string[]
  until: number
  iat: number
  envelope: string
  exp: number
  took: string[]
  old: Record<string, number>
  failed: string[]
  /** Sent without a signature, since the person never had a passkey (RT-6.64). */
  unsigned?: true
}

const KEY = (anchor: string): string => `cb.trust.foreign.${anchor}`
const isLevel = (v: unknown): v is ForeignLevel => FOREIGN_LEVELS.some((l) => l === v)
const isNames = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === "string")
const isEntry = (v: unknown): boolean => {
  const e = v as { home?: unknown; level?: unknown; people?: unknown } | null
  return typeof e?.home === "string" && isLevel(e.level) && isNames(e.people) && e.people.every((p) => normalAnchor(p) === p)
}
const isTimes = (v: unknown): boolean =>
  v !== null && typeof v === "object" && !Array.isArray(v) && Object.values(v).every((x) => typeof x === "number")
const isSetting = (v: Partial<SavedForeign>): boolean =>
  isLevel(v.default) && Array.isArray(v.homes) && v.homes.every(isEntry) && (v.own === undefined || isNames(v.own))
const isMark = (v: unknown): boolean => v === undefined || v === true
const isDelivery = (v: Partial<SavedForeign>): boolean =>
  typeof v.envelope === "string" && [isNames(v.took), isNames(v.failed), isTimes(v.old), isMark(v.unsigned)].every(Boolean)

function isSaved(v: Partial<SavedForeign> | null): v is SavedForeign {
  return v !== null && [v.until, v.iat, v.exp].every((x) => typeof x === "number") && isSetting(v) && isDelivery(v)
}

export function loadForeign(anchor: string): SavedForeign | null {
  try {
    const v = JSON.parse(readKept(KEY(anchor)) ?? "null") as Partial<SavedForeign> | null
    return isSaved(v) ? v : null
  } catch { return null }
}

/** Keeps `s`, unless this browser has meanwhile kept a newer record (another tab). `lost`: the envelope of a kept copy
 * that no longer verifies, whose place `s` takes whatever its number. */
export function saveForeign(anchor: string, s: SavedForeign, lost?: string): void {
  const last = loadForeign(anchor)
  if (last !== null && last.iat > s.iat && last.envelope !== lost) return
  writeKept(KEY(anchor), JSON.stringify(s))
}
