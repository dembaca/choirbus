// The posts of an agent or a home (#1644, RT-6.43 step 17): the number of the last 24 hours and the last
// hour's curve, as the presences state them. It changes when a card does and has no motion of its own.
import { useContext } from "react"
import { MessageSquare } from "lucide-react"
import type { AgentCard } from "../api/types"
import { LiveContext } from "./BusReading"

/** `known` of `of` own or trusted agents on the bus state a number. */
export interface Posts { posts: number; curve: readonly number[]; known: number; of: number }

const counts = (card: AgentCard): boolean => card.ownOrTrusted === true && card.state !== "offline"

/** An agent's posts; null for one that states none, is offline or is another person's. */
export function agentPosts(card: AgentCard | null): Posts | null {
  const posts = card?.posts24h ?? null
  return card === null || posts === null || !counts(card) ? null : { posts, curve: card.postCurve ?? [], known: 1, of: 1 }
}

/** The posts of each home: the sum over its own and trusted agents that are on the bus, whatever the list's
 * scope and search hold; a home where none states a number has no entry. */
export function homePosts(cards: readonly AgentCard[]): ReadonlyMap<string, Posts> {
  const homes = new Map<string, Posts>()
  for (const card of cards) {
    if (!card.home || !counts(card)) continue
    const sum = homes.get(card.home) ?? { posts: 0, curve: [], known: 0, of: 0 }
    const own = agentPosts(card)
    homes.set(card.home, {
      posts: sum.posts + (own?.posts ?? 0), known: sum.known + (own ? 1 : 0), of: sum.of + 1,
      curve: own ? own.curve.map((n, i) => n + (sum.curve[i] ?? 0)) : sum.curve,
    })
  }
  for (const [home, { known }] of homes) if (known === 0) homes.delete(home)
  return homes
}

/** The posts of all homes together, for the fullscreen graph's head (#1878); null where no home states any. */
export function allPosts(cards: readonly AgentCard[]): Posts | null {
  const homes = [...homePosts(cards).values()]
  if (homes.length === 0) return null
  return homes.reduce((sum, home) => ({
    posts: sum.posts + home.posts, known: sum.known + home.known, of: sum.of + home.of,
    curve: Array.from({ length: Math.max(sum.curve.length, home.curve.length) }, (_, i) => (sum.curve[i] ?? 0) + (home.curve[i] ?? 0)),
  }))
}

/** The points of the curve in a box of 62 by 18, the highest value at the top. */
export function points(curve: readonly number[]): [number, number][] {
  const top = Math.max(1, ...curve)
  return curve.map((n, i) => [2 + (i * 58) / Math.max(1, curve.length - 1), 16 - (n / top) * 13])
}

function Spark({ curve }: { curve: readonly number[] }) {
  const at = points(curve)
  if (at.length === 0) return null
  const line = at.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ")
  const [x, y] = at[at.length - 1]
  return (
    <svg className="spark" width="62" height="18" role="img" aria-label="posts in the last hour">
      <polygon points={`2,17 ${line} 60,17`} fill="currentColor" opacity=".13" />
      <polyline points={line} fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
      <circle cx={x.toFixed(1)} cy={y.toFixed(1)} r="2" fill="currentColor" />
    </svg>
  )
}

/** Nothing while the bus is not read: a number would be an old one. `bare` leaves the curve of
 * the last hour out, where the line has room for the number only (the condensed list). */
export function PostCount({ of: it, bare = false }: { of: Posts | null | undefined; bare?: boolean }) {
  const live = useContext(LiveContext)
  if (!live || !it) return null
  return (
    <span className="count"
      title={"posts today · last hour" + (it.known < it.of ? ` · ${it.known} of ${it.of} agents` : "")}>
      {!bare && <Spark curve={it.curve} />}
      <span><MessageSquare size={13} aria-hidden="true" /> <b>{it.posts}</b> today</span>
    </span>
  )
}
