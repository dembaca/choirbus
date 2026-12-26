import { useEffect, useState } from "react"
import type { ConsoleApi, MyAgent } from "../api/types"

/** Her own agents, read again with every heartbeat of theirs (30 s): they feed the counts in the rows of other
 * people's homes (RT-6.54 step 8), the levels of signed approvals in the rows and the homes a signed record must
 * reach. Undefined until read; where the list is not there, no count and no banner. */
export function useMyAgents(api: ConsoleApi, on: boolean): MyAgent[] | null | undefined {
  const [mine, setMine] = useState<MyAgent[] | null | undefined>(undefined)
  useEffect(() => {
    if (!on) return
    const read = (): void => { api.myAgents().then(setMine).catch(() => {}) }
    read()
    const timer = setInterval(read, 30_000)
    return () => { clearInterval(timer) }
  }, [on, api])
  return mine
}
