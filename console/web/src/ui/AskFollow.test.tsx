import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import type { Ask, MyAgent } from "../api/types"
import { followPlace, asPlace, placeOfSearch, searchOf } from "../nav"
import { ANSWER_START, answerStep, AnswerView } from "./Asks"
import { followsNow, heldFollows, offerFor, type FollowOffers } from "./AskFollow"
import { agentsText, FOLLOW_DEFAULT, followsIn, offersSave, OtherHomes, type SavedFollow } from "./TrustFollow"

const NOW = 1_800_000_000
const ASK = { id: "n1:projekt-x:7", by: "agent-a", home: "projekt-x", kind: "approval", forMe: true, end: "open" } as unknown as Ask
const HOME = { name: "projekt-x", owner: "sub-alice", owner_anchor: "a.lice", state: "active" as const }
const offers = (saved: Record<string, SavedFollow> = {}, onFollow = vi.fn()): FollowOffers =>
  ({ member: [HOME], names: { "sub-alice": "alice" }, saved, mine: new Set(["agent-a"]), onFollow })
const noop = () => {}

describe("RT-6.54 step 9: an ask's \"Yes, and accept tasks from <owner> here\"", () => {
  it("is offered again once the first passkey ended a follow without a signature (RT-6.64)", () => {
    const s: SavedFollow = { ...FOLLOW_DEFAULT, on: true, until: NOW + 60, owner: "a.lice", unsigned: true }
    const offered = (keys: Parameters<typeof heldFollows>[1], saved = s) =>
      offerFor(ASK, ["yes", "no"], offers(heldFollows({ "projekt-x": saved }, keys)), NOW) !== null
    expect((["never", "unread", "key", "gone"] as const).map((k) => offered(k))).toEqual([false, false, true, true])
    expect(offered("key", { ...s, unsigned: undefined })).toBe(false)
  })

  it("is offered for the person's own yes-or-no ask in a home of another person she does not follow", () => {
    const o = offerFor(ASK, ["yes", "no"], offers(), NOW)
    expect(o).toMatchObject({ home: "projekt-x", owner: "alice" })
    expect(offerFor(ASK, ["yes", "no"], null, NOW)).toBeNull()                           // the list did not come
    expect(offerFor({ ...ASK, forMe: false }, ["yes", "no"], offers(), NOW)).toBeNull()   // another person's ask
    expect(offerFor({ ...ASK, forMe: null }, ["yes", "no"], offers(), NOW)).toBeNull()
    expect(offerFor({ ...ASK, by: "agent-of-bob" }, ["yes", "no"], offers(), NOW)).toBeNull()   // not her own agent's ask
    expect(offerFor(ASK, ["yes", "no"], { ...offers(), mine: new Set() }, NOW)).toBeNull()       // none of hers signed in
    expect(offerFor({ ...ASK, end: "expired" }, ["yes", "no"], offers(), NOW)).toBeNull()
    expect(offerFor({ ...ASK, home: "my-own" }, ["yes", "no"], offers(), NOW)).toBeNull() // no home of another person
    expect(offerFor(ASK, ["a", "b", "c"], offers(), NOW)).toBeNull()                      // no yes among A to C
    expect(offerFor(ASK, [], offers(), NOW)).toBeNull()
    const noAnchor = { ...offers(), member: [{ ...HOME, owner_anchor: undefined }] }
    expect(offerFor(ASK, ["yes", "no"], noAnchor, NOW)).toBeNull()                         // nobody to name
    expect(offerFor(ASK, ["yes", "no"], { ...offers(), member: [{ ...HOME, state: "halted" as const }] }, NOW)).toBeNull()
  })

  it("is not offered while this browser signed a follow in force there", () => {
    const s: SavedFollow = { ...FOLLOW_DEFAULT, on: true, until: NOW + 60, owner: "a.lice" }
    expect(followsNow(s, "a.lice", NOW)).toBe(true)
    expect(offerFor(ASK, ["yes", "no"], offers({ "projekt-x": s }), NOW)).toBeNull()
    expect(offerFor(ASK, ["yes", "no"], offers({ "projekt-x": s }), NOW + 60)).not.toBeNull()            // ran out
    expect(offerFor(ASK, ["yes", "no"], offers({ "projekt-x": { ...s, owner: "bob" } }), NOW)).not.toBeNull()   // names the old owner
    expect(offerFor(ASK, ["yes", "no"], offers({ "projekt-x": { ...s, on: false } }), NOW)).not.toBeNull()
    expect(followsNow({ ...s, whose: "any", owner: "bob" }, "a.lice", NOW)).toBe(true)                // follows the home
    expect(followsNow(undefined, "a.lice", NOW)).toBe(false)
  })

  it("opens the home's form through its place, and only a home's name is one", () => {
    const onFollow = vi.fn()
    offerFor(ASK, ["yes", "no"], offers({}, onFollow), NOW)?.go()
    expect(onFollow).toHaveBeenCalledWith("projekt-x")
    expect(searchOf(followPlace("projekt-x"))).toBe("?view=homes&follow=projekt-x")
    expect(placeOfSearch("?view=homes&follow=projekt-x")).toEqual({ view: "homes", follow: "projekt-x" })
    expect(placeOfSearch("?view=asks&follow=projekt-x")).toEqual({ view: "asks" })       // only the Manage page
    expect(placeOfSearch("?view=homes&follow=Projekt%20X")).toEqual({ view: "homes" })
    expect(placeOfSearch("?view=homes&follow=team_a")).toEqual({ view: "homes", follow: "team_a" })   // a home's name may hold "_"
    expect(asPlace({ view: "homes", follow: "projekt-x" })).toEqual({ view: "homes", follow: "projekt-x" })
    expect(asPlace({ view: "homes", follow: "a/b" })).toEqual({ view: "homes" })
  })

  it("is a third button that picks the yes; the confirm says the two acts apart", () => {
    const offer = { home: "projekt-x", owner: "alice", go: noop }
    const idle = renderToStaticMarkup(<AnswerView answers={["yes", "no"]} state={ANSWER_START}
      follow={{ offer, picked: false }} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(idle).toContain("Yes, and accept tasks from alice here")
    expect(idle).not.toContain("with your passkey")
    const picked = answerStep(ANSWER_START, { type: "pick", at: 0 })
    const html = renderToStaticMarkup(<AnswerView answers={["yes", "no"]} state={picked}
      follow={{ offer, picked: true }} onPick={noop} onSend={noop} onCancel={noop} />)
    for (const t of ["Send “yes”?", "to accept tasks from alice", "in projekt-x", "counts for this one ask",
      "only once you", "with your passkey"]) expect(html.replace(/\s+/g, " ")).toContain(t)
    expect(html.match(/aria-pressed="true"/g)).toHaveLength(1)              // the third button, not the plain yes
    // the plain yes picked: the offer stays a button, the confirm says nothing of a follow
    const plain = renderToStaticMarkup(<AnswerView answers={["yes", "no"]} state={picked}
      follow={{ offer, picked: false }} onPick={noop} onSend={noop} onCancel={noop} />)
    expect(plain).not.toContain("with your passkey")
    // without an offer the view is as before
    expect(renderToStaticMarkup(<AnswerView answers={["yes", "no"]} state={ANSWER_START}
      onPick={noop} onSend={noop} onCancel={noop} />)).not.toContain("accept tasks from")
  })
})

describe("RT-6.54 step 8: what her own agents in a home state", () => {
  const a = (name: string, home: string, pinned?: boolean, follows?: boolean): MyAgent =>
    ({ name, home, last_login: 0, ...(pinned === undefined ? {} : { pinned, follows: follows ?? false }) })

  it("counts the agents whose presence is known, per home", () => {
    const agents = [a("a1", "projekt-x", true, true), a("a2", "projekt-x", true, false), a("a3", "projekt-x", false, false),
      a("a4", "projekt-x"), a("b1", "other", true, true)]
    expect(agentsText(agents, "projekt-x")).toBe("Your agents here now: 2 of 3 on a host with your key pinned, 1 of 3 accepting its coordinator's tasks.")
    expect(agentsText([a("a4", "projekt-x")], "projekt-x")).toBeNull()   // not known is not "0 of 1"
    expect(agentsText(undefined, "projekt-x")).toBeNull()
    expect(agentsText(agents, "empty")).toBeNull()
  })

  it("stands in the home's row, and the form named by the place is open", () => {
    const me = { username: "ann", anchor: "ann" } as never
    vi.stubGlobal("localStorage", { getItem: () => null, setItem: noop, removeItem: noop })
    const html = renderToStaticMarkup(<OtherHomes api={{} as never} me={me} names={{ "sub-alice": "alice" }} member={[HOME]}
      agents={[a("a1", "projekt-x", true, false)]} open="projekt-x" />)
    expect(html).toContain("1 of 1 on a host with your key pinned, 0 of 1 accepting its coordinator&#x27;s tasks.")
    expect(html).toContain('aria-label="Accept tasks from in projekt-x"')                          // the form is open
    vi.unstubAllGlobals()
  })
})

describe("another home's passkey button (#1496)", () => {
  const off = FOLLOW_DEFAULT, on = { ...FOLLOW_DEFAULT, on: true }
  const stored: SavedFollow = { ...on, until: NOW + 60, owner: "alice" }

  it("is offered only where there is something to sign", () => {
    expect(offersSave(off, undefined, false)).toBe(false)
    expect(offersSave(off, { ...stored, on: false }, false)).toBe(false)
    expect(offersSave(on, undefined, false)).toBe(true)          // differs from what is stored
    expect(offersSave(on, stored, false)).toBe(true)             // renew, or a changed condition
    expect(offersSave(off, stored, false)).toBe(true)            // end what is stored
    expect(offersSave(off, undefined, true)).toBe(true)          // end what another browser signed
    expect(followsIn([{ name: "a", home: "projekt-x", last_login: 0, follows: true }], "projekt-x")).toBe(true)
    expect(followsIn([{ name: "a", home: "other", last_login: 0, follows: true }], "projekt-x")).toBe(false)
  })

  it("on Off shows neither the end date nor the button, unless an agent there still follows", () => {
    vi.stubGlobal("localStorage", { getItem: () => null, setItem: noop, removeItem: noop })
    const row = (follows: boolean) => renderToStaticMarkup(<OtherHomes api={{} as never} me={{ username: "ann", anchor: "ann" } as never}
      names={{}} member={[HOME]} open="projekt-x" agents={[{ name: "a", home: "projekt-x", last_login: 0, pinned: true, follows }]} />)
    expect(row(false)).not.toContain("with passkey")
    expect(row(false)).not.toContain("signed, until")
    expect(row(true)).toContain('aria-label="Stop with passkey for projekt-x"')
    expect(row(true)).not.toContain("signed, until")
    vi.unstubAllGlobals()
  })
})
