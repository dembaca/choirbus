// The light of an agent and of a home (#1644, RT-6.43 step 16): it is lit for a moment when the fleet
// stream shows that something happened, and by nothing else. A snapshot, a reconnect, a page that opens
// and a filter are no events.
import { useCallback, useEffect, useRef, useState } from "react"
import type { AgentCard, FleetEvent } from "./api/types"

/** How long a light stays on after the last event: several events within it are one light, no blinking. */
export const LIT_MS = 1_500
/** After a snapshot, and once the bus is read again, what comes is still the replay of what was: it is
 * taken as known and lights nothing. */
export const SETTLE_MS = 5_000

/** The names of the agents that are lit. */
export type Lit = ReadonlySet<string>

/** `none`: no light at all, an agent that is neither the person's own nor trusts them, or a home without one. */
export type Light = "lit" | "off" | "none"

/** States an agent also gets by saying nothing: no event of its own brings them for sure. */
const QUIET: readonly string[] = ["offline", "silent"]

/** Whether the newer card states a post the one before did not have. An agent's first presences may state no
 * post although it has one (its server does not know the home's id yet): after none, only a post made since
 * its bus started is new. The post's time is the stream's, `helloAt` the host's, which may run ahead: that of the
 * card before is then the time of the presence without a post, and what was made after it is new. Whole seconds. */
function posted(was: AgentCard, now: AgentCard): boolean {
  const [before, post] = [was.postMark ?? null, now.postMark ?? null]
  if (post === null || post === before) return false
  return before !== null || (was.helloAt !== null && post * 1000 + 999 >= was.helloAt)
}

/** Whether the change from one card to the next of an own or trusted agent says that something happened:
 * a post in its home, an ask or an answer (its count of open asks), or another state. Nothing on a card
 * that is offline: an agent that leaves says goodbye with a post. */
export function happened(was: AgentCard, now: AgentCard): boolean {
  if (was.ownOrTrusted !== true || now.ownOrTrusted !== true || now.state === "offline") return false
  const asks = now.openAsks
  return posted(was, now)
    || (asks !== null && was.openAsks !== null && asks !== was.openAsks)
    || (now.state !== was.state && !QUIET.includes(now.state))
}

/** Watches the fleet stream and says which agents are lit, only when that changes. */
export function liveWatch(show: (lit: Lit) => void) {
  let known = new Map<string, AgentCard>()
  let reading = false
  let settled = 0
  const until = new Map<string, number>()
  let timer: ReturnType<typeof setTimeout> | undefined

  const say = () => { show(new Set(until.keys())) }
  const settle = () => { settled = Date.now() + SETTLE_MS }
  const putOut = () => {
    const now = Date.now()
    const due = [...until].filter(([, end]) => end <= now)
    for (const [name] of due) until.delete(name)
    if (due.length > 0) say()
    wait()
  }
  function wait() {
    clearTimeout(timer)
    if (until.size > 0) timer = setTimeout(putOut, Math.max(0, Math.min(...until.values()) - Date.now()))
  }
  /** The card as the next one is compared with it: a post once stated stays known while a card states none. */
  const marked = (card: AgentCard): AgentCard =>
    ({ ...card, postMark: card.postMark ?? known.get(card.name)?.postMark })
  const light = (name: string) => {
    const lit = until.has(name)
    until.set(name, Date.now() + LIT_MS)
    if (!lit) say()
    wait()
  }

  return {
    take(event: FleetEvent): void {
      if (event.type === "snapshot") {
        known = new Map(event.cards.map((c) => [c.name, marked(c)]))
        settle()
      } else if (event.type === "drop") {
        known.delete(event.name)
      } else if (event.type === "card") {
        const was = known.get(event.card.name)
        known.set(event.card.name, marked(event.card))
        if (reading && Date.now() >= settled && was && happened(was, event.card)) light(event.card.name)
      }
    },
    /** Whether the bus is read and the stream stands; without it every light is out at once. */
    reads(on: boolean): void {
      if (on === reading) return
      reading = on
      if (on) { settle(); return }
      clearTimeout(timer)
      if (until.size > 0) { until.clear(); say() }
    },
  }
}

/** The lit agents, and what to hand each event of the fleet stream to. */
export function useLive(on: boolean): { lit: Lit; take: (event: FleetEvent) => void } {
  const [lit, setLit] = useState<Lit>(() => new Set())
  const kept = useRef<ReturnType<typeof liveWatch> | null>(null)
  kept.current ??= liveWatch(setLit)
  const watch = kept.current
  useEffect(() => {
    watch.reads(on)
    return () => { watch.reads(false) }
  }, [watch, on])
  return { lit, take: useCallback((event: FleetEvent) => { watch.take(event) }, [watch]) }
}

export function agentLight(card: AgentCard | null | undefined, lit: Lit | undefined): Light {
  if (card?.ownOrTrusted !== true) return "none"
  return lit?.has(card.name) ? "lit" : "off"
}

/** The light of each home that is the home of an own or trusted agent; any other home has none. */
export function homeLights(cards: readonly AgentCard[], lit: Lit | undefined): ReadonlyMap<string, Light> {
  const homes = new Map<string, Light>()
  for (const card of cards) {
    const light = agentLight(card, lit)
    if (light === "none" || !card.home || homes.get(card.home) === "lit") continue
    homes.set(card.home, light)
  }
  return homes
}
