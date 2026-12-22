// Waiting for a person's anchor after the login (RT-6.43 step 2): /v1/me is asked again on a plan.
import { useEffect, type Dispatch, type SetStateAction } from "react"
import type { ConsoleApi, Operator } from "./api/types"

/** How often and how often at most the page asks `/v1/me` again while a person's anchor is
 * missing. An operator's anchor comes with the login's own record on the console's NATS
 * reading, up to 30 s after the login: every 5 s for a minute. A person outside the operators
 * group has no such record: the server asks the login service for it at most once a minute
 * (`_learn_anchor_of`, DIRECTORY_EVERY_SEC), so asking more often only repeats the answer:
 * every 30 s for five minutes. */
export interface AnchorPlan { every: number, tries: number }
export const OPERATOR_PLAN: AnchorPlan = { every: 5_000, tries: 12 }
export const PERSON_PLAN: AnchorPlan = { every: 30_000, tries: 10 }

/** The plan for this `/v1/me`, or null when no anchor is to be waited for: the anchor is
 * there, nothing was read yet, or the Manage page is off for a person outside the operators
 * (no login service to ask: it would never come). */
export function anchorPlan(me: Operator | null): AnchorPlan | null {
  if (me === null || me.anchor) return null
  if (me.operator !== false) return OPERATOR_PLAN
  return me.homes === true ? PERSON_PLAN : null
}

/** An answer of `/v1/me` that came while the page already knew the person's anchor keeps it:
 * an older read (the page's first, a retry of it) may come late and say none. Another login's
 * answer is taken as it is. */
export function keepAnchor(prev: Operator | null, next: Operator): Operator {
  if (next.anchor || !prev?.anchor || prev.username !== next.username) return next
  return { ...next, anchor: prev.anchor }
}

/** A pause that ends with the page: its timer is cleared when `signal` aborts. */
export function pause(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) { resolve(); return }
    const done = () => { clearTimeout(timer); signal.removeEventListener("abort", done); resolve() }
    const timer = setTimeout(done, ms)
    signal.addEventListener("abort", done)
  })
}

/** Asks `/v1/me` again every `plan.every` ms, at most `plan.tries` times, and hands each answer
 * to `onMe` until one carries the anchor. A failed read is skipped (the first read reports
 * errors); `signal` stops it, and its pending timer, with the page. */
export async function waitForAnchor(api: Pick<ConsoleApi, "me">, onMe: (me: Operator) => void,
                                    signal: AbortSignal, plan: AnchorPlan = OPERATOR_PLAN,
                                    sleep: (ms: number, signal: AbortSignal) => Promise<void> = pause): Promise<void> {
  for (let i = 0; i < plan.tries; i++) {
    await sleep(plan.every, signal)
    if (signal.aborted) return
    try {
      const me = await api.me()
      if (signal.aborted) return
      onMe(me)
      if (me.anchor) return
    } catch { /* passing: the next try, or today's line stays */ }
  }
}

/** The page's side of waitForAnchor: runs while `anchorPlan(me)` names a plan, and takes the
 * first answer that carries an anchor. */
export function useAnchorWait(api: Pick<ConsoleApi, "me">, me: Operator | null,
                              setMe: (me: Operator) => void): void {
  const plan = anchorPlan(me)
  const every = plan?.every
  const tries = plan?.tries
  useEffect(() => {
    if (every === undefined || tries === undefined) return
    const stop = new AbortController()
    void waitForAnchor(api, (who) => { if (who.anchor) setMe(who) }, stop.signal, { every, tries })
    return () => { stop.abort() }
  }, [api, every, tries, setMe])
}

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
