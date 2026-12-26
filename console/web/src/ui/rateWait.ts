// The console's own limit of signed sends (429 `rate`, RT-6.52 step 10c, #1603): the Manage page waits and sends
// the same signed record to the homes still without it. No new gesture: the envelope goes out unchanged.
import { useEffect, useRef } from "react"
import type { Operator } from "../api/types"
import type { Note } from "./useApprovals"

/** How long the page waits before the same home again, and how often in a row: together past the server's minute. */
export const RATE_WAIT_MS = 10_000
export const RATE_TRIES = 7
export const WAITING = "Waiting to send…"

/** What one round may wait with. `left` aborts when the page is left; `freshUntil` is the end of the login's
 * 10 minutes in ms (unknown: undefined); `say` shows and clears the waiting state; `still` is asked after each wait,
 * before the record goes out again, and throws where it must not any more. */
export interface Waiting {
  left: AbortSignal; freshUntil: number | undefined; say: (waiting: boolean) => void; still?: () => Promise<void>
}

/** Waits once. False where nothing more is to be sent: the page was left, or the wait would end past the login's
 * 10 minutes or the record's `exp` (seconds). */
export function pause(w: Waiting, exp: number): Promise<boolean> {
  const end = Math.min(w.freshUntil ?? Infinity, exp * 1000)
  if (w.left.aborted || Date.now() + RATE_WAIT_MS >= end) return Promise.resolve(false)
  w.say(true)
  return new Promise((done) => {
    const finish = (again: boolean): void => {
      clearTimeout(timer)
      w.left.removeEventListener("abort", leave)
      w.say(false)
      done(again)
    }
    const leave = (): void => { finish(false) }
    const timer = setTimeout(() => { finish(true) }, RATE_WAIT_MS)
    w.left.addEventListener("abort", leave)
  })
}

/** The `Waiting` of a hook's rounds: it ends with the component that holds it. */
export function useWaiting(setNote: (n: Note | null) => void): (me: Operator) => Waiting {
  const left = useRef(new AbortController())
  useEffect(() => {
    if (left.current.signal.aborted) left.current = new AbortController() // StrictMode runs an effect twice
    return () => { left.current.abort() }
  }, [])
  return (me) => ({
    left: left.current.signal, freshUntil: me.loginFreshUntil,
    say: (waiting) => { setNote(waiting ? { text: WAITING, login: null } : null) },
  })
}
