import type { Ask, ConsoleApi, MyAgent } from "../api/types"
import { endsSoon } from "./term"
import { useNow } from "./TrustParts"
import { useMyAgents } from "./useMyAgents"

/** What an ask's row says where an approval without a signature is enough (ADR-025's amendment, point 11). */
export const WAIVED_MARK = "approval in Mattermost is enough"

/** An ask an unsigned approval is enough for; `until`: the end of the person's signed setting (Unix
 * seconds) in its last 7 days, else null (#1493). */
export interface Waived { until: number | null }

/** Which asks are ones for which, as their agent says, an unsigned approval is enough (RT-6.52 step 1c):
 * an open approval of the person's own agent that names its id. For display only; nothing is signed or
 * left unsigned because of it. Presences are read only while such an approval could show. */
export function useWaived(api: ConsoleApi, asks: readonly Ask[]): (ask: Ask) => Waived | null {
  const mine = useMyAgents(api, asks.some(couldShow))
  const now = useNow()
  return (ask) => waivedOf(mine.agents, ask, now / 1000)
}

function couldShow(ask: Ask): boolean {
  return ask.kind === "approval" && ask.end === "open"
}

/** Only the asking agent's own word counts, not another agent's about its ask. An agent, console server or
 * login service of before states no list. A stated end that has passed says nothing: a presence can be old,
 * and "All" applies then. */
export function waivedOf(mine: readonly MyAgent[] | null | undefined, ask: Ask, now: number): Waived | null {
  const said = couldShow(ask) ? ownWord(mine, ask) : undefined
  if (said === undefined) return null
  return said.until === undefined ? { until: null } : withEnd(said.until, now)
}

/** What the asking agent's presence says where it names this ask. */
function ownWord(mine: readonly MyAgent[] | null | undefined, ask: Ask): MyAgent["approvals"] {
  return (mine ?? []).find((a) => a.name === ask.by && a.approvals?.asks?.includes(ask.id) === true)?.approvals
}

function withEnd(until: number, now: number): Waived | null {
  if (now >= until) return null
  return { until: endsSoon(until, now) ? until : null }
}
