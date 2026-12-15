import { useEffect } from "react"
import type { ConsoleApi, Operator } from "./api/types"

/** How often and how long the page asks `/v1/me` again while an operator's anchor is missing. */
export const ANCHOR_EVERY_MS = 5_000
export const ANCHOR_TRIES = 12

/** An operator's anchor comes with the login's own record on its NATS reading, up to 30 s
 * after the login (RT-6.43 step 2), so the first `/v1/me` often has none and the Manage page
 * said "anchor not known yet" until a reload. This asks `/v1/me` again every `every` ms, at
 * most `tries` times, and hands each answer to `onMe` until one carries the anchor. A failed
 * read is skipped (the first read reports errors); `gone()` stops it with the page. */
export async function waitForAnchor(api: Pick<ConsoleApi, "me">, onMe: (me: Operator) => void,
                                    gone: () => boolean, every = ANCHOR_EVERY_MS, tries = ANCHOR_TRIES,
                                    sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))): Promise<void> {
  for (let i = 0; i < tries; i++) {
    await sleep(every)
    if (gone()) return
    try {
      const me = await api.me()
      if (gone()) return
      onMe(me)
      if (me.anchor) return
    } catch { /* passing: the next try, or today's line stays */ }
  }
}

/** The page's side of waitForAnchor: runs while `me` is an operator without an anchor, and
 * takes the first answer that carries one. */
export function useAnchorWait(api: Pick<ConsoleApi, "me">, me: Operator | null,
                              setMe: (me: Operator) => void): void {
  const waits = me !== null && me.operator !== false && !me.anchor
  useEffect(() => {
    if (!waits) return
    let gone = false
    void waitForAnchor(api, (who) => { if (who.anchor) setMe(who) }, () => gone)
    return () => { gone = true }
  }, [api, waits, setMe])
}
