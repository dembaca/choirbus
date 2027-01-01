import { describe, expect, it } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"
import { mockApi } from "./api/mock"
import type { Ask, Operator } from "./api/types"
import { App, operatorReads, roleOf } from "./App"
import { Asks, Unfolded } from "./ui/Asks"
import { MEMBER_NAV, NAV, TopBar } from "./ui/TopBar"

// ADR-035 point 5: a member who is no operator reads her own sphere: Agents, Asks, Progress and
// Manage, never Stats, with the graph. Since #796 she opens threads like an operator: the
// read right is the home's membership, not the operators' group.

const who = (o: Partial<Operator>): Operator => ({ username: "pat", displayName: "Pat", groups: [], ...o } as Operator)

const ask: Ask = {
  id: "a1", by: "agent-x", displayName: "x", home: "dev", kind: "approval", human: "pat",
  need: "Ship it?", at: Date.now() - 60_000, end: "open", forMe: true, mayAnswer: true,
  agentGone: false, threadId: "a1", answers: [], chosen: null,
}

describe("a member's own view (ADR-035)", () => {
  it("reads as a member, never Stats; without the server's word the Manage page alone", () => {
    const member = who({ operator: false, memberView: true })
    expect(roleOf(member, "asks")).toEqual({ readsOn: true, homesOnly: false, member: true, view: "asks" })
    expect(roleOf(member, "stats").view).toBe("agents")
    expect(roleOf(who({ operator: false }), "asks"))
      .toEqual({ readsOn: false, homesOnly: true, member: false, view: "homes" })
    expect(roleOf(who({ operator: true, memberView: true }), "stats").member).toBe(false)
  })

  it("shows every view but Stats in the top bar", () => {
    expect(MEMBER_NAV).toEqual(NAV.filter((v) => v !== "stats"))
    const html = renderToStaticMarkup(<TopBar view="agents" setView={() => {}} openAsks={0} forMe={0}
      conn="live" operator="pat" theme="light" onToggleTheme={() => {}} member />)
    expect(html).toContain(">Asks<")
    expect(html).toContain(">Progress<")
    expect(html).not.toContain(">Stats<")
  })

  it("reads an ask with the thread and without answer buttons", () => {
    // memberAnswers "none": her own view without the answer right (#1341)
    const html = renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onOpenThread={() => {}} onThread={() => {}}
      memberAnswers="none" />)
    expect(html).toContain("Chat with agent")          // #796: the read right is the membership
    expect(html).not.toContain('aria-label="Answer"')
    expect(html).toContain("answer it in the chat")
    expect(html).toContain(">go<")
    const list = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} onOpenThread={() => {}} onThread={() => {}}
      operator={who({ operator: false, memberView: true })} />)
    expect(list).toContain("Open the thread")          // a member opens threads too (#796)
  })
})

describe("a member answers her own asks (#1341)", () => {
  const read = (over: Partial<typeof ask>, memberAnswers?: "yes" | "none") =>
    renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...ask, ...over }} fresh={0} onOpenThread={() => {}} onThread={() => {}}
      memberAnswers={memberAnswers} />)

  it("shows the answer box for an ask she may answer", () => {
    for (const over of [{ forMe: true }, { forMe: false, mayAnswer: true }]) {
      const html = read({ ...over, end: "open" as const }, "yes")
      expect(html).toContain('aria-label="Answer"')
      expect(html).toContain("Chat with agent")     // the thread opens too (#796)
      expect(html).toContain("read its thread")     // and its posts count before she answers
    }
  })

  it("says whose ask it is where it is not hers", () => {
    const html = read({ forMe: false, mayAnswer: false, human: "ann" }, "yes")
    expect(html).not.toContain('aria-label="Answer"')
    expect(html).toContain("This ask is ann&#x27;s to answer")
  })

  it("sends her to the chat or the terminal without the right", () => {
    const html = read({ forMe: true }, "none")
    expect(html).not.toContain('aria-label="Answer"')
    expect(html).toContain("answer it in the chat or in the agent&#x27;s terminal")
    // another person's ask says whose it is, without the right too
    expect(read({ forMe: false, mayAnswer: false, human: "ann" }, "none")).toContain("This ask is ann&#x27;s to answer")
  })

  it("an operator keeps the answer field while her memberAnswers says none (#796 review)", () => {
    // the server names memberAnswers for an operator too; her right may still build up,
    // and the page asks /v1/me again only on memberView (laterMe.ts) — so "none" must not
    // take her box away until a reload brings a word she never gets
    const page = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} onOpenThread={() => {}} onThread={() => {}}
      focus={{ id: "a1", by: "agent-x" }}
      operator={who({ operator: true, memberView: false, memberAnswers: "none" })} />)
    expect(page).toContain('aria-label="Answer"')
    expect(page).not.toContain("answer it in the chat")
    // and a member's view keeps the word: hers alone counts (#1341)
    const member = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} onOpenThread={() => {}} onThread={() => {}}
      focus={{ id: "a1", by: "agent-x" }}
      operator={who({ operator: false, memberView: true, memberAnswers: "none" })} />)
    expect(member).not.toContain('aria-label="Answer"')
    expect(member).toContain("answer it in the chat")
  })
})

describe("a member's shell (ADR-035)", () => {
  it("draws the graph (#1337) and polls no per-agent stats; an operator's shell keeps both", () => {
    const member = who({ operator: false, memberView: true })
    const html = renderToStaticMarkup(<App api={mockApi()} initialMe={member} />)
    expect(html).toContain('aria-label="Graph, folded"')
    expect(html).not.toContain(">Stats<")
    expect(html).toContain(">Asks<")
    expect(operatorReads(true, true)).toBe(false)
    expect(operatorReads(true, false)).toBe(true)
    const op = renderToStaticMarkup(<App api={mockApi()} initialMe={who({ operator: true })} />)
    expect(op).toContain('aria-label="Graph, folded"')
  })
})

describe("a member's asks open threads too (#796)", () => {
  // the tests render on the server, where no effect runs, so the counts read nothing here:
  // what is pinned is the thread button, which the member's view now shows like an operator's
  it("opens the thread from her asks like an operator", () => {
    const list = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} onOpenThread={() => {}} onThread={() => {}}
      operator={who({ operator: false, memberView: true })} />)
    expect(list).toContain("Open the thread")
  })
})

