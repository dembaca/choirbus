// The panel behind "Chat with agent" (RT-6.43 step 14, #770): where a text may be written, what stands there
// else, and what the page keeps of a text. No DOM here: the panel runs on hooksInTest's hooks, where `fresh()`
// stands for a panel closed and opened again; the card is drawn once, on React's own.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ReactElement, ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { AnswerRefused, type AgentCard, type Ask, type ConsoleApi, type Operator } from "../api/types"
import { mockApi } from "../api/mock"
import { draw, fresh, pass } from "../hooksInTest"
import { sourceText } from "../sourceText"

const stand = vi.hoisted(() => ({ on: false }))
vi.mock("react", async (load) => {
  const real = await load<Record<string, unknown>>()
  type Hook = (...args: unknown[]) => unknown
  const either = ([name, hook]: [string, unknown]) =>
    [name, (...args: unknown[]) => ((stand.on ? hook : real[name]) as Hook)(...args)]
  return { ...real, ...Object.fromEntries(Object.entries((await import("../hooksInTest")).hooks).map(either)) }
})
const { ThreadDrawer } = await import("./ThreadDrawer")
const { RemarkBox } = await import("./RemarkBox")
const { canAnswer, Unfolded } = await import("./Asks")
const { sentBefore } = await import("./askMemory")

const ask = (over: Partial<Ask> = {}): Ask => ({
  id: "n1:dev:2105", home: "dev", by: "agent-a", displayName: "a", need: "Deploy?", kind: "approval", human: "dion",
  at: Date.now() - 60_000, end: "open", forMe: true, mayAnswer: true, agentGone: false, threadId: "n1:dev:2105",
  answers: ["go", "no-go"], decision: "Deploy 2.4", cardSha256: "a".repeat(64), consoleAnswer: true,
  consoleRemark: true, ...over,
})
const who = (over: Partial<Operator> = {}) =>
  ({ username: "dion", displayName: "Dion", groups: [], operator: true, ...over }) as unknown as Operator
const host = (version: string, name = "agent-a") => [{ name, version }] as unknown as AgentCard[]

const FIELD = 'aria-label="Write to the agent"'
const IN_CHAT = "Write in the ask's thread in Mattermost."
const TOO_OLD = "The agent must be updated before you can write to it here."
const LINK = "https://chat.example.org/team/pl/abc"

const apiWith = (over: Partial<ConsoleApi> = {}): ConsoleApi => ({
  ...mockApi(), thread: async () => ({ posts: [], next: null }) as never, chatLink: async () => null, ...over,
})
const nothing = () => {}
const panelOf = (api: ConsoleApi, a: Ask, me: Operator, cards: AgentCard[] = []) =>
  <ThreadDrawer api={api} ask={a} operator={me} cards={cards} onClose={nothing} onRead={nothing} onFail={nothing} />

/** The panel opened anew, once its thread is read. */
async function opened(a: Ask, { api = apiWith(), me = who(), cards = [] as AgentCard[] } = {}): Promise<string> {
  fresh()
  stand.on = true
  const html = await pass(() => renderToStaticMarkup(panelOf(api, a, me, cards)), 300)
  stand.on = false
  return html.replaceAll("&#x27;", "'")
}
const wordsOf = (html: string) => html.replace(/<[^>]*>/g, "")
function card(a: Ask, me: Operator, api = apiWith()): string {
  return renderToStaticMarkup(<Unfolded api={api} ask={a} fresh={0} who={me.username} onThread={nothing}
    onOpenThread={nothing} memberAnswers={me.memberView === true ? me.memberAnswers : undefined} />)
}

type Props = { children?: ReactNode; [key: string]: unknown }
function elements(node: ReactNode): ReactElement<Props>[] {
  if (Array.isArray(node)) return node.flatMap(elements)
  if (typeof node !== "object" || node === null || !("props" in node)) return []
  const el = node as ReactElement<Props>
  return [el, ...elements(el.props.children)]
}
/** The form of the panel's own field, as it stands now. */
function form(api: ConsoleApi, a: Ask, me = who()): ReactElement<Props> {
  const drawer = panelOf(api, a, me)
  const box = elements(ThreadDrawer(drawer.props)).find((e) => e.type === RemarkBox)!
  stand.on = true
  const drawn = draw(() => RemarkBox(box.props as never)) as ReactElement<Props>
  stand.on = false
  return drawn
}
const field = (api: ConsoleApi, a: Ask, me = who()) => elements(form(api, a, me)).find((e) => e.type === "textarea")!.props
const type = (api: ConsoleApi, a: Ask, value: string, me = who()) =>
  (field(api, a, me).onChange as (e: unknown) => void)({ target: { value } })
const submit = (api: ConsoleApi, a: Ask, me = who()) =>
  (form(api, a, me).props.onSubmit as (e: unknown) => Promise<void>)({ preventDefault: () => {} })

