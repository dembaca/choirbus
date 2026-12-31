// #1547: an answer to the ask of an agent whose session ended, as the canvas page `answer-ended`
// draws it: the chips "open" or "sent" beside "away", the buttons while the server offers them, and
// after sending the sent answer pressed, with no "Sent as …" line and no waiting text.
import { describe, expect, it } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"
import { mockApi } from "../api/mock"
import type { Ask } from "../api/types"
import { ANSWER_START, AnswerView, answerStep, Asks, canAnswer, Unfolded } from "./Asks"
import { isOpen } from "./agents"
import { Detail } from "./Detail"

const noop = () => {}

const away: Ask = {
  id: "n1:dev:7", by: "agent-x", displayName: "x", home: "dev", kind: "approval", human: "dion",
  need: "Deploy build 42?", at: Date.now() - 2 * 3600_000, end: "open", forMe: true, mayAnswer: true,
  agentGone: true, threadId: "n1:dev:7", answers: ["Yes", "No"], chosen: null, decision: "Deploy build 42 to staging",
  cardSha256: "a".repeat(64), consoleAnswer: true,
}

const row = (ask: Ask) => renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} onThread={noop} onOpenThread={() => {}} />)
const unfolded = (ask: Ask) => renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onThread={noop} onOpenThread={() => {}} />)

