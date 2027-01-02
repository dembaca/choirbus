// Who may write under an ask, as the card and the panel behind "Chat with agent" both judge it.
import type { Ask, MemberAnswers, Operator } from "../api/types"

/** The answer right `/v1/me` states, as far as an ask's box counts it (#1341): a member's
 * (her `memberView`) alone — the server names `memberAnswers` for an operator too, and hers
 * may still say "none" while her answer right builds up; her view answers where it has the
 * thread, which since #796 every view has, so a "none" must not take her box away. */
export const memberRight = (me: Operator | null): MemberAnswers | undefined =>
  me?.memberView === true ? me.memberAnswers : undefined

/** Whether the answer box stands under an ask: it is for the person or they may answer it,
 * and their view answers at all — a member's (her `memberView`, #1341) where her
 * `memberAnswers` says so (memberRight gates it), any other view where it has the thread. */
export function mayType(ask: Ask, threads: boolean, member: MemberAnswers | undefined): boolean {
  // a member answers where `/v1/me` says so (#1341); an operator where the view has
  // the thread — which since #796 every view has, so the operator's word is `threads`
  const may = member === undefined ? threads : member === "yes"
  return may && (ask.forMe === true || ask.mayAnswer === true)
}
