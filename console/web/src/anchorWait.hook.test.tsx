import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { Operator } from "./api/types"

// Effects do not run when rendering to a string: collect them, then run them by hand.
const effects: (() => void | (() => void))[] = []
vi.mock("react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react")>()
  return { ...actual, useEffect: (fn: () => void | (() => void)) => { effects.push(fn) } }
})
const { useAnchorWait } = await import("./anchorWait")
const { useAnswerRightWait } = await import("./laterMe")
const { useWaiting } = await import("./ui/rateWait")

const who = (over: Partial<Operator> = {}): Operator => ({ username: "ann", displayName: "ann", groups: [],
  build: { version: null, revision: null }, ...over })

/** Renders the hook for `me`, runs its effect, and says how many /v1/me reads it makes after `ms`. */
async function reads(me: Operator | null, ms: number, close = false): Promise<number> {
  let asked = 0
  const api = { me: async () => { asked++; return who() } }
  effects.length = 0
  const Probe = () => { useAnchorWait(api, me, () => {}); return null }
  renderToStaticMarkup(<Probe />)
  const stops = effects.map((e) => e())
  if (close) stops.forEach((stop) => { if (typeof stop === "function") stop() })
  await vi.advanceTimersByTimeAsync(ms)
  stops.forEach((stop) => { if (typeof stop === "function") stop() })
  return asked
}

afterEach(() => { vi.useRealTimers() })

describe("useAnchorWait", () => {
  it("asks an operator without an anchor every 5 s", async () => {
    vi.useFakeTimers()
    expect(await reads(who({ operator: true }), 11_000)).toBe(2)
  })

  it("asks a person outside the operators, with the Manage page on, every 30 s", async () => {
    vi.useFakeTimers()
    expect(await reads(who({ operator: false, homes: true }), 65_000)).toBe(2)
  })

  it("does not ask a person outside the operators without the Manage page, nor before /v1/me was read", async () => {
    vi.useFakeTimers()
    expect(await reads(who({ operator: false, homes: false }), 120_000)).toBe(0)
    expect(await reads(null, 120_000)).toBe(0)
    expect(await reads(who({ operator: true, anchor: "dembaca" }), 120_000)).toBe(0)
  })

  it("asks no more once the page closed", async () => {
    vi.useFakeTimers()
    expect(await reads(who({ operator: true }), 60_000, true)).toBe(0)
  })
})

describe("useAnswerRightWait (#1341)", () => {
  /** The values of `memberAnswers` the page holds after `ms`, the server saying `later`. */
  async function held(me: Operator, later: Operator["memberAnswers"], ms: number) {
    let asked = 0
    let now: Operator | null = me
    const api = { me: async () => { asked++; return who({ memberAnswers: later }) } }
    effects.length = 0
    const Probe = () => {
      useAnswerRightWait(api, me, (u) => { now = typeof u === "function" ? u(now) : u })
      return null
    }
    renderToStaticMarkup(<Probe />)
    const stops = effects.map((e) => e())
    await vi.advanceTimersByTimeAsync(ms)
    stops.forEach((stop) => { if (typeof stop === "function") stop() })
    await vi.advanceTimersByTimeAsync(ms)
    return { asked, right: (now as Operator | null)?.memberAnswers }
  }

  it("asks a member without the right every 30 s and takes the right when it comes", async () => {
    vi.useFakeTimers()
    expect(await held(who({ memberView: true, memberAnswers: "none" }), "yes", 65_000)).toEqual({ asked: 2, right: "yes" })
  })

  it("does not ask a member who has it, nor an operator", async () => {
    vi.useFakeTimers()
    expect(await held(who({ memberView: true, memberAnswers: "yes" }), "none", 65_000)).toEqual({ asked: 0, right: "yes" })
    expect((await held(who({ operator: true, memberAnswers: "none" }), "yes", 65_000)).asked).toBe(0)
  })
})

describe("useWaiting (#1603)", () => {
  it("aborts its rounds' waits when the page that holds it is left", () => {
    effects.length = 0
    let waiting: ReturnType<typeof useWaiting> | undefined
    const Probe = () => { waiting = useWaiting(() => {}); return null }
    renderToStaticMarkup(<Probe />)
    const stops = effects.map((e) => e())
    const signal = waiting?.(who()).left
    expect(signal?.aborted).toBe(false)
    stops.forEach((stop) => { if (typeof stop === "function") stop() })
    expect(signal?.aborted).toBe(true)
  })
})
