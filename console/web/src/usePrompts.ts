// The permission prompts, and with them whether this login reads the bus at all (RT-6.43 step 15, #1520).
import { useCallback, useState } from "react"
import type { ConsoleApi, PermissionPrompt, PromptsAnswer, Reading } from "./api/types"
import { usePolled } from "./polled"

const NONE: PermissionPrompt[] = []

/** How often the bus's lists are read. While nothing is read more often: the notice comes and goes with
 * these answers, and the change of pace itself reads every list again at once. */
export const readEvery = (reading: Reading): number => (reading === "yes" ? 30_000 : 5_000)

export function usePrompts(api: Pick<ConsoleApi, "prompts">, on: boolean): PromptsAnswer & { load: () => Promise<void> } {
  const [got, setGot] = useState<PromptsAnswer | null>(null)
  const load = useCallback(async () => {
    try {
      setGot(await api.prompts())
    } catch { /* what was read stays until the next read */ }
  }, [api])
  const reading = got?.reading ?? "wait"
  usePolled(on, load, readEvery(reading))
  return { prompts: got?.prompts ?? NONE, reading, load }
}