beforeEach(() => { fresh(); vi.useFakeTimers({ now: Date.now() }) })
afterEach(() => { vi.useRealTimers() })

describe("where the panel takes a text (RT-6.43 step 14)", () => {
  it("has the card's working field on an open ask that takes a text", async () => {
    const html = await opened(ask())
    expect(html).toContain(FIELD)
    expect(html).not.toContain("<textarea disabled")
    expect(html).not.toContain('aria-label="Reply"')
    expect(html).toContain("approves nothing</span>")
    expect(html).not.toContain("in Mattermost")
  })

  it.each<[string, Partial<Ask>, Partial<Operator>]>([
    ["an open ask", {}, {}],
    ["a question", { kind: "question", answers: [] }, {}],
    ["an ask the person is trusted with", { forMe: false }, {}],
    ["an answered ask its agent still holds open", { end: "answered", chosen: "go" }, {}],
    ["an expired ask", { end: "expired", consoleAnswer: false }, {}],
    ["an ask the server names no remark for", { consoleRemark: undefined }, {}],
    ["an ask of somebody else", { forMe: false, mayAnswer: false }, {}],
    ["a member with the answer right", { consoleRemark: undefined }, { operator: false, memberView: true, memberAnswers: "yes" }],
    ["a member without it", { consoleRemark: undefined }, { operator: false, memberView: true, memberAnswers: "none" }],
  ])("has the field where the card has it, and only there: %s", async (_name, over, me) => {
    const onCard = card(ask(over), who(me)).includes(FIELD)
    const html = await opened(ask(over), { me: who(me) })
    expect(html.includes(FIELD)).toBe(onCard)
    expect(wordsOf(html).includes(IN_CHAT)).toBe(!onCard)
  })

  it("has neither field nor Send elsewhere, one sentence alone", async () => {
    for (const over of [{ consoleRemark: undefined }, { id: "8xqk3b1zwtrd5mfy6nqpe4hc1o", threadId: "8xqk3b1zwtrd5mfy6nqpe4hc1o", consoleRemark: undefined }]) {
      const html = await opened(ask(over))
      expect(html).not.toContain("<textarea")
      expect(html).not.toContain("<form")
      expect(html).not.toContain(">Send<")
      expect(html).not.toContain("Disabled")
      expect(wordsOf(html)).toContain(IN_CHAT)
    }
  })

  it("says that the agent must be updated where its host is too old for a text", async () => {
    const html = await opened(ask({ consoleRemark: undefined }), { cards: host("0.133.0") })
    expect(html).toContain(TOO_OLD)
    expect(wordsOf(html)).not.toContain(IN_CHAT)
    expect(html).not.toContain("<textarea")
  })

  it.each<[string, Partial<Ask>, AgentCard[]]>([
    ["the release reads texts", {}, host("0.134.0")],
    ["no release is known", {}, host("")],
    ["the agent is not in the flock", {}, host("0.133.0", "agent-b")],
    ["the ask is somebody else's", { forMe: false, mayAnswer: false }, host("0.133.0")],
    ["the agent is gone", { agentGone: true }, host("0.133.0")],
    ["the ask stands outside the agent's home", { outsideHome: true }, host("0.133.0")],
    ["the ask is answered", { end: "answered" }, host("0.133.0")],
  ])("does not blame the host when %s", async (_name, over, cards) => {
    const html = await opened(ask({ consoleRemark: undefined, ...over }), { cards })
    expect(html).not.toContain(TOO_OLD)
    expect(wordsOf(html)).toContain(IN_CHAT)
  })

  it("sends a member to the thread in Mattermost, whatever the host's release", async () => {
    const me = who({ operator: false, memberView: true, memberAnswers: "yes" })
    for (const version of ["0.133.0", "0.134.0"]) {
      const html = await opened(ask({ consoleRemark: undefined }), { me, cards: host(version) })
      expect(card(ask({ consoleRemark: undefined }), me)).not.toContain(FIELD)
      expect(wordsOf(html)).toContain(IN_CHAT)
      expect(html).not.toContain(TOO_OLD)
      expect(html).not.toContain("<textarea")
    }
  })

  it("links a settled ask's thread in Mattermost once where the chat's link is known", async () => {
    const settled = ask({ end: "answered", consoleRemark: undefined })
    const linked = await opened(settled, { api: apiWith({ chatLink: async () => LINK }) })
    expect(wordsOf(linked)).toContain(IN_CHAT)
    expect(linked.split(`href="${LINK}"`)).toHaveLength(2)
    expect(linked).not.toContain("Open in chat")
    const without = await opened(settled)
    expect(wordsOf(without)).toContain(IN_CHAT)
    expect(without).not.toContain("<a ")
  })
})

