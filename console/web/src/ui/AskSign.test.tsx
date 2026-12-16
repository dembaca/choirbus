import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

// No DOM and no testing library here: the three hooks useAnswerSign reaches (useContext, useState,
// useEffect) are a tiny stand-in that keeps state between calls and runs the effects once.
const h = vi.hoisted(() => ({
  ctx: null as unknown, slots: [] as unknown[], at: 0, effects: [] as (() => unknown)[], rerender: () => {},
}))
vi.mock("react", async (orig) => ({
  ...(await orig<typeof import("react")>()),
  useContext: () => h.ctx,
  useState: (init: unknown) => {
    const i = h.at++
    if (!(i in h.slots)) h.slots[i] = init
    return [h.slots[i], (v: unknown) => { h.slots[i] = v; h.rerender() }]
  },
  useEffect: (fn: () => unknown) => { h.effects.push(fn) },
}))

import type { Ask } from "../api/types"
import { useAnswerSign, type Signer } from "./AskSign"

const ask = (cls?: "effect" | "host"): Ask => ({
  id: "n1:dev:2105", home: "dev", by: "a", need: "Merge #118?", kind: "approval", human: "dion", at: 0, end: "open",
  forMe: true, mayAnswer: true, agentGone: false, threadId: "n1:dev:2105", answers: ["go", "no-go"], cardSha256: "a".repeat(64),
  ...(cls ? { typed: { class: cls, action: "merge", object: "o/r#118", scope: "PR 118", agent: "nats-dion-abc" } } : {}),
} as unknown as Ask)

type Result = ReturnType<typeof useAnswerSign>
/** Render the hook with `signer` as the context value; `current()` is the latest result. */
function renderSign(a: Ask, signer: Signer | null) {
  h.ctx = signer; h.slots = []; h.effects = []
  let result!: Result
  const run = () => { h.at = 0; result = useAnswerSign(a) }
  let first = true
  h.rerender = () => { if (!first) run() }
  run()
  first = false
  for (const e of h.effects) e()
  return { current: () => result }
}
const settle = () => new Promise((r) => setTimeout(r, 0))

const store = new Map<string, string>()
beforeEach(() => {
  store.clear()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v) },
  })
})
afterEach(() => { vi.unstubAllGlobals() })

const KEY_SLOT = "choirbus.approve.key.dion"
const signer = (): Signer & { proof: ReturnType<typeof vi.fn> } => ({
  anchor: "dion",
  proof: vi.fn(async () => "PROOF"),
  keys: async () => [{ credential_id: "K1", label: "one" }, { credential_id: "K2", label: "two" }] as never,
})

describe("RT-6.56 the answer box's signing (useAnswerSign)", () => {
  it("an ask without a class has no sign, whatever the context holds", () => {
    expect(renderSign(ask(), null).current().sign).toBeNull()
    expect(renderSign(ask(), signer()).current().sign).toBeNull()
  })

  it("a classed ask without a signer refuses a yes and lets a no-go through", async () => {
    const { sign } = renderSign(ask("effect"), null).current()
    await expect(sign!("go", "c".repeat(64))).rejects.toThrow("your login's anchor is not known yet")
    expect(await sign!("no", "c".repeat(64))).toBeNull()
  })

  it("a host ask picks the first listed key, else the remembered one, and signs with the chosen", async () => {
    const s = signer()
    const r = renderSign(ask("host"), s)
    await settle()
    expect(r.current().pick?.value).toBe("K1")
    r.current().pick!.onPick("K2")
    expect(store.get(KEY_SLOT)).toBe("K2")
    expect(r.current().pick?.value).toBe("K2")
    await r.current().sign!("go", "d".repeat(64))
    expect(s.proof).toHaveBeenCalledWith(expect.objectContaining({ id: "n1:dev:2105" }), "go", "d".repeat(64), "K2")

    store.set(KEY_SLOT, "K2")
    const again = renderSign(ask("host"), signer())
    await settle()
    expect(again.current().pick?.value).toBe("K2")
  })

  it("a host ask signs with the first listed key by default", async () => {
    const s = signer()
    const r = renderSign(ask("host"), s)
    await settle()
    await r.current().sign!("go", "d".repeat(64))
    expect(s.proof).toHaveBeenCalledWith(expect.anything(), "go", "d".repeat(64), "K1")
  })
})
