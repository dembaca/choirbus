import { MANDATE_TERM } from "./signedobj"

/** What this browser last signed as a home's mandate (ADR-025's amendment of 2026-12-30, #1383), kept per
 * anchor and home: the page cannot read the home's hosts, so the setting's line says what was signed here,
 * never more (#1595 will bring the hosts' word). `coordinator` is the named home, '' the end. */
export interface SavedMandate { coordinator: string; until: number; note: string; iat: number }

const KEY = (anchor: string): string => `cb.trust.mandate.${anchor}`
const END_KEY = (anchor: string): string => `cb.trust.mandateEnd.${anchor}`

function loadAll(anchor: string, key = KEY): Record<string, unknown> {
  try {
    const v = JSON.parse(localStorage.getItem(key(anchor)) ?? "{}") as unknown
    return v !== null && typeof v === "object" ? v as Record<string, unknown> : {}
  } catch { return {} }
}

export function loadMandate(anchor: string, home: string): SavedMandate | null {
  const s = (loadAll(anchor)[home] ?? {}) as Partial<SavedMandate>
  return typeof s.coordinator === "string" && typeof s.until === "number"
    && typeof s.note === "string" && typeof s.iat === "number"
    ? { coordinator: s.coordinator, until: s.until, note: s.note, iat: s.iat } : null
}

const readers = new Set<() => void>()

/** Calls `read` after each mandate kept in this browser, in another tab too; the returned function ends it. */
export function onMandates(read: () => void): () => void {
  readers.add(read)
  window.addEventListener("storage", read)
  return () => { readers.delete(read); window.removeEventListener("storage", read) }
}

/** Keeps `s`, unless this browser has meanwhile kept a newer record for the home (another tab). */
export function saveMandate(anchor: string, home: string, s: SavedMandate): void {
  if ((loadMandate(anchor, home)?.iat ?? 0) > s.iat) return
  try { localStorage.setItem(KEY(anchor), JSON.stringify({ ...loadAll(anchor), [home]: s })) } catch { /* private mode */ }
  for (const read of readers) read()
}

/** Notes for the home, at `at`, an end whose signed record did not reach the trust subject (#1383), so this
 * browser can offer to sign it again, after a reload too; null takes the note away. Kept per anchor and home
 * as the mandate is. Another browser knows nothing of it. */
export function noteEnd(anchor: string, home: string, at: number | null): void {
  try { localStorage.setItem(END_KEY(anchor), JSON.stringify({ ...loadAll(anchor, END_KEY), [home]: at })) } catch { /* private mode */ }
  for (const read of readers) read()
}

/** When such an end was noted for the home, null for none that still counts: for the mandate's longest term, 30 days. */
export function endNotedAt(anchor: string, home: string, now: number): number | null {
  const at = loadAll(anchor, END_KEY)[home]
  return typeof at === "number" && now < at + MANDATE_TERM ? at : null
}

export const endNoted = (anchor: string, home: string, now: number): boolean => endNotedAt(anchor, home, now) !== null
