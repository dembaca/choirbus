/** The words of the role symbols (RT-6.70 step 11): the button's text, the tooltip and what a click wishes. */
import type { RoleMark, RoleName } from "../api/types"
import { clock } from "../clock"

const HELD: Record<RoleName, string> = { crown: "coordinator", reviewer: "reviewer" }
const NAME: Record<RoleName, string> = { crown: "Coordinator", reviewer: "Reviewer" }
/** What the home's coordinator does for a wish: it hands the crown over, or assigns the reviewer (steps 4 and 10). */
const DOES: Record<RoleName, string> = { crown: "hands over", reviewer: "assigns it" }
const TO_DO: Record<RoleName, string> = { crown: "hand over", reviewer: "assign it" }
const WHERE: Record<RoleName, string> = { crown: "of", reviewer: "in" }
const ENDS: Record<RoleName, string> = { crown: "Hands over to the next agent", reviewer: "Finishes the review in hand" }
const WHY: Record<string, string> = {
  expired: "expired", lapsed: "switched off after the wish", no_holder: "no coordinator holds the crown", agent_gone: "agent is gone",
  agent_idle: "agent is idle", old_host: "host too old",
}
const SAID: Record<string, string> = {
  owner: "Only the home's owner", no_coordinator: "No coordinator here", no_reviewers: "No designated reviewers here", rate: "Too many clicks",
  refused: "The bus refused it",
}

/** What a tooltip names beside the mark: the card's agent and home, the home's coordinator where another agent is
 * one, whether a click acts (a card's button; a symbol beside a name takes none), and `plain`: the home is switched
 * to no coordinator, so its crown ends with nobody to take it. */
export interface RoleScene { agent?: string; home?: string; holder?: string; click?: boolean; plain?: boolean }

/** The button's words: what a click makes of an unheld role, else the role and whether it waits or ends. */
export function roleText(role: RoleName, mark: RoleMark | null): string {
  const state = mark?.state ?? "off"
  if (state === "off") return `Make ${HELD[role]}`
  return state === "active" ? NAME[role] : `${NAME[role]} · ${state === "wanted" ? "pending" : "ending"}`
}

function whyOf(mark: RoleMark): string {
  if (mark.why === "declined") return mark.note ?? "declined"
  if (mark.why === "lapsed" && mark.at !== undefined) return `switched off at ${clock(mark.at)}, after the wish`
  return WHY[mark.why ?? ""] ?? ""
}

/** An unheld role: why it is not assigned, else what a click does and whom the wish then waits for. */
function offTitle(role: RoleName, mark: RoleMark | null, scene: RoleScene): string {
  if (mark) return `Not assigned: ${whyOf(mark)}`
  if (!scene.click || !scene.agent) return NAME[role]
  return `Click: ${scene.agent} becomes ${HELD[role]}${scene.holder ? ` when ${scene.holder} ${DOES[role]}` : ""}`
}

/** A wish that waits: for the coordinator (named only while the wish is open, with its `until`), or for what the
 * card says holds it up. A coordinator whose host is too old to read a wish must be updated first: the card names
 * it and the release (`holder_old`), and the page's own name for that agent goes before the card's. */
function pendingTitle(role: RoleName, mark: RoleMark, scene: RoleScene): string {
  const old = mark.why === "holder_old" ? scene.holder ?? mark.holder : undefined
  if (old && mark.needs) return `${old} must be updated to ${mark.needs} first${scene.click ? ". Click to cancel" : ""}`
  const why = whyOf(mark)
  const open = scene.holder !== undefined && mark.until !== undefined
  const waits = why ? `Waiting: ${why}` : open ? `Waiting for ${scene.holder} to ${TO_DO[role]}` : "Waiting"
  const until = mark.until === undefined ? "" : `, until ${clock(mark.until)}`
  return `${waits}${until}${scene.click ? ". Click to cancel" : ""}`
}

function heldTitle(role: RoleName, mark: RoleMark, scene: RoleScene): string {
  const why = whyOf(mark)
  const held = `${NAME[role]}${scene.home ? ` ${WHERE[role]} ${scene.home}` : ""}${why ? ` · not ended: ${why}` : ""}`
  return scene.click ? `${held}. Click to end the role` : held
}

/** The tooltip of a role's button or symbol. */
export function roleTitle(role: RoleName, mark: RoleMark | null, scene: RoleScene = {}): string {
  if (mark === null || mark.state === "off") return offTitle(role, mark, scene)
  if (mark.state === "wanted") return pendingTitle(role, mark, scene)
  if (mark.state === "active") return heldTitle(role, mark, scene)
  return endingTitle(role, mark, scene)
}

/** A role that ends: what its agent still does, and that a click keeps the role (the wish goes again). A crown in
 * a home switched to no coordinator is handed to nobody (`no_coordinator` from the card or `underSwitch`, or the
 * scene). The holder may already be handing over, so the click only asks. */
function endingTitle(role: RoleName, mark: RoleMark, scene: RoleScene): string {
  if (role === "crown" && (scene.plain || mark.why === "no_coordinator")) return "Ends: this home has no coordinator"
  const until = mark.until === undefined ? "" : `, until ${clock(mark.until)}`
  return `${ENDS[role]}${until}${scene.click ? ". Click to ask to keep it" : ""}`
}

/** The tooltip of a symbol beside a name: the symbol has no words, so a waiting or ending one names the role first. */
export function rowTitle(role: RoleName, mark: RoleMark, home: string): string {
  const title = roleTitle(role, mark, { home })
  return mark.state === "wanted" || mark.state === "ending" ? `${roleText(role, mark)}: ${title}` : title
}

/** Whether a click wishes the role (from off or ending); else it wishes its end. */
export const wantOn = (mark: RoleMark | null): boolean => mark?.state !== "wanted" && mark?.state !== "active"

export const wishFailure = (state: string): string => SAID[state] ?? "Not sent"
