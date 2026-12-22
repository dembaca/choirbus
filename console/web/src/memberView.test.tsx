import { describe, expect, it } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"
import { mockApi } from "./api/mock"
import type { Ask, Operator } from "./api/types"
import { App, operatorReads, roleOf } from "./App"
import { Asks, readOnlyOf, Unfolded } from "./ui/Asks"
import { MEMBER_NAV, NAV, TopBar } from "./ui/TopBar"

// ADR-035 point 5: a member who is no operator reads her own sphere: Agents, Asks, Progress and
// Manage, never Stats; her asks read only (no answer, no thread), with no graph.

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

  it("reads an ask with neither answer buttons nor a thread", () => {
    const html = renderToStaticMarkup(<Unfolded api={mockApi()} ask={ask} fresh={0} onThread={null} />)
    expect(html).not.toContain("Chat with agent")
    expect(html).not.toContain('aria-label="Answer"')
    expect(html).toContain("answer it in the chat")
    expect(html).toContain(">go<")
    const list = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} onThread={() => {}}
      operator={who({ operator: false, memberView: true })} />)
    expect(list).not.toContain("Open the thread")
    const op = renderToStaticMarkup(<Asks api={mockApi()} asks={[ask]} onThread={() => {}}
      operator={who({ operator: true })} />)
    expect(op).toContain("Open the thread")
  })
})

describe("a member answers her own asks (#1341)", () => {
  const read = (over: Partial<typeof ask>, memberAnswers?: "yes" | "none" | "old_login_service") =>
    renderToStaticMarkup(<Unfolded api={mockApi()} ask={{ ...ask, ...over }} fresh={0} onThread={null}
      memberAnswers={memberAnswers} />)

  it("shows the answer box for an ask she may answer, without a thread", () => {
    for (const over of [{ forMe: true }, { forMe: false, mayAnswer: true }]) {
      const html = read({ ...over, end: "open" as const }, "yes")
      expect(html).toContain('aria-label="Answer"')
      expect(html).not.toContain("Chat with agent")
      expect(html).not.toContain("read its thread")
    }
  })

  it("says whose ask it is where it is not hers", () => {
    const html = read({ forMe: false, mayAnswer: false, human: "ann" }, "yes")
    expect(html).not.toContain('aria-label="Answer"')
    expect(html).toContain("This ask is ann&#x27;s to answer")
  })

  it("sends her to the terminal without the right, and names an old login service", () => {
    for (const answers of ["none", "old_login_service"] as const) {
      const html = read({ forMe: true }, answers)
      expect(html).not.toContain('aria-label="Answer"')
      expect(html).toContain("answer it in the agent&#x27;s terminal")
      expect(html.includes("older than 0.131.0")).toBe(answers === "old_login_service")
    }
  })
})

describe("a member's shell (ADR-035)", () => {
  it("draws no graph and polls no per-agent stats; an operator's shell keeps both", () => {
    const member = who({ operator: false, memberView: true })
    const html = renderToStaticMarkup(<App api={mockApi()} initialMe={member} />)
    expect(html).not.toContain('aria-label="Graph, folded"')
    expect(html).not.toContain(">Stats<")
    expect(html).toContain(">Asks<")
    expect(operatorReads(true, true)).toBe(false)
    expect(operatorReads(true, false)).toBe(true)
    const op = renderToStaticMarkup(<App api={mockApi()} initialMe={who({ operator: true })} />)
    expect(op).toContain('aria-label="Graph, folded"')
  })
})

describe("a member's asks read no thread (ADR-035)", () => {
  // the tests render on the server, where no effect runs: what the thread counts would read is
  // the asks readOnlyOf hands useCounts, so that is what is pinned here
  it("hands the thread counts no ask and opens no thread", () => {
    const open = () => {}
    expect(readOnlyOf(who({ operator: false, memberView: true }), [ask], open))
      .toEqual({ counted: [], thread: null })
    expect(readOnlyOf(who({ operator: true }), [ask], open)).toEqual({ counted: [ask], thread: open })
    expect(readOnlyOf(null, [ask], open)).toEqual({ counted: [ask], thread: open })
  })
})

