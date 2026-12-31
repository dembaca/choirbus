// RT-6.55 step 5: the homes that take no record from the person now, in the dialog before a passkey is removed (#1768,
// #1812): no agent of theirs runs there, or the home is halted; and those where only the login's right is still to come.
import { describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
import { TrustRefused, type HomesAnswer } from "../api/types"
import { loadApprovals } from "../trust/approvalsStore"
import { loadFollows } from "../trust/followStore"
import { loadForeign } from "../trust/foreignStore"
import { loadMandate } from "../trust/mandateStore"
import { loadPattern } from "../trust/patternStore"
import { loads, unb64u } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import {
  all, approvals, buttons, came, click, DAY, everything, follow, given, html, mandate, NOT_AS_SHOWN, NOW, ORIGIN, pattern, person, plan, read,
  removalPage, requests, SIGN, table, words,
} from "./removalTestHelper"
import { NOWHERE } from "./approvalsSign"

removalPage(softPasskey(ORIGIN))

/** An agent of the person's in each of `homes`; the login may write `covered`. `waits`: the homes without an agent where
 * the login service gives the right too (#1902), none with one before 0.134.0. */
const agentsIn = (homes: string[], { waits, covered = [...homes, ...waits ?? []], left = 3600, iat }: { covered?: string[]; left?: number; iat?: () => number; waits?: string[] } = {}): void => {
  given.api.myAgents = async () => ({
    agents: homes.map((home) => ({ name: `a-${home}`, home, last_login: 0, ...(iat ? { approvals: { level: "most" as const, iat: iat() } } : {}) })),
    trust: { left, covered, ...(waits ? { waits } : {}) },
  })
}
const halt = async (...homes: string[]): Promise<void> => {
  const was = await given.api.homes()
  given.api.homes = async () => ({
    ...was, owned: was.owned.map((h) => homes.includes(h.name) ? { ...h, halt: { by: "s0", admin: false, at: 1 } } : h),
    member: (was.member ?? []).map((m) => homes.includes(m.name) ? { ...m, state: "halted" } : m),
  }) as HomesAnswer
}
const refused = () => new TrustRefused("refused", 403, null)
const idle = async (): Promise<void> => { await vi.waitFor(() => { expect(buttons().some((b) => b.props.disabled === true)).toBe(false) }, { timeout: 4000 }) }
const closed = async (): Promise<void> => { await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 4000 }) }
/** Clicks, and waits until the run has ended. */
const run = async (label: string): Promise<void> => {
  const before = given.prompts
  click(label)
  await vi.waitFor(() => { expect(given.prompts > before || given.order.length > 0).toBe(true) })
  await idle()
}
const kinds = {
  follow: { home: "shop", raw: follow, kept: () => loadFollows("ann").shop },
  mandate: { home: "garden", raw: mandate, kept: () => loadMandate("ann", "garden") },
  pattern: { home: "garden", raw: pattern, kept: () => loadPattern("ann", "garden") },
}
const each = Object.entries(kinds).map(([kind, k]) => [kind, k] as const)

