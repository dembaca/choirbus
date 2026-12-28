import { TERM_MAX } from "./signedobj"

/** What a person chose for one home of another person (ADR-030 point 3, RT-6.54): whether their agents
 * there follow its crown, and under which conditions. */
export interface FollowChoice {
  on: boolean
  /** `owner`: the home's owner now, by anchor; `any`: the home's owner, whoever it is (sandboxed only). */
  whose: "owner" | "any"
  sandboxed: boolean
  repo: string
  hosts: string
}

/** The newest follow this browser knows for a home, kept per anchor: sent here, or from 0.134.0 read back from the
 * bus and verified (ui/ownRead.ts, RT-6.52 step 1f). The page reads no host, so the row never says what one holds. `owner` is the anchor the record named. */
export interface SavedFollow extends FollowChoice {
  until: number; owner: string
  /** The owner anchor for which the person said "Leave it" to the notice that the follow ended. */
  left?: string
  /** Sent without a signature, since the person never had a passkey (RT-6.64). */
  unsigned?: true
}

const KEY = (anchor: string): string => `cb.trust.follow.${anchor}`
const isText = (v: unknown): boolean => typeof v === "string"
const isSaved = (v: unknown): v is SavedFollow => {
  const s = (v ?? {}) as Partial<Record<keyof SavedFollow, unknown>>
  return [
    typeof s.on === "boolean", s.whose === "owner" || s.whose === "any", typeof s.sandboxed === "boolean",
    isText(s.repo), isText(s.hosts), typeof s.until === "number", isText(s.owner),
    s.left === undefined || isText(s.left), s.unsigned === undefined || s.unsigned === true,
  ].every(Boolean)
}

export function loadFollows(anchor: string): Record<string, SavedFollow> {
  try {
    const v = JSON.parse(localStorage.getItem(KEY(anchor)) ?? "{}") as unknown
    if (v === null || typeof v !== "object" || Array.isArray(v)) return {}
    return Object.fromEntries(Object.entries(v).filter((e): e is [string, SavedFollow] => isSaved(e[1])))
  } catch { return {} }
}

const readers = new Set<() => void>()

/** Keeps `s`, unless this browser has meanwhile kept a newer record for the home (another tab): every record ends the
 * same time after its number. */
export function saveFollow(anchor: string, home: string, s: SavedFollow): void {
  if ((loadFollows(anchor)[home]?.until ?? 0) > s.until) return
  try { localStorage.setItem(KEY(anchor), JSON.stringify({ ...loadFollows(anchor), [home]: s })) } catch { /* private mode */ }
  for (const read of readers) read()
}

/** Calls `read` after each follow kept in this browser, in another tab too; the returned function ends it. */
export function onFollows(read: () => void): () => void {
  readers.add(read)
  window.addEventListener("storage", read)
  return () => { readers.delete(read); window.removeEventListener("storage", read) }
}

/** The number of the next record for a home: above that of the last one this browser sent there, so that of two
 * of one second the later one holds. A record ends TERM_MAX after its number. */
export const nextFollowIat = (last: SavedFollow | undefined, now: number): number =>
  Math.max(now, last === undefined ? 0 : last.until - TERM_MAX + 1)
