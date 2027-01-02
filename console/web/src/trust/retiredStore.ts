/** The homes this browser has seen as retired (RT-6.52 step 1b, #1797), kept per anchor. From 0.135.0 `GET /v1/homes`
 * names them in `retired_names` (#1859); an older login service lists an
 * own retired home only until its term ends, and a home gone from the list may as well be one the person was
 * removed from. A browser that refuses storage keeps none. */
const KEY = (anchor: string): string => `cb.trust.retired.${anchor}`

export function loadRetired(anchor: string): string[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(KEY(anchor)) ?? "[]")
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []
  } catch { return [] }
}

/** Adds the homes now listed as retired and takes out those listed as active again. */
export function noteRetired(anchor: string, { retired, live }: { retired: Set<string>; live: Set<string> }): void {
  const was = loadRetired(anchor)
  const next = [...new Set([...was, ...retired])].filter((home) => retired.has(home) || !live.has(home))
  if (next.length === was.length && next.every((home) => was.includes(home))) return
  try { localStorage.setItem(KEY(anchor), JSON.stringify(next)) } catch { /* private mode */ }
}
