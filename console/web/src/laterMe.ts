// What the page waits for from `/v1/me` after the login: the person's anchor (anchorWait.ts) and
// a member's right to answer (#1341).
import { useEffect, type Dispatch, type SetStateAction } from "react"
import { keepAnchor, useAnchorWait } from "./anchorWait"
import type { ConsoleApi, Operator } from "./api/types"

/** How often the page asks `/v1/me` again for a member who may not answer yet. */
export const ANSWER_RIGHT_EVERY = 30_000

/** A member's right to answer can come after the page loaded (#1341): her reader's own record
 * arrives late, or her first agent starts only then. While `/v1/me` says "none" it is asked
 * again every 30 s. A failed read is skipped. */
export function useAnswerRightWait(api: Pick<ConsoleApi, "me">, me: Operator | null,
                                   setMe: Dispatch<SetStateAction<Operator | null>>): void {
  // a member only: the server says "none" to an operator without the right too
  const on = me?.memberView === true && me.memberAnswers === "none"
  useEffect(() => {
    if (!on) return
    let gone = false
    const timer = setInterval(() => {
      api.me().then((who) => { if (!gone) setMe((prev) => keepAnchor(prev, who)) }, () => {})
    }, ANSWER_RIGHT_EVERY)
    return () => { gone = true; clearInterval(timer) }
  }, [api, on, setMe])
}

/** What the page waits for from `/v1/me` after the login: the person's anchor, and a member's
 * right to answer. */
export function useLaterMe(api: Pick<ConsoleApi, "me">, me: Operator | null,
                           setMe: Dispatch<SetStateAction<Operator | null>>): void {
  useAnchorWait(api, me, setMe)
  useAnswerRightWait(api, me, setMe)
}
