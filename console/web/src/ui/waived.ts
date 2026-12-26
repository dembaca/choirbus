import type { Ask, ConsoleApi, MyAgent } from "../api/types"
import { useMyAgents } from "./useMyAgents"

/** What an ask's row says where an approval without a signature is enough (ADR-025's amendment, point 11). */
export const WAIVED_MARK = "approval in Mattermost is enough"

/** Whether an ask is one for which, as its agent says, an unsigned approval is enough (RT-6.52 step 1c):
 * an open approval of the person's own agent that names its id. For display only; nothing is signed or
 * left unsigned because of it. Presences are read only while such an approval could show. */
export function useWaived(api: ConsoleApi, asks: readonly Ask[]): (ask: Ask) => boolean {
  const mine = useMyAgents(api, asks.some(couldShow))
  return (ask) => isWaived(mine, ask)
}

function couldShow(ask: Ask): boolean {
  return ask.kind === "approval" && ask.end === "open"
}

/** Only the asking agent's own word counts, not another agent's about its ask. An agent, console server or
 * login service of before states no list. */
export function isWaived(mine: readonly MyAgent[] | null | undefined, ask: Ask): boolean {
  return couldShow(ask) && (mine ?? []).some((agent) => agent.name === ask.by && agent.approvals?.asks?.includes(ask.id) === true)
}
