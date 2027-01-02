// The lights of agents and homes (#1644, RT-6.43 step 16): lit by an event of the fleet stream, and by nothing else.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AgentCard } from "./api/types"
import { LIT_MS, SETTLE_MS, agentLight, happened, homeLights, liveWatch, type Lit } from "./live"
import { sourceText } from "./sourceText"

const card = (over: Partial<AgentCard> = {}): AgentCard => ({
  name: "a", home: "dev", state: "idle", openAsks: 0, helloAt: 90_000, lastPostAt: null, ownOrTrusted: true, postMark: 100,
  ...over,
} as AgentCard)

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

/** A watch on a read bus whose first snapshot has settled; `shown` is what it said, each time. */
function settled(...cards: AgentCard[]) {
  const shown: string[][] = []
  const watch = liveWatch((lit: Lit) => { shown.push([...lit]) })
  watch.reads(true)
  watch.take({ type: "snapshot", cards })
  vi.advanceTimersByTime(SETTLE_MS)
  return { watch, shown }
}

describe("what lights an agent", () => {
  it("is a post, an ask, an answer or another state", () => {
    expect(happened(card(), card({ postMark: 101 }))).toBe(true)
    expect(happened(card({ postMark: null }), card())).toBe(true)          // its first post
    expect(happened(card(), card({ openAsks: 1 }))).toBe(true)
    expect(happened(card({ openAsks: 1 }), card())).toBe(true)
    expect(happened(card(), card({ state: "working" }))).toBe(true)
    expect(happened(card({ state: "offline" }), card())).toBe(true)
  })

  it("is nothing else on the card, and no value that only became known", () => {
    expect(happened(card(), card({ task: "t", ctx: 40, model: "m", crown: true, home: "ops", lastPostAt: 5 }))).toBe(false)
    expect(happened(card({ openAsks: null }), card({ openAsks: 2 }))).toBe(false)
    expect(happened(card(), card({ openAsks: null, postMark: null }))).toBe(false)
  })

  it("is not falling silent: the card tells no goodbye from a lost connection", () => {
    expect(happened(card(), card({ state: "offline" }))).toBe(false)
  })

  it("is not leaving: the goodbye is a post, and its asks end with it", () => {
    expect(happened(card({ openAsks: 1 }), card({ state: "offline", postMark: 101, openAsks: 0 }))).toBe(false)
  })

  it("is no post that only became known: made before the agent's bus started, or nobody can say", () => {
    expect(happened(card({ postMark: null }), card({ postMark: 90 }))).toBe(true)
    expect(happened(card({ postMark: null }), card({ postMark: 89 }))).toBe(false)
    expect(happened(card({ postMark: null, helloAt: null }), card())).toBe(false)
  })

  it("is the first post also of an agent whose host's clock runs ahead", () => {
    // its bus start is bounded by each presence's own time, so it moves past the post with the one that states it
    const before = card({ postMark: null, helloAt: 100_300 })
    expect(happened(before, card({ postMark: 100, helloAt: 100_900 }))).toBe(true)
    expect(happened(before, card({ postMark: 99, helloAt: 100_900 }))).toBe(false)
  })

  it("never counts for another owner's agent, nor for one whose owner has just become known", () => {
    const now = card({ state: "working", postMark: 101, openAsks: 1 })
    expect(happened(card({ ownOrTrusted: false }), { ...now, ownOrTrusted: false })).toBe(false)
    expect(happened(card({ ownOrTrusted: false, postMark: null }), now)).toBe(false)
    expect(happened(card({ ownOrTrusted: undefined }), { ...now, ownOrTrusted: undefined })).toBe(false)
  })
})

