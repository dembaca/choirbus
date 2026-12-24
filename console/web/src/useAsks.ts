// The asks of `GET /v1/asks`, read again and again.
import { useCallback, useRef, useState } from "react"
import type { Ask, ConsoleApi, Reading } from "./api/types"
import { usePolled } from "./polled"
import { readEvery } from "./usePrompts"

/** `loaded`: the asks were read while the bus was (RT-6.43 step 15): only then is none none, and a link's ask
 * that matches none "not in view" (#669). `onRead` after each answer, `onFail` for one that did not come. */
export function useAsks(api: Pick<ConsoleApi, "asks">, { on, reading }: { on: boolean; reading: Reading },
                        onRead: () => void, onFail: (what: string, error: unknown) => void) {
  const [asks, setAsks] = useState<Ask[]>([])
  const [loaded, setLoaded] = useState(false)
  // Each read is numbered: an older answer that comes late never overwrites a newer one.
  const asksRead = useRef(0)
  const readingNow = useRef(reading)
  readingNow.current = reading
  const load = useCallback(async () => {
    const mine = ++asksRead.current
    const under = readingNow.current
    try {
      const rows = await api.asks()
      if (mine !== asksRead.current) return
      setAsks(rows)
      setLoaded(under === "yes")
      onRead()
    } catch (error: unknown) {
      if (mine === asksRead.current) onFail("asks", error)
    }
  }, [api, onRead, onFail])
  // Asks change at turn ends; asking every 30 s is faster than that.
  usePolled(on, load, readEvery(reading))
  return { asks, loaded, load }
}
