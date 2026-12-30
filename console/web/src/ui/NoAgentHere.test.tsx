import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { HomeRecord, MyAgent } from "../api/types"
import { mockApi } from "../api/mock"
import { HomeForms, NoAgentHere } from "./Homes"
import { SignPair, NO_RIGHT_TIP } from "./ApprovalsHome"
import { Quiet } from "./SignedApprovals"
import { agentIn, gated, maySave, signGate, NO_AGENT_TIP, type Mine } from "./useMyAgents"

// the page's components read the browser's location; static markup does not run their effects
beforeEach(() => { vi.stubGlobal("location", { hostname: "console.example" }) })
afterEach(() => { vi.unstubAllGlobals() })

type Props = { children?: ReactNode; [k: string]: unknown }

/** Every host element of a tree of hook-free components, the components called. */
function hostElements(node: ReactNode, out: ReactElement<Props>[] = []): ReactElement<Props>[] {
  if (Array.isArray(node)) { node.forEach((n) => hostElements(n as ReactNode, out)); return out }
  if (!isValidElement(node)) return out
  const el = node as ReactElement<Props>
  if (typeof el.type === "function") {
    return hostElements((el.type as (p: Props) => ReactNode)(el.props), out)
  }
  out.push(el)
  return hostElements(el.props.children, out)
}

const mineOf = (agents: Mine["agents"], trust?: Mine["trust"]): Mine =>
  ({ agents, ...(trust ? { trust } : {}) })
const agent = (over: Partial<MyAgent> = {}): MyAgent =>
  ({ name: "agent-a", home: "dev", last_login: 0, ...over })

const home = (over: Partial<HomeRecord> = {}): HomeRecord =>
  ({ name: "alpha", owner: "u-dion-0001", public: false, members: [], ...over })

describe("the trust state of the login over the person's own agents (#1812)", () => {
  it("knows an agent of hers only where the list says so", () => {
    expect(agentIn(mineOf(undefined), "dev")).toBeUndefined()      // not read yet
    expect(agentIn(mineOf(null), "dev")).toBeUndefined()          // an older login service: no list
    expect(agentIn(mineOf([agent()]), "dev")).toBe(true)
    expect(agentIn(mineOf([]), "dev")).toBe(false)
  })

  it("gates a home's saves only where the page can know", () => {
    const agents = [agent()]
    expect(maySave(mineOf(undefined), "dev")).toBeUndefined()    // the list is not read
    expect(maySave(mineOf(null), "dev")).toBeUndefined()          // an older login service
    expect(maySave(mineOf(agents), "dev")).toBeUndefined()        // an older console server: no trust state
    // no agent of hers runs there: nothing to renew, the badge's case
    expect(maySave(mineOf([agent()], { left: 480, covered: ["dev"] }), "ops")).toBe(false)
    // her agent runs there, and the credential may write it
    expect(maySave(mineOf(agents, { left: 480, covered: ["dev"] }), "dev")).toBe(true)
    // the right has not renewed onto the credential yet: Save stays off until it has
    expect(maySave(mineOf(agents, { left: 480, covered: [] }), "dev")).toBe(false)
    // the login's window is over: Save stays on, the login pop-up fetches the right at the click
    expect(maySave(mineOf(agents, { left: 0, covered: [] }), "dev")).toBe(true)
  })
})

describe("the window of an answer that stays standing (#1812)", () => {
  it("counts the window down from when the answer came, then knows nothing", () => {
    const at = 1_000_000
    const mine: Mine = { agents: [agent({ home: "dev" })], trust: { left: 120, covered: [] }, at }
    expect(maySave(mine, "dev", at + 119_000)).toBe(false)       // the read failed since: still the old word
    expect(maySave(mine, "dev", at + 120_000)).toBeUndefined()   // its window ran out: no gate
    expect(maySave(mine, "ops", at + 500_000)).toBe(false)       // no agent there, whatever the window
    // a list older than 15 minutes says nothing any more: an agent's credential holds that long
    expect(agentIn(mine, "ops", at + 900_000)).toBe(false)
    for (const home of ["ops", "dev"]) {
      expect(agentIn(mine, home, at + 900_001)).toBeUndefined()
      expect(maySave(mine, home, at + 900_001)).toBeUndefined()
    }
    expect(signGate({ ...mine, agents: [] }, ["ops"], at + 900_000)).not.toBeNull()
    expect(signGate({ ...mine, agents: [] }, ["ops"], at + 900_001)).toBeNull()
    // a window the server itself called over keeps Save on: the pop-up fetches the right at the click
    expect(maySave({ ...mine, trust: { left: 0, covered: [] } }, "dev", at + 1)).toBe(true)
  })
})

