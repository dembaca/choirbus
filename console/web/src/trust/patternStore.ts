/** What this browser last signed as a home's pattern (ADR-026 point 3, #807), kept per anchor: the page cannot
 * read the home's hosts, so the page shows this right after signing and while no agent that could tell runs
 * (PatternSwitch.patternNow). */
import type { Pattern } from "./signedobj"

export interface SavedPattern { pattern: Pattern; iat: number; until: number; reviewers?: boolean }

const KEY = (anchor: string): string => `cb.trust.pattern.${anchor}`

function loadAll(anchor: string): Record<string, unknown> {
  try {
    const v = JSON.parse(localStorage.getItem(KEY(anchor)) ?? "{}") as unknown
    return v !== null && typeof v === "object" ? v as Record<string, unknown> : {}
  } catch { return {} }
}

export function loadPattern(anchor: string, home: string): SavedPattern | null {
  const s = (loadAll(anchor)[home] ?? {}) as Partial<SavedPattern>
  return (s.pattern === "coordinator" || s.pattern === "ad-hoc") && typeof s.iat === "number" && typeof s.until === "number"
    ? { pattern: s.pattern, iat: s.iat, until: s.until, ...(s.reviewers === true ? { reviewers: true } : {}) } : null
}

const readers = new Set<() => void>()

/** Calls `read` after each pattern kept in this browser; the returned function ends it. */
export function onPatterns(read: () => void): () => void {
  readers.add(read)
  return () => { readers.delete(read) }
}

/** Keeps `s`, unless this browser has meanwhile kept a newer record for the home (another tab). */
export function savePattern(anchor: string, home: string, s: SavedPattern): void {
  if ((loadPattern(anchor, home)?.iat ?? 0) > s.iat) return
  try { localStorage.setItem(KEY(anchor), JSON.stringify({ ...loadAll(anchor), [home]: s })) } catch { /* private mode */ }
  for (const read of readers) read()
}