describe("the watch", () => {
  it("lights once per event and goes out by itself", () => {
    const { watch, shown } = settled(card())
    watch.take({ type: "card", card: card({ postMark: 101 }) })
    expect(shown).toEqual([["a"]])
    expect(LIT_MS).toBe(1_500)
    vi.advanceTimersByTime(LIT_MS - 1)
    expect(shown).toEqual([["a"]])
    vi.advanceTimersByTime(1)
    expect(shown).toEqual([["a"], []])
    vi.advanceTimersByTime(60 * 60_000)
    expect(shown).toHaveLength(2)
  })

  it("makes one steady light of many events", () => {
    const { watch, shown } = settled(card())
    for (let i = 1; i <= 20; i++) {
      watch.take({ type: "card", card: card({ postMark: 100 + i }) })
      vi.advanceTimersByTime(LIT_MS / 2)
    }
    expect(shown).toEqual([["a"]])
    vi.advanceTimersByTime(LIT_MS)
    expect(shown).toEqual([["a"], []])
  })

  it("lights nothing for a page that opens: not the snapshots, not the rest of the replay", () => {
    const shown: Lit[] = []
    const watch = liveWatch((lit) => { shown.push(lit) })
    watch.take({ type: "snapshot", cards: [] })
    watch.reads(true)
    watch.take({ type: "snapshot", cards: [card({ state: "offline", postMark: null })] })
    watch.take({ type: "snapshot", cards: [card()] })
    watch.take({ type: "card", card: card({ state: "working", postMark: 101 }) })
    watch.take({ type: "card", card: card({ name: "b" }) })
    vi.advanceTimersByTime(60_000)
    expect(shown).toEqual([])
  })

  it("lights nothing after a reconnect for what changed in between", () => {
    const { watch, shown } = settled(card())
    watch.reads(false)
    watch.take({ type: "card", card: card({ state: "working" }) })         // the bus is not read
    watch.reads(true)
    watch.take({ type: "snapshot", cards: [card({ state: "waiting", postMark: 150 })] })
    watch.take({ type: "card", card: card({ postMark: 151 }) })            // the rest of the replay
    vi.advanceTimersByTime(SETTLE_MS)
    watch.take({ type: "card", card: card({ postMark: 151, task: "t" }) }) // the same post again
    expect(shown).toEqual([])
    watch.take({ type: "card", card: card({ postMark: 152 }) })
    expect(shown).toEqual([["a"]])
  })

  it("lights nothing when the bus is read again without a new snapshot", () => {
    const { watch, shown } = settled(card())
    watch.reads(false)
    watch.reads(true)
    watch.take({ type: "card", card: card({ postMark: 101 }) })
    expect(shown).toEqual([])
  })

  it("puts every light out when the bus is lost, and lights none of them again", () => {
    const { watch, shown } = settled(card())
    watch.take({ type: "card", card: card({ postMark: 101 }) })
    watch.reads(false)
    expect(shown).toEqual([["a"], []])
    watch.reads(true)
    vi.advanceTimersByTime(60_000)
    expect(shown).toHaveLength(2)
  })

  it("does not light a post again that a card in between did not state", () => {
    const { watch, shown } = settled(card())
    watch.take({ type: "card", card: card({ postMark: null }) })
    watch.take({ type: "card", card: card() })
    expect(shown).toEqual([])
    watch.take({ type: "card", card: card({ postMark: null }) })
    watch.take({ type: "card", card: card({ postMark: 101 }) })
    expect(shown).toEqual([["a"]])
  })

  it("takes an agent that left and came back as new", () => {
    const { watch, shown } = settled(card())
    watch.take({ type: "drop", name: "a" })
    watch.take({ type: "card", card: card({ postMark: 101 }) })
    expect(shown).toEqual([])
  })
})

describe("whose light it is", () => {
  it("is off or lit for own and trusted agents, none for others", () => {
    expect(agentLight(card(), new Set(["a"]))).toBe("lit")
    expect(agentLight(card(), new Set())).toBe("off")
    expect(agentLight(card({ ownOrTrusted: false }), new Set(["a"]))).toBe("none")
    expect(agentLight(null, new Set(["a"]))).toBe("none")
  })

  it("a home counts only own and trusted agents", () => {
    const cards = [card(), card({ name: "b" }), card({ name: "x", ownOrTrusted: false }),
      card({ name: "y", home: "theirs", ownOrTrusted: false }), card({ name: "c", home: "ops" })]
    expect([...homeLights(cards, new Set(["x", "y"]))]).toEqual([["dev", "off"], ["ops", "off"]])
    expect([...homeLights(cards, new Set(["a", "x"]))]).toEqual([["dev", "lit"], ["ops", "off"]])
  })
})

describe("the light's colour", () => {
  const luminance = (hex: string) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0)

  it("has a contrast of at least 3:1 on the light theme's grounds", () => {
    const css = sourceText("app.css")
    // the first of each name is the light theme's
    const colour = (name: string) => new RegExp(`--${name}: (#[0-9a-f]{6});`).exec(css)?.[1] ?? ""
    for (const ground of ["surface", "bg", "idle-bg", "accent-soft"]) {
      expect((luminance(colour(ground)) + 0.05) / (luminance(colour("blip")) + 0.05), ground).toBeGreaterThanOrEqual(3)
    }
  })
})

describe("the light's motion", () => {
  const css = sourceText("app.css") + sourceText("ui/GraphView.css")
  const rules = [...css.replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]*(?:\.led|graph__edge--lit|graph__edge--coordinates)[^{}]*)\{([^}]*)\}/g)]

  it("is a transition, which no element runs when it appears: never a keyframe animation", () => {
    expect(rules.length).toBeGreaterThan(5)
    for (const [, selector, body] of rules) expect(`${selector}${body}`).not.toMatch(/animation/)
    expect(css).not.toMatch(/@starting-style/)
  })

  it("is none with prefers-reduced-motion: the lit mark stands still", () => {
    expect(css).toMatch(/prefers-reduced-motion: reduce\) \{\s*\.led \{ transition: none; \}/)
    expect(css).toMatch(/prefers-reduced-motion: reduce\) \{[^@]*\.react-flow__edge-path \{ transition: none !important; \}/)
  })
})
