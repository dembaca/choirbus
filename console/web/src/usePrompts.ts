// The permission prompts, and with them whether this login reads the bus at all (RT-6.43 step 15, #1520).
import { useCallback, useState } from "react"
import { SignedOutError } from "./api/http"
import type { ConsoleApi, PermissionPrompt, PromptsAnswer, Reading } from "./api/types"
import { usePolled, useWhile } from "./polled"

const NONE: PermissionPrompt[] = []

/** How often the bus's lists are read. While nothing is read more often: the notice comes and goes with
 * these answers, and the change of pace itself reads every list again at once. */
export const readEvery = (reading: Reading): number => (reading === "yes" ? 30_000 : 5_000)

/** Without any answer this long after the first failed read the bus counts as not read: the server's own delay
 * (`UNREAD_SEC` in reading.py). */
export const UNREAD_MS = 10_000

export function usePrompts(api: Pick<ConsoleApi, "prompts">, on: boolean): PromptsAnswer & { load: () => Promise<void> } {
  const [got, setGot] = useState<PromptsAnswer | null>(null)
  const [failed, setFailed] = useState(false)
  const [late, setLate] = useState(false)
  const load = useCallback(async () => {
    try {
      setGot(await api.prompts())
    } catch (error: unknown) {   // what was read stays until the next read; an ended session has its own notice
      if (!(error instanceof SignedOutError)) setFailed(true)
    }
  }, [api])
  useWhile(failed && got === null, () => {
    const timer = setTimeout(() => { setLate(true) }, UNREAD_MS)
    return () => { clearTimeout(timer) }
  }, [])
  const reading = got?.reading ?? (late ? "no" : "wait")
  usePolled(on, load, readEvery(reading))
  return { prompts: got?.prompts ?? NONE, reading, load }
}