describe("what a gated button carries (#1812)", () => {
  it("is off with the reason as its tooltip, and keeps its own tooltip otherwise", () => {
    expect(gated(true, false, "Renew")).toEqual({ disabled: true, title: NO_RIGHT_TIP })
    expect(gated(false, false, "Renew")).toEqual({ disabled: false, title: "Renew" })
    expect(gated(false, true)).toEqual({ disabled: true, title: undefined })
  })

  it("names the picked homes that may not be written, else that none of her agents' homes may", () => {
    const mine = mineOf([agent({ home: "dev" })], { left: 300, covered: ["dev"] })
    expect(signGate(mine, ["dev"])).toBeNull()
    expect(signGate(mine, ["dev", "ops", "lab"])).toContain("in ops, lab,")
    expect(signGate(mineOf([agent({ home: "dev" })], { left: 300, covered: [] }), [])).toBe(NO_AGENT_TIP)
    expect(signGate(mineOf([], { left: 300, covered: [] }), [])).toBe(NO_AGENT_TIP)
    expect(signGate(mineOf(undefined, { left: 300, covered: [] }), ["ops"])).toBeNull()   // the list is not read
    expect(signGate(mineOf([]), ["ops"])).toBeNull()                                       // no trust state
  })
})

describe("an open home where no agent of hers runs (#1812)", () => {
  const forms = (over: { home?: Partial<HomeRecord>; noAgent?: boolean; onAddAgent?: (h: string) => void } = {}) => {
    const tree = <HomeForms home={home(over.home)} by={{ api: mockApi(), anchor: "", view: null }}
      names={{}} agentsDraft={{}} setDraft={() => {}} setAgentsDraft={() => {}} onAct={() => {}}
      now={Date.now()} homes={{ own: [], member: [] }} noAgent={over.noAgent}
      onAddAgent={over.onAddAgent ?? (() => {})} />
    return { html: renderToStaticMarkup(tree), tree }
  }

  it("says so above the first field, with the Add agent beside it", () => {
    const { html } = forms({ noAgent: true })
    expect(html).toContain("No agent of yours here")
    expect(html.indexOf("No agent of yours here")).toBeLessThan(html.indexOf('aria-label="Description of alpha"'))
    expect(html).toContain('aria-label="Add agent to alpha"')
    const calls: string[] = []
    const badge = <NoAgentHere home="alpha" onAddAgent={(h) => { calls.push(h) }} />
    ;(hostElements(badge).find((e) => e.type === "button" && e.props["aria-label"] === "Add agent to alpha")?.props.onClick as () => void)()
    expect(calls).toEqual(["alpha"])
  })

  it("says nothing where an agent of hers runs, or the page cannot know, or the home is halted", () => {
    expect(forms().html).not.toContain("No agent of yours here")          // noAgent not established
    expect(forms({ noAgent: true, home: { halt: { by: "u-dion-0001", admin: true, at: 1, why: "audit" } } }).html)
      .not.toContain("No agent of yours here")
    expect(renderToStaticMarkup(<NoAgentHere home="alpha" />)).not.toContain("Add agent")  // no drawer to open
  })
})

describe("the gated Save and Sign of the settings that need the trust right (#1812)", () => {
  it("keeps a pair's Sign off while the home may not be saved, and says why", () => {
    const gated = renderToStaticMarkup(<SignPair a={{ busy: false, discard: () => {}, sign: () => {}, noRight: true }} />)
    expect(gated).toContain('title="' + NO_RIGHT_TIP.replace(/'/g, "&#x27;") + '"')
    expect(gated).toMatch(/<button type="button" class="homes-primary" disabled[^>]*>Sign</)
    expect(gated).toMatch(/<button type="button">Discard</)            // a pick may still go away
    const open = renderToStaticMarkup(<SignPair a={{ busy: false, discard: () => {}, sign: () => {} }} />)
    expect(open).toMatch(/<button type="button" class="homes-primary">Sign</)
  })
})

describe("the box's Renew and the Sign of what waits for a signature (#1812)", () => {
  const quiet = (boxOff: string | undefined, due: number): string => renderToStaticMarkup(<Quiet
    a={{ held: null, now: 0, ended: null } as never} f={{ saved: null, ended: null } as never}
    s={{ renewable: true, busy: false, renew: () => {}, ...(boxOff ? { boxOff } : {}) } as never}
    all={{ due, busy: false, open: () => {} } as never} />)
  const button = (markup: string, label: RegExp): string => label.exec(markup)?.[0] ?? ""

  it("stay off, with the reason, where no home of her agents may be written", () => {
    const renew = /<button[^>]*aria-label="Renew"[^>]*>/, sign = /<button[^>]*class="homes-primary"[^>]*>(?=Sign)/
    expect(button(quiet(NO_AGENT_TIP, 0), renew)).toContain('disabled=""')
    expect(button(quiet(NO_AGENT_TIP, 0), renew)).toContain(`title="${NO_AGENT_TIP.replace(/'/g, "&#x27;")}"`)
    expect(button(quiet(undefined, 0), renew)).toContain('title="Renew"')
    expect(button(quiet(undefined, 0), renew)).not.toContain("disabled")
    expect(button(quiet(NO_AGENT_TIP, 2), sign)).toContain('disabled=""')
    expect(button(quiet(NO_AGENT_TIP, 2), sign)).toContain(`title="${NO_AGENT_TIP.replace(/'/g, "&#x27;")}"`)
    expect(button(quiet(undefined, 2), sign)).not.toBe("")
    expect(button(quiet(undefined, 2), sign)).not.toContain("disabled")
  })
})