describe("RT-6.55 step 5 a home that takes no record now (#1768, #1812)", () => {
  /** Changes something while the first passkey is asked for. */
  const during = (then: () => void): void => {
    const real = navigator.credentials
    vi.stubGlobal("navigator", { credentials: { get: async (o: CredentialRequestOptions) => { const got = await real.get(o); if (given.prompts === 1) then(); return got } } })
  }

  it.each(each)("no agent of the person's in the home: the row stays, the dialog says so before a click and signs nothing: %s", async (_kind, { home, raw }) => {
    given.answer = came([home, await raw(NOW - 9)])
    agentsIn(["meadow"])
    expect(await table()).toHaveLength(1)
    await read()
    expect(html()).toContain(`No agent of yours runs in ${home}: not signed again.`)
    expect(html()).not.toContain("signature")
    expect(words()).toEqual(["Cancel", "Remove only"])
    person()
    click("Remove only")
    await closed()
    expect([given.prompts, given.order]).toEqual([0, ["remove"]])
  })

  it("names several homes of one kind in one line", async () => {
    given.answer = came(["garden", await mandate(NOW - 9)], ["meadow", await mandate(NOW - 9, { home: "meadow" })], ["shop", await mandate(NOW - 9, { home: "shop" })])
    agentsIn(["shop"])
    await read()
    expect(html()).toContain("No agent of yours runs in garden, meadow: not signed again.")
    expect((await plan()).signs.map((a) => a.id)).toEqual(["mandate shop"])
  })

  it.each([["Require Signed Approvals", approvals], ["Accept foreign requests from", requests]] as const)("no agent in any home: a whole setting is not signed: %s", async (label, raw) => {
    given.answer = came(...all(await raw(NOW - 9)))
    agentsIn([])
    await read()
    expect(html()).toContain(label)
    expect(html()).toContain("No agent of yours runs in any home: not signed again.")
    expect(words()).toEqual(["Cancel", "Remove only"])
    expect((await plan()).signs).toEqual([])
  })

  it("a whole setting goes where an agent runs, and the dialog says which homes it does not reach", async () => {
    given.answer = came(...all(await approvals(NOW - 9)), ["shop", await approvals(NOW - 90, { default: "none", homes: [] })])
    agentsIn(["garden"])
    await read()
    expect(html()).toContain("No agent of yours runs in meadow, shop: not sent there.")
    expect(html()).not.toContain("Signing sets")
    person()
    given.refuse = (home) => home === "garden" ? null : refused()
    click(SIGN)
    await closed()
    expect(given.order).toEqual(["gesture 1", "send garden", "remove"])
    expect(loadApprovals("ann")).toMatchObject({ took: ["garden"], failed: [], old: { meadow: expect.any(Number), shop: expect.any(Number) } }) // the page can still send it there
  })

  it("signing sets nothing in a home it does not reach", async () => {
    given.answer = came(["garden", await approvals(NOW - 9, { default: "none", homes: [] })], ["shop", await approvals(NOW - 90, { default: "host", homes: [] })])
    agentsIn(["garden", "shop"])
    await read()
    expect(html()).toContain("Signing sets shop to “Off”.")
    agentsIn(["garden"])
    expect((await plan()).parts[0]?.sets).toBeUndefined()
  })

  it.each([
    ...each.map(([kind, { home, raw }]) => [kind, home, async () => came([home, await raw(NOW - 9)])] as const),
    ["a whole setting", "garden", async () => came(...all(await approvals(NOW - 9)))] as const,
  ])("an agent runs and only the login's right is still to come: signed, and a refusal keeps the passkey: %s", async (_kind, home, answer) => {
    given.answer = await answer()
    agentsIn([home], { covered: [] })
    await read()
    expect(html()).toContain("1 signature")
    expect(html()).not.toContain("not signed again")
    person()
    given.refuse = refused
    await run(SIGN)
    expect(html()).toContain("0 of 1 signed")
    expect(given.order).toEqual(["gesture 1"])
    given.refuse = (h) => h === home ? null : refused() // the right came
    click("Try again")
    await closed()
    expect([given.prompts, given.order]).toEqual([1, ["gesture 1", `send ${home}`, "remove"]])
  })

  it("a right that is there by the sending lets everything through", async () => {
    given.answer = came(["garden", await pattern(NOW - 9)], ...all(await approvals(NOW - 9)))
    agentsIn(["garden"], { covered: [] })
    await read()
    person()
    during(() => { agentsIn(["garden"]) })
    given.refuse = (home) => home === "garden" ? null : refused()
    click(SIGN)
    await closed()
    expect(given.order).toEqual(["gesture 1", "send garden", "gesture 2", "send garden", "remove"])
  })

  it("a right still to come in one of the agents' homes stops the removal of a whole setting", async () => {
    given.answer = came(...all(await approvals(NOW - 9)))
    agentsIn(["garden", "shop"], { covered: ["garden"] })
    await read()
    expect(html()).toContain("No agent of yours runs in meadow: not sent there.")
    person()
    given.refuse = (home) => home === "garden" ? null : refused()
    await run(SIGN)
    expect(given.order).toEqual(["gesture 1", "send garden"])
    expect(html()).toContain("0 of 1 signed")
    given.refuse = (home) => home === "meadow" ? refused() : null
    click("Try again")
    await closed()
    expect([given.prompts, given.order]).toEqual([1, ["gesture 1", "send garden", "send shop", "remove"]])
  })

  it("a halted home takes none, though an agent is listed there, and stops no whole setting", async () => {
    given.answer = came(["garden", await pattern(NOW - 9)], ["shop", await follow(NOW - 9)], ...all(await approvals(NOW - 9)))
    agentsIn(["meadow", "garden", "shop"])
    await halt("garden", "shop")
    await read()
    expect(html()).toContain("garden is halted: not signed again.")
    expect(html()).toContain("shop is halted: not signed again.")
    expect(html()).toContain("garden, shop are halted: not sent there.")
    person()
    given.refuse = (home) => home === "meadow" ? null : refused()
    click(SIGN)
    await closed()
    expect(given.order).toEqual(["gesture 1", "send meadow", "remove"])
  })

  it("a whole setting that only halted homes would take is not signed", async () => {
    given.answer = came(...all(await approvals(NOW - 9)))
    agentsIn(["garden"])
    await halt("garden")
    await read()
    expect(html()).toContain("The homes of your agents are halted: not signed again.")
    expect(words()).toEqual(["Cancel", "Remove only"])
    agentsIn([])
    expect((await plan()).parts[0]).toMatchObject({ nowhere: "agent", signs: [] })
  })

  it.each([
    ["the login service has no such list", async () => null],
    ["the console says nothing of the right", async () => ({ agents: [] })],
  ])("where the page cannot know, all is signed and a refusal stops the removal: %s", async (_why, answer) => {
    given.answer = came(["shop", await follow(NOW - 9)], ["garden", await mandate(NOW - 9)], ["garden", await pattern(NOW - 9)])
    given.api.myAgents = answer
    await read()
    expect(html()).toContain("3 signatures")
    person()
    given.refuse = refused
    await run(SIGN)
    expect(html()).toContain("0 of 3 signed")
    expect(given.order).toEqual(["gesture 1", "gesture 2", "gesture 3"])
    for (const { kept } of Object.values(kinds)) expect(kept() ?? null).toBeNull()
  })

  it("a whole setting that no home took is not signed, and no copy of it is kept", async () => {
    given.answer = came(...all(await approvals(NOW - 9)), ...all(await requests(NOW - 9)))
    given.api.myAgents = async () => ({ agents: [] })
    await read()
    person()
    given.refuse = refused
    await run(SIGN)
    // no agent anywhere and nothing known of the login's right: each refusal counts, none is passed over
    expect(html()).toContain("Require Signed Approvals: not signed (The bus refused it")
    expect(html()).not.toContain(NOWHERE)
    expect(html()).toContain("0 of 2 signed")
    expect([given.order.includes("remove"), loadApprovals("ann"), loadForeign("ann")]).toEqual([false, null, null])
  })

  it.each([
    ["approvals", approvals, loadApprovals],
    ["foreign requests", requests, loadForeign],
  ] as const)("a home known to have no agent where the login's right is not read: a refusal there keeps the passkey: %s", async (_kind, raw, kept) => {
    given.answer = came(...all(await raw(NOW - 9)))
    given.api.myAgents = async () => ({ agents: [{ name: "a-garden", home: "garden", last_login: 0 }] })   // no trust state
    await read()
    expect(html()).not.toContain("not sent there")
    person()
    given.refuse = (home) => home === "meadow" ? refused() : null
    await run(SIGN)
    expect(html()).toContain("0 of 1 signed")
    expect(given.order).toEqual(["gesture 1", "send garden", "send shop"])
    expect(given.props.remove).not.toHaveBeenCalled()
    given.refuse = () => null
    click("Try again")
    await closed()
    expect([given.prompts, given.order.slice(3)]).toEqual([1, ["send meadow", "remove"]])
    expect(kept("ann")).toMatchObject({ took: ["garden", "shop", "meadow"], failed: [] })
  })

  it.each([
    ["approvals", approvals, loadApprovals],
    ["foreign requests", requests, loadForeign],
  ] as const)("a home without an agent while the console does not know the login service's list: a refusal there keeps the passkey: %s", async (_kind, raw, kept) => {
    given.answer = came(...all(await raw(NOW - 9)))
    given.api.myAgents = async () => ({ agents: [{ name: "a-garden", home: "garden", last_login: 0 }], trust: { left: 3600, covered: ["garden"], waits_known: false as const } })
    await read()
    expect(html()).not.toContain("not sent there")
    expect(html()).not.toContain("No agent of yours runs")
    person()
    given.refuse = (home) => home === "meadow" ? refused() : null
    await run(SIGN)
    expect(html()).toContain("0 of 1 signed")
    expect(given.order).toEqual(["gesture 1", "send garden", "send shop"])
    expect(given.props.remove).not.toHaveBeenCalled()
    given.refuse = () => null
    click("Try again")
    await closed()
    expect([given.prompts, given.order.slice(3)]).toEqual([1, ["send meadow", "remove"]])
    expect(kept("ann")).toMatchObject({ took: ["garden", "shop", "meadow"], failed: [] })
  })

  it.each([
    ["the list of agents is not read", () => { given.api.myAgents = async () => null }],
    ["the list names no agent there", () => { agentsIn([]) }],
    ["the list names an agent there", () => { agentsIn(["garden"]) }],
  ] as const)("only halted homes: the dialog says that they are halted, and nothing of agents it cannot know: %s", async (_what, list) => {
    given.answer = came(...all(await approvals(NOW - 9)))
    list()
    await halt("meadow", "garden", "shop")
    await read()
    expect(html()).toContain("The homes of your agents are halted: not signed again.")
    expect(html()).not.toContain("No agent of yours runs")
    expect(words()).toEqual(["Cancel", "Remove only"])
    expect((await plan()).parts[0]).toMatchObject({ nowhere: "halted", signs: [] })
  })

  it("a halted home beside open ones and a list of agents that is not read: nothing says that no home takes the setting", async () => {
    given.answer = came(...all(await approvals(NOW - 9)))
    given.api.myAgents = async () => null
    await halt("garden")
    await read()
    expect(html()).not.toContain("The homes of your agents are halted")
    expect(html()).not.toContain("No agent of yours runs in any home")
    expect((await plan()).parts[0]?.nowhere).toBeUndefined()
  })

  it("signs what a home takes, then removes; the others end", async () => {
    given.answer = came(["shop", await follow(NOW - 9)], ["garden", await mandate(NOW - 9)], ["garden", await pattern(NOW - 9)])
    agentsIn(["garden"])
    await read()
    expect(html()).toContain("2 signatures")
    person()
    click(SIGN)
    await closed()
    expect(given.order).toEqual(["gesture 1", "send garden", "gesture 2", "send garden", "remove"])
  })

  it("a refusal in the middle stops the removal, and \"Try again\" sends only what is open", async () => {
    given.answer = came(["shop", await follow(NOW - 9)], ["garden", await mandate(NOW - 9)], ["garden", await pattern(NOW - 9)])
    agentsIn(["garden", "shop"])
    await read()
    person()
    given.refuse = (home) => given.prompts === 2 && home === "garden" ? refused() : null
    await run(SIGN)
    expect(html()).toContain("Accept tasks from: garden: not signed (The bus refused it")
    expect(html()).toContain("2 of 3 signed")
    expect(given.order).toEqual(["gesture 1", "send shop", "gesture 2", "gesture 3", "send garden"])
    given.order = []
    click("Try again")
    await closed()
    expect([given.prompts, given.order]).toEqual([3, ["send garden", "remove"]])
  })

  it.each(each)("an agent that ends between the reading and the sending: nothing is sent or removed, then the dialog reads anew: %s", async (_kind, { home, raw, kept }) => {
    given.answer = came([home, await raw(NOW - 9)])
    agentsIn([home])
    await read()
    person()
    during(() => { agentsIn([]) })
    await run(SIGN)
    expect(html()).toContain("not signed (Changed meanwhile")
    expect([given.order, kept() ?? null]).toEqual([["gesture 1"], null])
    click("Try again")
    await read()
    expect(html()).toContain(`No agent of yours runs in ${home}: not signed again.`)
    expect(words()).toEqual(["Cancel", "Remove only"])
  })

  it.each([
    ["an agent starts where the dialog said none runs", () => { agentsIn(["garden", "shop"]) }],
    ["the last agent ends", () => { agentsIn([]) }],
  ])("%s, once all is signed: nothing is removed on what the dialog said", async (_what, change) => {
    given.answer = came(["shop", await follow(NOW - 9)], ["garden", await pattern(NOW - 9)])
    agentsIn(["garden"])
    await read()
    person()
    const send = given.api.trustSend
    given.api.trustSend = async (b) => { await send(b); change() }
    await run(SIGN)
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    expect(given.order).toEqual(["gesture 1", "send garden"])
  })

  it("the last agent ends elsewhere: a whole setting is not sent on what the dialog said", async () => {
    given.answer = came(["shop", await approvals(NOW - 9)])
    agentsIn(["garden"])
    await read()
    expect(html()).toContain("No agent of yours runs in shop: not sent there.")
    person()
    during(() => { agentsIn([]) })
    await run(SIGN)
    expect(html()).toContain("not signed (Changed meanwhile")
    expect(given.order).toEqual(["gesture 1"])
  })

  it("a home halted between the reading and the sending counts as changed too", async () => {
    given.answer = came(["garden", await pattern(NOW - 9)])
    agentsIn(["garden"])
    const halted = await (async () => { const open = given.api.homes; await halt("garden"); const now = given.api.homes; given.api.homes = open; return now })()
    await read()
    person()
    during(() => { given.api.homes = halted })
    await run(SIGN)
    expect(html()).toContain("not signed (Changed meanwhile")
    expect(given.order).toEqual(["gesture 1"])
  })

  it("an agent that states the number just signed is no newer setting", async () => {
    given.answer = came(...await everything(NOW - 2 * DAY))
    let iat = 0
    agentsIn(["meadow", "garden", "shop"], { iat: () => iat })
    await read()
    person()
    const send = given.api.trustSend
    given.api.trustSend = async (b) => {
      await send(b)
      const o = loads(unb64u((loads(new TextEncoder().encode(b.envelope)) as { object: string }).object)) as { kind: string; iat: number }
      if (o.kind === "chat-approvals") iat = o.iat
    }
    click(SIGN)
    await closed()
    expect(given.order.at(-1)).toBe("remove")
  })
})

