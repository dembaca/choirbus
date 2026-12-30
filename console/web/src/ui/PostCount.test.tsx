// The posts of agents and homes (#1644, RT-6.43 step 17).
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { AgentCard } from "../api/types"
import { sourceText } from "../sourceText"
import { LiveContext } from "./BusReading"
import { PostCount, agentPosts, homePosts, points } from "./PostCount"

const curve = (last: number) => [...Array<number>(11).fill(0), last]
const card = (over: Partial<AgentCard> = {}): AgentCard => ({
  name: "a", home: "dev", state: "idle", ownOrTrusted: true, posts24h: 5, postCurve: curve(2), ...over,
} as AgentCard)

describe("whose posts count", () => {
  it("are an own or trusted agent's that is on the bus and states them; none is a number, unknown is not", () => {
    expect(agentPosts(card())).toMatchObject({ posts: 5, curve: curve(2) })
    expect(agentPosts(card({ posts24h: 0, postCurve: curve(0) }))).toMatchObject({ posts: 0 })
    expect(agentPosts(card({ posts24h: null, postCurve: null }))).toBeNull()
    expect(agentPosts(card({ posts24h: undefined }))).toBeNull()
    expect(agentPosts(card({ state: "offline" }))).toBeNull()
    expect(agentPosts(card({ ownOrTrusted: false }))).toBeNull()
  })

  it("a home sums them, without the offline and other people's, and says of how many", () => {
    const homes = homePosts([card(), card({ name: "b", posts24h: 7, postCurve: curve(1) }),
      card({ name: "gone", state: "offline", posts24h: 100 }), card({ name: "x", ownOrTrusted: false, posts24h: 100 }),
      card({ name: "old", posts24h: null, postCurve: null }), card({ name: "c", home: "ops", posts24h: null })])
    expect([...homes]).toEqual([["dev", { posts: 12, curve: curve(3), known: 2, of: 3 }]])
  })
})

describe("the counter", () => {
  const html = (live: boolean, of = homePosts([card()]).get("dev")) => renderToStaticMarkup(
    <LiveContext.Provider value={live}><PostCount of={of} /></LiveContext.Provider>)

  it("shows the number and the curve, a flat one for a quiet hour", () => {
    expect(html(true)).toContain("<b>5</b> today")
    expect(html(true)).toContain('title="posts today · last hour"')
    expect(html(true)).toContain('<circle cx="60.0" cy="3.0"')
    expect(points(curve(0)).every(([, y]) => y === 16)).toBe(true)
    expect(html(true, { posts: 9, curve: curve(1), known: 1, of: 2 })).toContain("last hour · 1 of 2 agents")
  })

  it("is hidden while the bus is not read, not greyed out", () => {
    expect(html(false)).toBe("")
  })

  it("has no motion of its own", () => {
    const rules = [...sourceText("app.css").matchAll(/[^{}]*\.(?:count|spark)[^{}]*\{[^}]*\}/g)]
    expect(rules.length).toBeGreaterThan(1)
    for (const [rule] of rules) expect(rule).not.toMatch(/animation|transition/)
  })
})