describe("a text written in the panel (RT-6.43 step 14)", () => {
  it("approves nothing: a yes goes out as a text and answers no ask", async () => {
    const sendRemark = vi.fn(async () => {}), answerAsk = vi.fn()
    const api = apiWith({ sendRemark, answerAsk }), a = ask()
    type(api, a, "yes")
    await submit(api, a)
    expect(sendRemark.mock.calls).toEqual([["n1:dev:2105", "yes"]])
    expect(answerAsk).not.toHaveBeenCalled()
    expect(sentBefore(api, a)).toBeUndefined()
    expect(canAnswer(a)).toBe(true)
    const html = card(a, who(), api)
    expect(html.match(/aria-pressed="false"/g)).toHaveLength(2)     // both answers still wait for a click
    expect(html).not.toContain('aria-pressed="true"')
  })

  it("stays visible after sending, in the panel, in the panel opened again and on the card", async () => {
    const api = apiWith({ sendRemark: async () => {} }), a = ask()
    type(api, a, "Not before Monday.")
    await submit(api, a)
    for (const html of [await opened(a, { api }), card(a, who(), api)]) {
      expect(html).toContain("Not before Monday.</p>")
      expect(wordsOf(html)).toContain("Sent as dion")
    }
    expect(field(api, a).value).toBe("")
  })

  it("is kept unsent when the panel closes, for the same ask and the same person alone", async () => {
    const api = apiWith(), a = ask()
    type(api, a, "Half a thought")
    expect(await opened(a, { api })).toContain("Half a thought</textarea>")
    expect(card(a, who(), api)).toContain("Half a thought</textarea>")
    expect(await opened(ask({ id: "n1:dev:2106", threadId: "n1:dev:2106" }), { api })).not.toContain("Half a thought")
    expect(await opened(ask({ by: "agent-b" }), { api })).not.toContain("Half a thought")
    expect(await opened(a, { api, me: who({ username: "mira" }) })).not.toContain("Half a thought")
    expect(await opened(a, { api: apiWith() })).not.toContain("Half a thought")      // another page load
    expect(field(api, a).value).toBe("Half a thought")
  })

  it("lands under the person who sent it when another one is signed in by then", async () => {
    let done!: () => void
    const api = apiWith({ sendRemark: () => new Promise<void>((ok) => { done = ok }) }), a = ask()
    type(api, a, "From dion")
    const under = submit(api, a)
    type(api, a, "From mira", who({ username: "mira" }))
    done()
    await under
    expect(wordsOf(await opened(a, { api, me: who({ username: "mira" }) }))).not.toContain("From dion")
    expect(field(api, a, who({ username: "mira" })).value).toBe("From mira")
    expect(wordsOf(await opened(a, { api }))).toContain("From dion")
  })

  it("goes out once, though the card and the panel both show the field", async () => {
    let done!: () => void
    const sendRemark = vi.fn(() => new Promise<void>((ok) => { done = ok }))
    const api = apiWith({ sendRemark }), a = ask()
    type(api, a, "Once")
    const second = form(api, a)       // drawn before the first click
    const under = submit(api, a)
    await (second.props.onSubmit as (e: unknown) => Promise<void>)({ preventDefault: () => {} })
    expect(field(api, a).disabled).toBe(true)
    done()
    await under
    expect(sendRemark).toHaveBeenCalledTimes(1)
  })

  it("takes a text again when the field is opened anew after a refusal that closed it", async () => {
    const api = apiWith({ sendRemark: async () => { throw new AnswerRefused("unknown", 404) } }), a = ask()
    type(api, a, "Still there")
    const shown = form(api, a)
    await (shown.props.onSubmit as (e: unknown) => Promise<void>)({ preventDefault: () => {} })
    expect(card(a, who(), api)).toContain("no longer open for you")
    await opened(a, { api })
    expect(field(api, a)).toMatchObject({ disabled: false, value: "Still there" })
  })
})

describe("the panel's edges", () => {
  const css = sourceText("ui/Asks.css"), detail = sourceText("ui/Detail.css")
  it("keeps head, thread and foot off the panel's edge at every width", () => {
    expect(css).toMatch(/\.threadd \{[^}]*padding: 0 18px 20px/)
    expect(css).toMatch(/\.threadd__head \{[^}]*margin: 0 -18px;[^}]*padding: 12px 18px/)
    expect(detail).toMatch(/\.threadd \.thread,[^{]*\{ padding: 12px 14px; \}/)
    // no rule for one window width takes them away
    const byWidth = (css + detail).match(/@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g)!
    expect(byWidth.length).toBeGreaterThan(1)
    expect(byWidth.join()).not.toContain(".threadd")
  })
  it("has no rule left for the disabled field", () => {
    expect(css).not.toContain("threadd__reply")
  })
})