describe("RT-6.55 step 5 a setting that waits in a home without an agent (#1902)", () => {
  it("is signed again and sent there too: nothing of it ends with the key", async () => {
    given.answer = came(...all(await approvals(NOW - 9)), ...all(await requests(NOW - 9)))
    agentsIn(["garden"], { waits: ["meadow", "shop"] })
    await read()
    expect(html()).not.toContain("No agent of yours runs")
    expect(html()).toContain("2 signatures")
    person()
    click(SIGN)
    await closed()
    expect(given.order).toEqual(["gesture 1", "send garden", "send meadow", "send shop", "gesture 2", "send garden", "send meadow", "send shop", "remove"])
    expect(loadApprovals("ann")).toMatchObject({ took: ["garden", "meadow", "shop"], failed: [], old: {} })
  })

  it("a refusal there keeps the passkey, and \"Try again\" sends only what is open", async () => {
    given.answer = came(...all(await approvals(NOW - 9)))
    agentsIn(["garden"], { waits: ["meadow", "shop"], covered: ["garden", "shop"] })   // meadow's right is still to come
    await read()
    expect(html()).not.toContain("not sent there")
    person()
    given.refuse = (home) => home === "meadow" ? refused() : null
    await run(SIGN)
    expect(html()).toContain("0 of 1 signed")
    expect(given.order).toEqual(["gesture 1", "send garden", "send shop"])
    expect(given.props.remove).not.toHaveBeenCalled()
    given.refuse = () => null
    click("Try again")
    await closed()
    expect([given.prompts, given.order.slice(3)]).toEqual([1, ["send meadow", "remove"]])
  })

  it("with a login service before 0.134.0 the bar stays: said before the click, and a refusal there stops nothing", async () => {
    given.answer = came(...all(await approvals(NOW - 9)))
    agentsIn(["garden"])                                    // the trust state names no home that waits
    await read()
    expect(html()).toContain("No agent of yours runs in meadow, shop: not sent there.")
    person()
    given.refuse = (home) => home === "garden" ? null : refused()
    click(SIGN)
    await closed()
    expect(given.order).toEqual(["gesture 1", "send garden", "remove"])
  })

  it("a halted home takes none, also where the setting waited: the dialog says so, and its refusal stops nothing", async () => {
    given.answer = came(...all(await approvals(NOW - 9)))
    agentsIn(["garden"], { waits: ["meadow", "shop"] })
    await halt("meadow")
    await read()
    expect(html()).toContain("meadow is halted: not sent there.")
    expect(html()).not.toContain("No agent of yours runs")
    person()
    given.refuse = (home) => home === "meadow" ? refused() : null
    click(SIGN)
    await closed()
    expect(given.order).toEqual(["gesture 1", "send garden", "send shop", "remove"])
  })

  it("a home with no record yet gets the setting, and the dialog says what that sets there", async () => {
    given.answer = came(["garden", await approvals(NOW - 9, { default: "none", homes: [] })])
    agentsIn(["garden"], { waits: ["meadow"] })
    await read()
    expect(html()).toContain("Signing sets meadow to “Off”.")   // shop: neither an agent nor a right, so nothing goes there
    expect((await plan()).parts[0]?.sets?.map((s) => s.home)).toEqual(["meadow"])
    agentsIn(["garden"])                                    // an older login service: it is not sent there, so nothing is set
    expect((await plan()).parts[0]?.sets).toBeUndefined()
  })

  it("no agent anywhere: the setting is still signed for the homes where it waits", async () => {
    given.answer = came(...all(await approvals(NOW - 9)))
    agentsIn([], { waits: ["garden", "meadow", "shop"] })
    expect((await plan()).parts[0]).toMatchObject({ signs: [{ kind: "chat-approvals" }] })
    expect((await plan()).parts[0]?.nowhere).toBeUndefined()
    agentsIn([])
    expect((await plan()).parts[0]).toMatchObject({ nowhere: "agent", signs: [] })
  })

  it.each(each)("a follow, a mandate and a pattern wait nowhere: without an agent of theirs the home is not signed: %s", async (_kind, { home, raw }) => {
    given.answer = came([home, await raw(NOW - 9)])
    agentsIn(["meadow"], { waits: ["garden", "shop"] })
    await read()
    expect(html()).toContain(`No agent of yours runs in ${home}: not signed again.`)
    expect(words()).toEqual(["Cancel", "Remove only"])
  })

  it("a pattern that is signed again keeps its reviewers beside a setting that waits (RT-6.70 step 8)", async () => {
    given.answer = came(["garden", await pattern(NOW - 9, { reviewers: "designated" })], ...all(await approvals(NOW - 9)))
    agentsIn(["garden"], { waits: ["meadow", "shop"] })
    await read()
    expect(html()).not.toContain("No agent of yours runs") // the setting beside it reaches every home
    person()
    click(SIGN)
    await closed()
    expect(loadPattern("ann", "garden")).toMatchObject({ reviewers: true })
    // the setting went to the homes where it waits, the pattern to its own home alone
    expect(given.order).toEqual(["gesture 1", "send garden", "send meadow", "send shop", "gesture 2", "send garden", "remove"])
  })

  it("a halted home takes no foreign requests either: the dialog says so, and its refusal stops nothing", async () => {
    given.answer = came(...all(await requests(NOW - 9)))
    agentsIn(["garden"], { waits: ["meadow", "shop"] })
    await halt("shop")
    await read()
    expect(html()).toContain("shop is halted: not sent there.")
    expect(html()).not.toContain("No agent of yours runs")
    person()
    given.refuse = (home) => home === "shop" ? refused() : null
    click(SIGN)
    await closed()
    expect(given.order).toEqual(["gesture 1", "send garden", "send meadow", "remove"])
    expect(loadForeign("ann")).toMatchObject({ took: ["garden", "meadow"], failed: [] })
  })

  it("foreign requests in a home just added, whose right is still to come: a refusal there keeps the passkey", async () => {
    given.answer = came(...all(await requests(NOW - 9)))
    agentsIn(["garden"], { waits: ["meadow", "shop"], covered: ["garden", "shop"] })   // meadow waits for the session's renewal
    await read()
    expect(html()).not.toContain("not sent there")
    person()
    given.refuse = (home) => home === "meadow" ? refused() : null
    await run(SIGN)
    expect(html()).toContain("0 of 1 signed")
    expect(given.props.remove).not.toHaveBeenCalled()
    given.refuse = () => null
    click("Try again")
    await closed()
    expect([given.prompts, given.order]).toEqual([1, ["gesture 1", "send garden", "send shop", "send meadow", "remove"]])
  })
})
