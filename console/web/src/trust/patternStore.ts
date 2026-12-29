/** What this browser last signed as a home's pattern (ADR-026 point 3, #807), kept per anchor: the page cannot
 * read the home's hosts, so the switch shows this while it runs, else what the agents state. */
import type { Pattern } from "./signedobj"

export interface SavedPattern { pattern: Pattern; iat: number; until: number }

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
    ? { pattern: s.pattern, iat: s.iat, until: s.until } : null
}

export function savePattern(anchor: string, home: string, s: SavedPattern): void {
  try { localStorage.setItem(KEY(anchor), JSON.stringify({ ...loadAll(anchor), [home]: s })) } catch { /* private mode */ }
}
