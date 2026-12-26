// What a permission prompt's row says after a click (RT-6.43 step 15, #1380): the server's answer, a refusal
// that follows, and why nothing was sent.
import { AnswerRefused, type PermissionPrompt, type PromptOutcome, type PromptSent } from "../api/types"
import { PasskeyError } from "../trust/passkey"

export const GONE = "No open prompt with this id for you. It may be answered or expired; look at the terminal."
export const UNCONFIRMED_MS = 10_000

const OUTCOME: Record<PromptOutcome, string> = {
  allowed: "allowed", denied: "denied", lapsed: "no longer open", terminal: "answered at the terminal" }
export const outcomeWord = (o: PromptOutcome | null): string => (o === null ? "closed" : OUTCOME[o])

/** What the row says after a click, and whether the buttons may be used again. `waits`: sent, with no word
 * back; `stale`: the row carried a refusal already when this answer went out. */
export interface Said { text: string; again: boolean; login?: string; waits?: boolean; stale?: boolean }

const HOST_REFUSED = "The host refused the signature."

export function saidOf(sent: PromptSent, behavior: "allow" | "deny"): Said {
  if (sent.state === "confirmed") return { text: cap(outcomeWord(sent.outcome)), again: false }
  if (sent.state === "refused") return { text: HOST_REFUSED, again: true }
  return { text: behavior === "allow" ? "Sent; it applies unless the terminal answered first." : "Sent, not confirmed.",
           again: false, waits: true }
}

/** A refusal that reaches the row after "sent" replaces it and gives the buttons back. */
export function shownSaid(said: Said | null, p: PermissionPrompt): Said | null {
  const later = said?.waits === true && !said.stale && p.last === "refused"
  return later ? { text: HOST_REFUSED, again: true } : said
}

const cap = (t: string): string => t.charAt(0).toUpperCase() + t.slice(1)

const AT_TERMINAL = "Answer at the terminal."
const RELOAD = "Not sent. Reload the page."
const REFUSED: Record<string, Said> = {
  unknown: { text: GONE, again: false },
  not_offered: { text: AT_TERMINAL, again: false },
  agent_gone: { text: `The agent is not reachable. ${AT_TERMINAL}`, again: true },
  agent_release: { text: AT_TERMINAL, again: false },
  no_right: { text: `You may not answer in this home. ${AT_TERMINAL}`, again: true },
  not_operator: { text: `You may not answer here. ${AT_TERMINAL}`, again: false },
  login_stale: { text: "Your login is too old.", again: true },
  cross_site: { text: RELOAD, again: true },
  media_type: { text: RELOAD, again: true },
  body: { text: RELOAD, again: true },
  proof: { text: RELOAD, again: true },
  rate: { text: "Too fast. Wait a moment.", again: true },
  unavailable: { text: "Not sent. Try again.", again: true },
}
const LIST_IS_OLD = ["unknown", "not_offered"]

export function failedOf(error: unknown): Said {
  if (error instanceof AnswerRefused) {
    const said = REFUSED[error.state] ?? { text: "Not sent. Try again.", again: true }
    return error.login === null ? said : { ...said, login: error.login }
  }
  if (error instanceof PasskeyError || (error as { name?: string }).name === "NotAllowedError") {
    return { text: "Not signed. Nothing was sent.", again: true }
  }
  // fetch's own failure ("Failed to fetch"): the request may or may not have arrived
  if (error instanceof TypeError) return { text: "No word from the console. Try again.", again: true }
  return { text: error instanceof Error ? error.message : String(error), again: true }
}

/** Whether the list the page holds is behind the server's. */
export const listIsOld = (error: unknown): boolean => error instanceof AnswerRefused && LIST_IS_OLD.includes(error.state)
