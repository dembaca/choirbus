/** The words of the role symbols (RT-6.70 step 11): the tooltip and what a click wishes. */
import type { RoleMark, RoleName } from "../api/types"
import { clock } from "../clock"

const HELD: Record<RoleName, string> = { crown: "coordinator", reviewer: "reviewer" }
const NAME: Record<RoleName, string> = { crown: "Coordinator", reviewer: "Reviewer" }
const WHY: Record<string, string> = {
  expired: "expired", lapsed: "switched off after the wish", no_holder: "no coordinator holds the crown", agent_gone: "agent is gone",
  agent_idle: "agent is idle", old_host: "host too old",
}
const SAID: Record<string, string> = {
  owner: "Only the home's owner", no_coordinator: "No coordinator here", no_reviewers: "No designated reviewers here", rate: "Too many clicks",
  refused: "The bus refused it",
}

export function roleTitle(role: RoleName, mark: RoleMark): string {
  const why = mark.why === "declined" ? mark.note ?? "declined"
    : mark.why === "lapsed" && mark.at !== undefined ? `switched off at ${clock(mark.at)}, after the wish` : WHY[mark.why ?? ""] ?? ""
  const until = mark.until === undefined ? "" : `until ${clock(mark.until)}`
  const parts: Record<RoleMark["state"], string[]> = {
    off: [`Not assigned: ${why}`],
    wanted: [`${NAME[role]} wanted`, until, why],
    active: [HELD[role], why && `not ended: ${why}`],
    ending: [`${NAME[role]} ending`, until],
  }
  return parts[mark.state].filter(Boolean).join(" · ")
}

/** Whether a click wishes the role (from off or ending); else it wishes its end. */
export const wantOn = (mark: RoleMark | null): boolean => mark?.state !== "wanted" && mark?.state !== "active"

export const wishFailure = (state: string): string => SAID[state] ?? "Not sent"
