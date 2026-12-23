import { APPROVAL_HOMES_MAX, APPROVAL_LEVELS, type ApprovalLevel } from "./signedobj"

/** What this browser signed last as `chat-approvals` (ADR-025's amendment of 2026-12-23, point 11, #1379),
 * kept per anchor. The next record is built from this and from what the person picks, never from what
 * agents state; a browser that signed nothing knows nothing and shows "All". */
export interface SavedApprovals {
  default: ApprovalLevel
  homes: { home: string; level: ApprovalLevel }[]
  until: number
  iat: number
}

/** How long the page signs for (point 2): 30 days; a host accepts at most 90. */
export const APPROVALS_TERM = 30 * 24 * 3600

const KEY = (anchor: string): string => `cb.trust.approvals.${anchor}`
const isLevel = (v: unknown): v is ApprovalLevel => APPROVAL_LEVELS.some((l) => l === v)
const isHome = (v: unknown): boolean => {
  const e = v as { home?: unknown; level?: unknown } | null
  return typeof e?.home === "string" && isLevel(e.level)
}

export function loadApprovals(anchor: string): SavedApprovals | null {
  try {
    const v = JSON.parse(localStorage.getItem(KEY(anchor)) ?? "null") as Partial<SavedApprovals> | null
    return v !== null && isLevel(v.default) && Array.isArray(v.homes) && v.homes.length <= APPROVAL_HOMES_MAX
      && v.homes.every(isHome) && typeof v.until === "number" && typeof v.iat === "number"
      ? { default: v.default, homes: v.homes, until: v.until, iat: v.iat } : null
  } catch { return null }
}

export function saveApprovals(anchor: string, s: SavedApprovals): void {
  try { localStorage.setItem(KEY(anchor), JSON.stringify(s)) } catch { /* private mode */ }
}
