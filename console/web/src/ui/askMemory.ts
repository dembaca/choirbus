// What the page remembers of an ask while it is open, across a row folded and unfolded again (#1767, RT-6.43
// step 14): that an answer went out on a card, and since when the ask's class is waited for. Per api object,
// so one page load has one memory. Nothing is stored beyond the page.
import { useEffect, useReducer } from "react"
import type { Ask, ConsoleApi } from "../api/types"

/** How long a yes is held back without a word before the page says where to answer. No time enables it. */
export const CLASS_WAIT_MS = 30_000

export type Sent = "sent" | "confirmed"
interface Memory { sent: Map<string, { card: string; kind: Sent }>; waiting: Map<string, number> }

const memories = new WeakMap<ConsoleApi, Memory>()
const keyOf = (ask: Ask): string => `${ask.by}/${ask.id}`

function memoryOf(api: ConsoleApi): Memory {
  const known = memories.get(api) ?? { sent: new Map(), waiting: new Map() }
  memories.set(api, known)
  return known
}

export function rememberSent(api: ConsoleApi, ask: Ask, kind: Sent): void {
  memoryOf(api).sent.set(keyOf(ask), { card: ask.cardSha256 ?? "", kind })
}

/** What became of an answer sent on the card the page shows now, if one was. */
export function sentBefore(api: ConsoleApi, ask: Ask): Sent | undefined {
  const got = memoryOf(api).sent.get(keyOf(ask))
  return got?.card === (ask.cardSha256 ?? "") ? got.kind : undefined
}

/** When the page first saw this ask's class unknown; forgotten once it is known. */
function waitingSince(api: ConsoleApi, ask: Ask): number | undefined {
  const { waiting } = memoryOf(api)
  if (ask.classPending !== true) {
    waiting.delete(keyOf(ask))
    return undefined
  }
  const since = waiting.get(keyOf(ask)) ?? Date.now()
  waiting.set(keyOf(ask), since)
  return since
}

/** Whether the ask's class has been waited for CLASS_WAIT_MS; draws again when that comes. */
export function useClassWaitedLong(api: ConsoleApi, ask: Ask): boolean {
  const [, draw] = useReducer((n: number) => n + 1, 0)
  const since = waitingSince(api, ask)
  const long = since !== undefined && Date.now() - since >= CLASS_WAIT_MS
  useEffect(() => {
    if (since === undefined || long) return
    const timer = setTimeout(draw, since + CLASS_WAIT_MS - Date.now())
    return () => { clearTimeout(timer) }
  }, [since, long])
  return long
}
