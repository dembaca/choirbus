import { readKept, writeKept } from "./kept"
import { APPROVAL_HOMES_MAX, APPROVAL_LEVELS, type ApprovalLevel } from "./signedobj"

/** The newest `chat-approvals` this browser knows (ADR-025's amendment of 2026-12-23, point 11, #1379), kept per
 * anchor: signed here, or from 0.134.0 read back from the bus and verified (ui/ownRead.ts, RT-6.52 step 1f). The next
 * record is built from this and from what the person picks, never from what agents state. */
export interface SavedApprovals {
  default: ApprovalLevel
  homes: { home: string; level: ApprovalLevel }[]
  until: number
  iat: number
  /** The signed record as sent, and until when it may be sent again without a new gesture. */
  envelope: string
  exp: number
  /** The homes that have this record. */
  took: string[]
  /** Homes that hold an earlier record instead, each with the time that one ends. */
  old: Record<string, number>
  /** Homes a send of this record failed for. */
  failed: string[]
}

/** The homes known to lack the newest record at `now` (seconds): those still running an earlier one, and
 * those a send failed for while this one runs. */
export function lacking(s: Pick<SavedApprovals, "old" | "until" | "failed">, now: number): string[] {
  const behind = Object.entries(s.old).filter(([, until]) => until > now).map(([home]) => home)
  return [...new Set([...(now < s.until ? s.failed : []), ...behind])].sort()
}

/** How long the page signs for (point 2): 30 days; a host accepts at most 90. */
export const APPROVALS_TERM = 30 * 24 * 3600

const KEY = (anchor: string): string => `cb.trust.approvals.${anchor}`
const isLevel = (v: unknown): v is ApprovalLevel => APPROVAL_LEVELS.some((l) => l === v)
const isHome = (v: unknown): boolean => {
  const e = v as { home?: unknown; level?: unknown } | null
  return typeof e?.home === "string" && isLevel(e.level)
}

const isNames = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === "string")
const isTimes = (v: unknown): boolean =>
  v !== null && typeof v === "object" && !Array.isArray(v) && Object.values(v).every((x) => typeof x === "number")

const isSetting = (v: Partial<SavedApprovals>): boolean => isLevel(v.default) && Array.isArray(v.homes)
  && v.homes.length <= APPROVAL_HOMES_MAX && v.homes.every(isHome)
const isDelivery = (v: Partial<SavedApprovals>): boolean =>
  typeof v.envelope === "string" && isNames(v.took) && isNames(v.failed) && isTimes(v.old)

function isSaved(v: Partial<SavedApprovals> | null): v is SavedApprovals {
  return v !== null && [v.until, v.iat, v.exp].every((x) => typeof x === "number") && isSetting(v) && isDelivery(v)
}

export function loadApprovals(anchor: string): SavedApprovals | null {
  try {
    const v = JSON.parse(readKept(KEY(anchor)) ?? "null") as Partial<SavedApprovals> | null
    return isSaved(v) ? v : null
  } catch { return null }
}

/** Keeps `s`, unless this browser has meanwhile kept a newer record (another tab). `lost`: the envelope of a kept copy
 * that no longer verifies, whose place `s` takes whatever its number. */
export function saveApprovals(anchor: string, s: SavedApprovals, lost?: string): void {
  const last = loadApprovals(anchor)
  if (last !== null && last.iat > s.iat && last.envelope !== lost) return
  writeKept(KEY(anchor), JSON.stringify(s))
}
