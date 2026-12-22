import { useEffect, useState } from "react"
import type { ConsoleApi, JoinPending as Waiting } from "../api/types"
import { since } from "../clock"
import { useNow } from "./TrustParts"
import "./JoinPending.css"

/** How often the console asks again while it is open: a host renews its entry every 2 minutes. */
export const POLL_MS = 15_000
export const SAID_TEXT = "Host and project are what the agent says about itself: compare them with your terminal."
export const CODE_TEXT = "Type the code from your terminal; type anything there if you do not see it."

/** "1 agent waits to join", "2 agents wait to join". */
export function headline(n: number): string {
  return n === 1 ? "1 agent waits to join" : `${n} agents wait to join`
}

/** "Waiting to join" at the top of the Asks page: the rows and the button, from what the console
 * answered; nothing while none waits. Not an ask: it has no answer buttons. */
export function JoinPendingView({ waiting, now }: { waiting: Waiting | null; now: number }) {
  if (waiting === null || waiting.entries.length === 0) return null
  return (
    <section className="joinpending" aria-label="Agents waiting to join">
      <h2 className="joinpending__head">Waiting to join</h2>
      <ul className="joinpending__list">
        {waiting.entries.map((e) => (
          <li key={e.key} className="joinpending__row">
            <span className="joinpending__what">{e.host} · {e.project} · {e.harness}</span>
            <span className="joinpending__muted">home {e.home}, from {e.source}, {since(e.at, now)} ago</span>
          </li>
        ))}
      </ul>
      {waiting.sign_in !== null && (
        <a className="joinpending__button" href={waiting.sign_in} target="_blank" rel="noopener noreferrer">Sign in</a>
      )}
      <p className="joinpending__note">{SAID_TEXT} {CODE_TEXT}</p>
    </section>
  )
}

/** The one line on the Agents page; nothing while none waits. */
export function JoinHint({ count, onShow }: { count: number; onShow: () => void }) {
  if (count === 0) return null
  return (
    <p className="joinhint">
      <span>{headline(count)}</span>
      <button type="button" className="linkish joinhint__show" onClick={onShow}>Show on Asks</button>
    </p>
  )
}

/**
 * The logins that wait for the person (ADR-040 point 3.3): what each host announced, never a
 * link or a code. "Sign in" opens the console's own login page for devices; the code comes from
 * the person's terminal. The one poll of the app, on every view (the top bar's badge needs it)
 * while `on` (the person has those views):
 * null when the console has no route or the read failed.
 */
export function useJoinPending(api: ConsoleApi, on: boolean): { waiting: Waiting | null; count: number; now: number } {
  const [waiting, setWaiting] = useState<Waiting | null>(null)
  const now = useNow(POLL_MS)
  useEffect(() => {
    if (!on) return
    let live = true
    api.joinPending().then((w) => { if (live) setWaiting(w) }).catch(() => { if (live) setWaiting(null) })
    return () => { live = false }
  }, [api, on, now])
  return { waiting, count: waiting?.entries.length ?? 0, now }
}
