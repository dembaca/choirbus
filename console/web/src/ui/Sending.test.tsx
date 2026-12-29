import { beforeEach, describe, expect, it, vi } from "vitest"
import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"

// No DOM and no testing library here: a stand-in for the hooks that keeps state between calls of one
// component function and runs no effects. A render is a call; a click is the button's onClick.
const h = vi.hoisted(() => ({ on: false, slots: [] as unknown[], at: 0 }))
vi.mock("react", async (orig) => {
  const real = await orig<typeof import("react")>()
  const slot = <T,>(init: () => T): [T, number] => {
    const i = h.at++
    if (!(i in h.slots)) h.slots[i] = init()
    return [h.slots[i] as T, i]
  }
  return {
    ...real,
    useState: (init: unknown) => {
      if (!h.on) return real.useState(init)
      const [v, i] = slot(() => init)
      return [v, (next: unknown) => { h.slots[i] = next }]
    },
    useRef: (init: unknown) => h.on ? slot(() => ({ current: init }))[0] : real.useRef(init),
    useEffect: (...a: Parameters<typeof real.useEffect>) => { if (!h.on) real.useEffect(...a) },
    useLayoutEffect: (...a: Parameters<typeof real.useLayoutEffect>) => { if (!h.on) real.useLayoutEffect(...a) },
  }
})

import type { Ask, ConsoleApi, ForeignInfo, Operator, PermissionPrompt } from "../api/types"
import { AnswerView, answerStep, ANSWER_START, type AnswerState, type Outcome } from "./Asks"
import { ForeignBox } from "./ForeignAsk"
import { Answer, useAnswer } from "./PermissionPrompts"
import { Sending } from "./Sending"

type Props = { children?: ReactNode; onClick?: () => void; disabled?: boolean; busy?: boolean; type?: string }
/** Every element of a returned tree, the component's own elements only. */
function walk(node: ReactNode): ReactElement<Props>[] {
  if (Array.isArray(node)) return node.flatMap(walk)
  if (!isValidElement<Props>(node)) return []
  return [node, ...walk(node.props.children)]
}

/** The component called with the kept state: its buttons by label, and whether "Sending…" stands. */
function mount(component: () => ReactNode) {
  h.slots = []
  return () => {
    h.on = true
    h.at = 0
    const all = walk(component())
    h.on = false
    return {
      buttons: new Map(all.filter((e) => e.type === "button").map((e) => [String(e.props.children), e.props])),
      sending: all.some((e) => e.type === Sending && e.props.busy === true),
    }
  }
}
const settle = () => new Promise((r) => setTimeout(r, 0))

/** A call that waits until the test settles it. */
function held<T>() {
  let done!: (v: T) => void
  let fail!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => { done = res; fail = rej })
  return { promise, done, fail }
}

beforeEach(() => { h.on = false })

describe("#1598 an ask's answer", () => {
  const noop = () => {}
  const view = (state: AnswerState) =>
    renderToStaticMarkup(<AnswerView answers={["go", "no-go"]} state={state} onPick={noop} onSend={noop} onCancel={noop} />)
  const busy = answerStep(answerStep(ANSWER_START, { type: "pick", at: 0 }), { type: "sending" })

  it("shows Sending… and no button while the send runs", () => {
    expect(view(busy)).toContain("Sending…")
    expect(view(busy)).not.toContain("<button")
  })

  it("brings the buttons back with the reason after a failure", () => {
    const html = view(answerStep(busy, { type: "done", outcome: { kind: "refused", text: "Not sent (rate).", login: null } }))
    expect(html).not.toContain("Sending…")
    expect(html.match(/<button/g)).toHaveLength(2)
    expect(html).not.toContain("disabled")
    expect(html).toContain("Not sent (rate).")
  })
})

describe("#1598 a foreign request's buttons", () => {
  const ask = { id: "n1:web-shop:5", home: "web-shop", foreign: { from: "person", who: "x" } as ForeignInfo } as Ask & { foreign: ForeignInfo }
  const me = { anchor: "alex" } as Operator

  it("give way to Sending… at the first tap, send once, and come back after a failure", async () => {
    const call = held<Outcome>()
    const answer = vi.fn(() => call.promise)
    const render = mount(() => ForeignBox({ api: {} as ConsoleApi, ask, me, data: null, answer, onAnswered: () => {} }))
    render().buttons.get("Once")!.onClick!()
    const during = render()
    expect(during.sending).toBe(true)
    expect([...during.buttons.keys()]).toEqual([])   // nothing left to tap a second time
    expect(answer).toHaveBeenCalledTimes(1)
    call.done({ kind: "refused", text: "Not sent (rate).", login: null })
    await settle()
    const after = render()
    expect(after.sending).toBe(false)
    expect([...after.buttons.keys()]).toEqual(["Once", "No"])
    expect(after.buttons.get("No")!.disabled).toBe(false)
  })
})

describe("#1598 a permission prompt's buttons", () => {
  const p: PermissionPrompt = {
    agent: "agent1", name: "Agent One", home: "web-app", id: "abcde", text: "Bash: ls", cut: false,
    asked: 1, state: "open", closed: 0, where: "answer in the DM or the terminal",
    tool: "Bash", allow: "signed", salt: "AAECAwQFBgcICQoLDA0ODw", call: '{"command":"ls"}', description: "List the files",
    answerable: true, doubt: false, last: null, outcome: null }

  it("give way to Sending… at the first tap, send once, and come back after a failure", async () => {
    const call = held<never>()
    const answerPrompt = vi.fn(() => call.promise)
    const row = { p, api: { answerPrompt } as unknown as ConsoleApi, anchor: "ann.k",
      keys: { hostKey: null, pick: null }, changed: false, locked: false, onAnswered: () => {}, onShift: () => {} }
    const render = mount(() => Answer({ ...row, ...useAnswer(row), shown: null, buttons: true }))   // as the row does
    render().buttons.get("Deny")!.onClick!()
    const during = render()
    expect(during.sending).toBe(true)
    expect([...during.buttons.keys()]).toEqual([])
    await vi.waitFor(() => { expect(answerPrompt).toHaveBeenCalledTimes(1) })
    call.fail(new TypeError("Failed to fetch"))
    await settle()
    const after = render()
    expect(after.sending).toBe(false)
    expect([...after.buttons.keys()]).toEqual(["Allow", "Deny"])
    expect(after.buttons.get("Allow")!.disabled).toBe(false)
  })
})