describe("an ask of an agent whose session ended (#1547)", () => {
  it("the row says only away beside open, no agent gone", () => {
    const html = row(away)
    expect(html).toContain('<span class="chip chip--open">open</span><span class="chip chip--away">away</span>')
    expect(html).not.toContain("agent gone")
  })

  it("the buttons send while the server offers them", () => {
    expect(canAnswer(away)).toBe(true)
    const html = unfolded(away)
    expect(html).toMatch(/<button type="button" aria-pressed="false">.*Yes/)
    expect(html).not.toContain("Disabled:")
  })

  it("no answer right, no button: the server's word turns them off", () => {
    const off = { ...away, consoleAnswer: false }
    expect(canAnswer(off)).toBe(false)
    expect(unfolded(off)).toMatch(/<button type="button" disabled=""[^>]*>Yes/)
  })

  it("once sent: the chips sent and away, the sent answer pressed, after a yes only the no still goes", () => {
    const sent: Ask = { ...away, sent: "go" }
    expect(row(sent)).toContain('<span class="chip chip--sent">sent</span><span class="chip chip--away">away</span>')
    expect(row(sent)).not.toContain("chip--open")
    const html = unfolded(sent)
    expect(html).toContain('<button type="button" disabled="" aria-pressed="true"><span>Yes</span></button>')
    expect(html).toContain('<button type="button" aria-pressed="false"><span>No</span></button>')
    // the box that sends stays, with its live region: after a send the focus has a place to go
    expect(html).toContain('<div role="status" tabindex="-1">')
    expect(html).not.toContain("Sent as")
    expect(html).not.toContain("waiting")
    expect(html).not.toContain("Disabled:")
  })

  it("once a no was sent, nothing is left to click", () => {
    const html = unfolded({ ...away, sent: "no" })
    expect(html).toContain('<button type="button" disabled="" aria-pressed="false"><span>Yes</span></button>')
    expect(html).toContain('<button type="button" disabled="" aria-pressed="true"><span>No</span></button>')
  })

  it("the no is picked though an answer went out from this box", () => {
    const done = { ...ANSWER_START, outcome: { kind: "sent" as const } }
    expect(answerStep(done, { type: "pick", at: 1 })).toBe(done)
    expect(answerStep(done, { type: "pick", at: 1, again: true }).picked).toBe(1)
  })

  it("an open card gets its buttons back once the server says sent no more", () => {
    const box = (state: typeof ANSWER_START, sent?: "go") => renderToStaticMarkup(
      <AnswerView answers={["Yes", "No"]} away sent={sent} state={state} onPick={noop} onSend={noop} onCancel={noop} />)
    const off = '<button type="button" disabled=""'
    // the same open card, step by step: it sends, the asks are read again with `sent`, then without it
    let state = answerStep(ANSWER_START, { type: "done", outcome: { kind: "sent" } })
    state = answerStep(state, { type: "server", sent: false })   // not read yet: nothing to forget
    expect(box(state)).toContain(off)
    state = answerStep(state, { type: "server", sent: true })
    state = answerStep(state, { type: "server", sent: false })   // the signature's exp, or a newer record
    expect(box(state)).not.toContain(off)
    expect(answerStep(state, { type: "pick", at: 1 }).picked).toBe(1)
  })

  it("remembers the server's sent over a no sent after it", () => {
    let state = answerStep({ ...ANSWER_START, serverSent: true }, { type: "done", outcome: { kind: "sent" } })
    state = answerStep(state, { type: "server", sent: false })
    expect(state).toEqual(ANSWER_START)
  })

  it("applies a sent that ends while a send runs after it", () => {
    let state = answerStep(ANSWER_START, { type: "server", sent: true, answer: "go" })
    state = answerStep(state, { type: "pick", at: 1, again: true })
    state = answerStep(state, { type: "sending" })
    state = answerStep(state, { type: "server", sent: false })
    expect(state.busy).toBe(true)
    state = answerStep(state, { type: "done", outcome: { kind: "unsure", text: "may not" }, choice: "no" })
    expect(state.serverSent ?? false).toBe(false)
    expect(boxWith(state)).not.toContain('disabled=""')
  })

  const noAfterYes = (outcome: "sent" | "refused" | "unsure") => {
    let state = answerStep(ANSWER_START, { type: "done", outcome: { kind: "sent" }, choice: "go" })
    state = answerStep(state, { type: "server", sent: true, answer: "go" })
    state = answerStep(state, { type: "pick", at: 1, again: true })
    state = answerStep(state, { type: "sending" })
    const end = outcome === "sent" ? { kind: outcome }
      : outcome === "unsure" ? { kind: outcome, text: "may not" } : { kind: outcome, text: "not sent", login: null }
    return answerStep(state, { type: "done", outcome: end, choice: "no" })
  }
  const boxWith = (state: typeof ANSWER_START, sent?: "go" | "no") => renderToStaticMarkup(
    <AnswerView answers={["Yes", "No"]} away sent={sent} state={state} onPick={noop} onSend={noop} onCancel={noop} />)

  it("a no just sent stands while the server still says go", () => {
    const html = boxWith(noAfterYes("sent"), "go")
    expect(html).toContain('<button type="button" disabled="" aria-pressed="false"><span>Yes</span></button>')
    expect(html).toContain('<button type="button" disabled="" aria-pressed="true"><span>No</span></button>')
    // the server names the no: its word counts again
    const caughtUp = answerStep(noAfterYes("sent"), { type: "server", sent: true, answer: "no" })
    expect(caughtUp.justSent).toBeUndefined()
    expect(boxWith(caughtUp, "no")).toBe(html)
  })

  it.each(["refused", "unsure"] as const)("after a %s no the yes stays pressed and the no still goes", (kind) => {
    const html = boxWith(noAfterYes(kind), "go")
    expect(html).toContain('<button type="button" disabled="" aria-pressed="true"><span>Yes</span></button>')
    expect(html).toContain('<button type="button" aria-pressed="false"><span>No</span></button>')
  })

  it("once the server says sent no more, both buttons come back after a no too", () => {
    const state = answerStep(noAfterYes("sent"), { type: "server", sent: false })
    expect(state).toEqual(ANSWER_START)
    expect(boxWith(state)).not.toContain('disabled=""')
  })

  it("a login too old for the no after a yes shows the way to a fresh one", () => {
    const stale = (ask: Ask) => renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onThread={noop} onOpenThread={() => {}}
      login={{ stale: true, href: "/login?fresh=1" }} />)
    expect(stale({ ...away, sent: "go" })).toContain("Log in again")
    expect(stale({ ...away, sent: "go" })).toContain('aria-pressed="true"')
    expect(stale({ ...away, sent: "no" })).not.toContain("Log in again")
  })

  it("a sent ask waits on nobody: no count takes it", () => {
    expect(isOpen(away)).toBe(true)
    expect(isOpen({ ...away, sent: "go" })).toBe(false)
  })

  it("a send to an ended agent leaves no Sent as line under the buttons", () => {
    const state = { ...ANSWER_START, outcome: { kind: "sent" as const } }
    const html = renderToStaticMarkup(<AnswerView answers={["Yes", "No"]} who="ann" away
      state={state} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(html).not.toContain("Sent as")
    expect(html).toContain('<p class="sr-only">Sent</p>')   // said to a screen reader alone
    const live = renderToStaticMarkup(<AnswerView answers={["Yes", "No"]} who="ann"
      state={state} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(live).toContain("Sent as ann.")
  })
})

describe("the drawer's ask of an ended agent (#1547)", () => {
  const drawer = (ask: Ask) => renderToStaticMarkup(
    <Detail api={mockApi()} card={null} ask={ask} asks={[ask]} onClose={noop} onFail={noop} />)

  it("says away, and no note of where else to answer", () => {
    const html = drawer(away)
    expect(html).toContain("chip--away")
    expect(html).not.toContain("Answer it in")
  })

  it("once sent: the chip, and it waits on the person no more", () => {
    const html = drawer({ ...away, sent: "go" })
    expect(html).toContain("chip--sent")
    expect(html).not.toContain("Waiting on you")
  })
})
