import { beforeEach, describe, expect, it, vi } from "vitest"
import type { ReactElement, ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"

// No DOM and no testing library here: for the field's sending, its hooks are stand-ins outside a render, and
// what it holds is the page's memory; `stand.on` off, React's own.
const stand = vi.hoisted(() => ({ on: false, listen: null as null | ((draw: () => void) => () => void) }))
vi.mock("react", async (orig) => {
  const real = await orig<typeof import("react")>()
  const store: typeof real.useSyncExternalStore = (listen, get, first) =>
    stand.on ? (stand.listen = listen, get()) : real.useSyncExternalStore(listen, get, first)
  const effect: typeof real.useEffect = (run, deps) => { if (!stand.on) real.useEffect(run, deps) }
  return { ...real, useSyncExternalStore: store, useEffect: effect }
})

import { AnswerRefused, type Ask, type ConsoleApi } from "../api/types"
import { httpApi } from "../api/http"
import { mockApi } from "../api/mock"
import { Asks, Unfolded } from "./Asks"
import { remarkFailure, RemarkBox } from "./RemarkBox"
import { cleanRemark, remarkBytes } from "./remarkText"
import { DEFAULT_PREFS } from "../prefs"

const ask = (over: Partial<Ask> = {}): Ask => ({
  id: "n1:dev:2105", home: "dev", by: "a", need: "Deploy?", kind: "approval", human: "dion", at: 0, end: "open",
  forMe: true, mayAnswer: true, agentGone: false, threadId: "n1:dev:2105", answers: ["go", "no-go"],
  decision: "Deploy 2.4", cardSha256: "a".repeat(64), consoleAnswer: true, consoleRemark: true, ...over,
} as unknown as Ask)

const card = (a: Ask, onThread: () => void = () => {}) =>
  renderToStaticMarkup(<Unfolded api={mockApi()} ask={a} fresh={0} onThread={onThread} onOpenThread={() => {}} memberAnswers="yes" />)

const FIELD = 'aria-label="Write to the agent"'

describe("the free-text field on an ask's card (RT-6.43 step 14, ADR-031)", () => {
  it("says on an approval ask that it approves nothing, and only there", () => {
    expect(card(ask())).toContain(FIELD)
    expect(card(ask())).toContain("approves nothing")
    const question = card(ask({ kind: "question", answers: [] }))
    expect(question).toContain(FIELD)
    expect(question).not.toContain("approves nothing")
    expect(card(ask())).not.toContain("Sent")
    expect(card(ask({ end: "answered" }))).toContain(FIELD)
  })

  it("stands only where the server says it reaches the agent, for a reader it is meant for", () => {
    expect(card(ask({ consoleRemark: undefined }))).not.toContain(FIELD)
    expect(card(ask({ forMe: false, mayAnswer: false }))).not.toContain(FIELD)
    expect(card(ask(), () => {})).toContain(FIELD)    // a member's view answers too (#796)
  })

  it("keeps an expired ask expired: the line, the field, and no answer button (#1820)", () => {
    const html = card(ask({ end: "expired", consoleAnswer: false }))
    expect(html).toContain("Expired: older than 24 hours, an answer approves nothing.")
    expect(html).toContain("It asked for approval of:")
    expect(html).toContain(FIELD)
    expect(html).toContain("approves nothing</span>")
    expect(html).not.toContain("asks__answers")
    // Send and the chat are its only buttons
    expect([...html.matchAll(/<button[^>]*>(.*?)<\/button>/g)].map((m) => m[1].replace(/<[^>]*>/g, "")))
      .toEqual(["Send", expect.stringContaining("Chat with agent")])
  })

  it("shows on an expired ask only once its section and its row are unfolded", () => {
    const late = ask({ end: "expired", consoleAnswer: false, need: "Too late?" })
    const other = ask({ id: "n1:dev:2106", threadId: "n1:dev:2106", end: "expired", consoleAnswer: false })
    const page = (focus: { id: string } | null) => renderToStaticMarkup(<Asks api={mockApi()} asks={[late, other]}
      onOpenThread={() => {}} onThread={() => {}} focus={focus} prefs={DEFAULT_PREFS} />)
    expect(page(null)).toContain(">Expired<")
    expect(page(null)).not.toContain(FIELD)
    expect(page({ id: late.id }).split(FIELD)).toHaveLength(2)   // the unfolded row's alone
  })

  it("cleans the text as the server does and counts its bytes", () => {
    expect(cleanRemark("a\r\nb\u2028c\td\u200be\u200d\u202ef\x00\u{e0041}g\ud800 👍")).toBe("a\nb\nc defg 👍")
    expect(remarkBytes("ä".repeat(1500) + "\u200b")).toBe(3000)
  })

  it("names what became of a text that did not go out", () => {
    expect(remarkFailure(new AnswerRefused("rate", 429)).text).toBe("Not sent: too many. Try again later.")
    expect(remarkFailure(new AnswerRefused("unavailable", 503)).text).toBe("May not have been sent.")
    expect(remarkFailure(new TypeError("fetch")).text).toBe("May not have been sent.")
    expect(remarkFailure(new AnswerRefused("unknown", 404)).closed).toBe(true)
    expect(remarkFailure(new AnswerRefused("login_stale", 403, "/login?fresh=1")))
      .toEqual({ text: "Not sent.", login: "/login?fresh=1" })
  })

  it.each([
    ["agent_gone", "Not sent: the agent is gone."],
    ["agent_release", "Not sent: the agent takes no text from the console."],
    ["ambiguous", "Not sent: another agent lists the same ask."],
  ])("names the reason of %s, with no way to a login", (state, text) => {
    expect(remarkFailure(new AnswerRefused(state, 409, "/login?fresh=1"))).toEqual({ text, login: null })
  })
})

type Props = { children?: ReactNode; [key: string]: unknown }
/** Every element of a tree, so a test reaches the form and its field without a DOM. */
function elements(node: ReactNode): ReactElement<Props>[] {
  if (Array.isArray(node)) return node.flatMap(elements)
  if (typeof node !== "object" || node === null || !("props" in node)) return []
  const el = node as ReactElement<Props>
  // the field's parts have no state of their own: rendered by a call
  const inner = typeof el.type === "function" ? (el.type as (p: Props) => ReactNode)(el.props) : el.props.children
  return [el, ...elements(inner)]
}

const written = (el: ReactElement<Props>): string =>
  elements(el).flatMap((e) => [e.props.children].flat()).filter((c) => typeof c === "string").join(" | ")

describe("sending a remark", () => {
  beforeEach(() => { stand.on = true; return () => { stand.on = false } })

  const box = (api: ConsoleApi) => RemarkBox({ api, ask: ask(), who: "dion" }) as ReactElement<Props>
  const type = (api: ConsoleApi, value: string) => {
    const field = elements(box(api)).find((e) => e.type === "textarea")!
    ;(field.props.onChange as (e: unknown) => void)({ target: { value } })
  }
  const submit = (api: ConsoleApi) =>
    (box(api).props.onSubmit as (e: unknown) => Promise<void>)({ preventDefault: () => {} })

  it("shows Sent only once the server confirmed it", async () => {
    let confirm!: () => void
    const sendRemark = vi.fn(() => new Promise<void>((done) => { confirm = done }))
    const api = { ...mockApi(), sendRemark }
    type(api, "Go, but not before Monday.\u200b")
    const under = submit(api)
    expect(sendRemark).toHaveBeenCalledWith("n1:dev:2105", "Go, but not before Monday.")
    expect(written(box(api))).not.toContain("Sent")
    confirm()
    await under
    const under_text = elements(box(api)).filter((e) => e.type === "p").map((e) => [e.props.children].flat().join(""))
    expect(under_text).toHaveLength(2)   // the text, and one line with the name and the time
    expect(under_text[1]).toMatch(/^Sent as dion · \d{1,2}[:.]\d{2}/)
  })

  it("draws every field that shows the text when it changes, until that field is gone", () => {
    const api = mockApi(), draw = vi.fn()
    box(api)
    const gone = stand.listen!(draw)
    type(api, "a")
    expect(draw).toHaveBeenCalledTimes(1)
    gone()
    type(api, "ab")
    expect(draw).toHaveBeenCalledTimes(1)
  })

  it("keeps the text and says no Sent when it did not go out", async () => {
    const api = { ...mockApi(), sendRemark: vi.fn(async () => { throw new AnswerRefused("unavailable", 503) }) }
    type(api, "By date.")
    await submit(api)
    const text = written(box(api))
    expect(text).toContain("May not have been sent.")
    expect(text).not.toContain("Sent as")
    expect(elements(box(api)).find((e) => e.type === "textarea")!.props.value).toBe("By date.")
  })

  it("posts the ask and the text, and takes nothing but a 200 sent for sent", async () => {
    const replies: [number, unknown][] = [[200, { state: "sent" }], [202, { state: "sent" }], [200, {}]]
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => {
      const [status, body] = replies.shift()!
      return new Response(JSON.stringify(body), { status })
    })
    vi.stubGlobal("fetch", fetch)
    try {
      const api = httpApi("")
      await expect(api.sendRemark("n1:dev:2105", "hi")).resolves.toBeUndefined()
      expect(fetch.mock.calls[0][0]).toBe("/v1/asks/remark")
      expect(JSON.parse(String(fetch.mock.calls[0][1]!.body))).toEqual({ ask: "n1:dev:2105", text: "hi" })
      await expect(api.sendRemark("n1:dev:2105", "hi")).rejects.toBeInstanceOf(AnswerRefused)
      await expect(api.sendRemark("n1:dev:2105", "hi")).rejects.toBeInstanceOf(AnswerRefused)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
