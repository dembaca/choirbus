// RT-6.55 step 5: what ends with a passkey, and a setting whose passkey was removed (#1768). Signing with another one
// first and the removal: removalSign.test.tsx.
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
import type { HomesAnswer, KeysView, Operator, PersonKey } from "../api/types"
import { saveApprovals } from "../trust/approvalsStore"
import { followNumber, loadFollows, saveFollow } from "../trust/followStore"
import type { OwnPatterns } from "../trust/ownSettings"
import { loadPattern, savePattern } from "../trust/patternStore"
import { softPasskey } from "../trust/softPasskey"
import { forget, render } from "./hookTestHelper"
import { patternKept, PatternSwitch } from "./PatternSwitch"
import { NO_RIGHT_TIP } from "./useMyAgents"
import { otherKey, readRemoval } from "./removalSign"
import {
  all, approvals, came, click, DAY, everything, flat, follow, given, html, laptopFirst, newKey, NOW, ORIGIN, pattern,
  plan, read, removalPage, requests, type Row, SIGN, signedIn, table, words,
} from "./removalTestHelper"
import { followLook, OtherHomes, removedLook } from "./TrustFollow"

removalPage(softPasskey(ORIGIN))

/** A complete read of the own records in which none counts for the home. */
const NOTHING_COUNTS: OwnPatterns = { found: new Map([["garden", { state: "none" }]]), full: [] }
/** The switches of a home with neither record: Coordinator Yes, Reviewers No, both pressed. */
const PRESSED_FALLBACK = new RegExp('aria-label="Coordinator of garden"><button type="button" aria-pressed="true">Yes</button>'
  + '<button type="button" aria-pressed="false">No</button>.*aria-label="Reviewers of garden"><button type="button" aria-pressed="false">Yes</button>'
  + '<button type="button" aria-pressed="true">No</button>')

describe("RT-6.55 step 5 what ends with a passkey (#1768)", () => {
  it("lists each setting it signed, home by home, with what the hosts do without it", async () => {
    given.answer = came(...await everything())
    expect(await table()).toEqual([
      ["Require Signed Approvals", ["garden,meadow", "All but routine", "All"], ["shop", "Host only", "All"]],
      ["Accept foreign requests from", ["garden,meadow", "People I approve", "Anyone, without asking you"], ["shop", "Nobody", "Anyone, without asking you"]],
      ["Accept tasks from", ["shop", "Coordinator", "Off"]],
      ["Coordinator", ["garden", "No coordinator", "Coordinator"]],
    ])
    expect((await plan()).signs.map((s) => s.id)).toEqual(["chat-approvals", "foreign-requests", "follow shop", "pattern garden"])
  })

  it("signs a record with \"Designated Reviewers\" anew with them, also beside a coordinator (RT-6.70 step 8)", async () => {
    for (const [over, now, without] of [[{ pattern: "coordinator", reviewers: true }, "Designated Reviewers", "No designated reviewers"],
      [{ reviewers: true }, "No coordinator, Designated Reviewers", "Coordinator, No designated reviewers"]] as const) {
      given.answer = came(["garden", await pattern(NOW - 9, over)])
      expect(await table()).toEqual([["Coordinator", ["garden", now, without]]])
      const [again] = (await plan()).signs
      expect(again?.record).toMatchObject({ reviewers: "designated", pattern: over.pattern ?? "ad-hoc" })
    }
  })

  it("leaves out what another passkey signed, and what changes nothing", async () => {
    given.answer = came(...all(await approvals(NOW - 9, {}, given.laptop)), ["shop", await follow(NOW - 9, {}, given.laptop)], ["garden", await pattern(NOW - 9, { pattern: "coordinator" })],
      ["meadow", await requests(NOW - 50)], ["meadow", await requests(NOW - 9, {}, given.laptop)], ["shop", await approvals(NOW - 99, { default: "none" })])
    expect(await table()).toEqual([])
    await read()
    expect(html()).toContain("No setting ends with it.")
    expect(words()).toEqual(["Cancel", "Remove"])
  })

  it("names no stricter value than may hold without the passkey", async () => {
    await laptopFirst()
    const older = await requests(NOW - 200, { default: "nobody", homes: [{ home: "garden", level: "approved", people: [] }] }, given.laptop)
    given.answer = came(...all(await approvals(NOW - 200, { default: "none" }, given.laptop)), ["meadow", older], ["garden", older], ...await everything())
    const [first, second] = await table()
    expect(first).toEqual(["Require Signed Approvals", ["garden,meadow", "All but routine", "Off or All"], ["shop", "Host only", "Host only or All"]])
    expect(second).toEqual(["Accept foreign requests from", ["garden", "People I approve", "Anyone, without asking you"],
      ["meadow", "People I approve", "Nobody"], ["shop", "Nobody", "Anyone, without asking you"]])
  })

  it("names the least strict value that may hold, while it runs", async () => {
    const tablet = await newKey("Tablet", given.phone)
    given.keys = { ...given.keys, keys: [given.phone, given.laptop, tablet] }
    given.answer = came(...all(await approvals(NOW - 300, { default: "host" }, given.laptop)), ["meadow", await approvals(NOW - 200, { default: "all", homes: [] }, tablet)],
      ["garden", await approvals(NOW - 100 * DAY, { default: "none", until: NOW - 50 * DAY }, tablet)], ...await everything())
    expect((await table())[0]).toEqual(["Require Signed Approvals", ["garden,meadow", "All but routine", "Host only or All"], ["shop", "Host only", "Host only or All"]])
    expect((await plan()).signs[0].id).toBe("chat-approvals")
  })

  it("names only homes that hold the very record, and none that is retired, left or has another owner", async () => {
    given.answer = came(["old", await approvals(NOW - 9)], ["away", await approvals(NOW - 10)], ["shop", await follow(NOW - 9, { persons: ["carl"] })],
      ["shop", await pattern(NOW - 9, { home: "shop" })])
    expect(await table()).toEqual([])
    const one = await approvals(NOW - 9)
    given.answer = came(["garden", one], ["meadow", await approvals(NOW - 30)])
    expect(await table()).toEqual([["Require Signed Approvals", ["garden,meadow", "All but routine", "All"]]]) // each home reads its own
  })

  it("judges each home by the records of that home alone, and signs the newest of all again", async () => {
    given.answer = came(["garden", await approvals(NOW - 9, { default: "host" }, given.laptop)], ["meadow", await approvals(NOW - 30)],
      ["garden", await requests(NOW - 9, {}, given.laptop)], ["shop", await requests(NOW - 30)])
    expect(await table()).toEqual([["Require Signed Approvals", ["meadow", "All but routine", "All"]],
      ["Accept foreign requests from", ["shop", "Nobody", "Anyone, without asking you"]]])
    expect((await plan()).signs.map((a) => [a.id, a.record.iat])).toEqual([["chat-approvals", NOW - 9], ["foreign-requests", NOW - 9]])
  })

  it("a follow of a home whoever owns it ends too", async () => {
    given.answer = came(["shop", await follow(NOW - 9, { persons: [], anyOwner: true })])
    expect(await table()).toEqual([["Accept tasks from", ["shop", "Coordinator", "Off"]]])
  })

  it("only a key that counts for approvals signs an approvals setting; the others go on with any key", async () => {
    given.laptop = { ...given.laptop, key_added: undefined } as unknown as PersonKey
    given.keys = { ...given.keys, keys: [given.phone, given.laptop] }
    given.answer = came(...await everything())
    const got = await plan(), NONE = "No approvals, even with a new passkey"
    expect([got.last, got.lost, got.signs.map((a) => a.id)]).toEqual([false, true, ["follow shop", "pattern garden"]])
    expect((await table())[0]).toEqual(["Require Signed Approvals", ["garden,meadow", "All but routine", NONE], ["shop", "Host only", NONE]])
    await read()
    expect(html()).not.toContain("Last passkey")
    expect(html().split("No other passkey counts for approvals.")).toHaveLength(2) // once, for both settings
    expect(html().indexOf("No other passkey")).toBeGreaterThan(html().indexOf("</table>"))
    expect(words()).toEqual(["Cancel", "Remove anyway", SIGN, "Add a passkey first"])
  })

  it("a key that counts goes before this browser's own, where an approvals setting is to be signed", async () => {
    const own = await newKey("Own")
    given.keys = { ...given.keys, keys: [given.phone, own, given.laptop] }
    localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: own.credential_id, label: "Own", alg: "ES256", pub: own.public_key }))
    const signer = async (): Promise<string | undefined> => {
      const got = await plan()
      return otherKey(given.keys, "ann", given.phone, got.signs, "console.example")?.key.label
    }
    given.answer = came(...await everything())
    expect(await signer()).toBe("Laptop")
    given.answer = came(["shop", await follow(NOW - 9)])
    expect(await signer()).toBe("Own")
  })

  it.each([
    ["a follow only this browser knows", "Accept tasks from", async () => {
      saveFollow("ann", "shop", { on: true, whose: "owner", sandboxed: true, repo: "", hosts: "", owner: "erin", until: NOW + DAY, iat: NOW - 5 })
      return came()
    }],
    ["a pattern only this browser knows", "Coordinator", async () => {
      savePattern("ann", "garden", { pattern: "ad-hoc", iat: NOW - 5, until: NOW + DAY })
      return came()
    }],
    ["a follow that a full subject may have pushed out", "Accept tasks from", async () => {
      const raw = await approvals(NOW - 9, {}, given.laptop)
      return came(...Array.from({ length: 32 }, (): Row => ["shop", raw]))
    }],
    ["a pattern that a full subject may have pushed out", "Coordinator", async () => {
      const raw = await approvals(NOW - 9, {}, given.laptop)
      return came(...Array.from({ length: 32 }, (): Row => ["garden", raw]))
    }],
  ])("says that a setting of one home is unsure: %s", async (_why, label, records) => {
    given.answer = await records()
    const part = (await plan()).parts.find((p) => p.label === label), home = label === "Coordinator" ? "garden" : "shop"
    expect(part).toMatchObject({ unsure: true, unsureIn: [home], rows: [], signs: [] })
    await read()
    expect(html()).toContain(`Changed elsewhere in ${home}: not signed again.`)
  })

  it("the last passkey takes every approval with it, also where no home of the person's is active", async () => {
    given.keys = { ...given.keys, keys: [given.phone] }
    given.api.homes = async () => ({ owned: [{ name: "old", retired: { by: "s0", admin: false, at: 1 } }], member: [], offered: [], names: {} }) as unknown as HomesAnswer
    await read(true)
    expect(html(true)).toContain("No approvals, even with a new passkey.")
    given.api.homes = async () => ({ owned: [{ name: "garden" }], member: [], offered: [], names: {} }) as unknown as HomesAnswer
    forget()
    await read(true)
    expect(html(true).split("No approvals, even with a new passkey")).toHaveLength(2) // the table's own, once
  })

  const WEAK = "Some of your hosts may not count “Laptop” for approvals."

  it("says that some hosts may not count a key whose own signer goes, beside every way out", async () => {
    given.answer = came(...await everything())
    await read()
    expect(html()).toContain(WEAK)
    expect(words()).toEqual(["Cancel", "Remove only", SIGN])
    given.answer = came()
    forget()
    await read()
    expect(html()).toContain("No setting ends with it.")
    expect(html()).toContain(WEAK) // nothing is signed again: the removal alone does it
    await laptopFirst()
    forget()
    await read()
    expect(html()).not.toContain("may not count")
  })

  it("a key that counts for sure signs before one that may count, which is named all the same", async () => {
    const desk = await newKey("Desk")
    given.phone = await signedIn(given.phone, desk)
    given.laptop = await signedIn(given.laptop, given.phone)
    given.props.k = given.phone
    given.keys = { ...given.keys, keys: [desk, given.phone, given.laptop] }
    localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: given.laptop.credential_id, label: "Laptop", alg: "ES256", pub: given.laptop.public_key }))
    given.answer = came(...await everything())
    await read()
    expect(words()).toContain("Sign with “Desk” & remove")
    expect(html()).toContain(WEAK)
    given.keys = { ...given.keys, keys: [...given.keys.keys, await newKey("Tablet", given.laptop)] }
    forget()
    await read()
    expect(html()).toContain("Some of your hosts may not count “Laptop”, “Tablet” for approvals.")
  })

  it("that line stands also where every agent of the person's logged in after the key came", async () => {
    given.answer = came(...await everything())
    given.laptop = { ...given.laptop, added: 100 }
    given.keys = { ...given.keys, keys: [given.phone, given.laptop] }
    given.api.myAgents = async () => ({ agents: [{ name: "a", home: "garden", last_login: NOW }] })
    await read()
    expect(html()).toContain(WEAK)
  })

  it("a removal's time far in the future is a list that was not read, as on the page (RT-6.52 step 1f)", async () => {
    given.answer = came(...await everything())
    const at = (ahead: number) => { given.keys = { ...given.keys, removed: [{ credential_id: "b2xk", at: NOW + DAY + ahead }] } }
    at(-60)
    expect((await readRemoval(given.api, "ann", given.phone)).state).toBe("read")
    at(60)
    expect((await readRemoval(given.api, "ann", given.phone)).state).toBe("unread")
    await read()
    expect(html()).toContain("Your settings could not be read")
  })

  it("leaves out a home where nothing changes, but not one whose value signing changes", async () => {
    const lv = (home: string, level: string) => ({ home, level })
    given.answer = came(...all(await approvals(NOW - 90, { homes: [lv("meadow", "all")] })))
    await read()
    const homes = () => [...html().matchAll(/removal__homes">([^<]*)<\/td><td>([^<]*)<\/td><td[^>]*>([^<]*)</g)].map((m) => m.slice(1))
    expect(homes()).toEqual([["garden, shop", "All but routine", "All"]])
    given.answer = came(...all(await approvals(NOW - 90, { homes: [lv("meadow", "all")] })), ["garden", await approvals(NOW - 50, { default: "none", homes: [] }, given.laptop)])
    forget()
    await read()
    expect(homes()).toEqual([["meadow", "All", "All"], ["shop", "All but routine", "All"]])
    expect(html()).toContain("Signing sets meadow, shop to “Off”.") // the old values stand in the table
    // also where the key that goes signed nothing in the home
    given.answer = came(["shop", await approvals(NOW - 90)], ["garden", await approvals(NOW - 95, { default: "host" }, given.laptop)])
    forget()
    await read()
    expect(homes()).toEqual([["garden", "Host only", "Host only"], ["meadow", "All", "All"], ["shop", "Host only", "All"]])
    expect(html()).toContain("Signing sets garden, meadow to “All but routine”.")
  })

  it("keeps the row of a setting that is signed though no home's value changes", async () => {
    given.answer = came(...all(await approvals(NOW - 90, { homes: ["garden", "meadow", "shop"].map((home) => ({ home, level: "all" })) })))
    await read()
    expect(html()).toContain("garden, meadow, shop")
    expect(html()).toContain("1 signature")
  })

  it("says \"Nobody\" for sure only where every remaining key says it and one counts for sure", async () => {
    const nobody = { default: "nobody", homes: [] }, WAY = "Anyone, without asking you"
    const without = async () => (await table()).find(([label]) => label === "Accept foreign requests from")?.[1]?.[2]
    given.answer = came(["garden", await requests(NOW - 200, nobody, given.laptop)], ["garden", await requests(NOW - 100)])
    expect(await without()).toBe(`Nobody or ${WAY}`) // the laptop may not count
    await laptopFirst()
    given.answer = came(["garden", await requests(NOW - 200, nobody, given.laptop)], ["garden", await requests(NOW - 100)])
    expect(await without()).toBe("Nobody")
    await laptopFirst(await newKey("Tablet", given.laptop)) // it never said so
    given.answer = came(["garden", await requests(NOW - 200, nobody, given.laptop)], ["garden", await requests(NOW - 100)])
    expect(await without()).toBe(`Nobody or ${WAY}`)
  })

  it("says each home where signing the newest setting again brings another value", async () => {
    given.answer = came(["shop", await approvals(NOW - 90, { default: "host", homes: [] })], ["garden", await approvals(NOW - 9, { default: "none", homes: [] })],
      ["shop", await requests(NOW - 90, { default: "approved", homes: [] })],
      ["garden", await requests(NOW - 9, { default: "approved", homes: [{ home: "shop", level: "approved", people: ["carl"] }] })])
    const agents = ["garden", "shop"].map((home) => ({ name: `a-${home}`, home, last_login: 0 }))
    given.api.myAgents = async () => ({ agents, trust: { left: 3600, covered: ["garden", "shop"] } })
    await read()
    expect(html()).toContain("Signing sets shop to “Off”.")
    expect(html()).toContain("Signing sets shop to “People I approve” (other people).")
    expect(html()).not.toContain("Signing sets meadow") // no agent of the person's, no right without one and no record there
    expect(html()).not.toContain("Signing sets garden")
    // the agents are read, the login's right is not: nothing says meadow refuses it, so it is sent there too
    given.api.myAgents = async () => ({ agents })
    const [part] = (await plan()).parts
    expect([part?.sets?.map((s) => s.home), part?.held, part?.nowhere, part?.signs.length]).toEqual([["meadow", "shop"], undefined, undefined, 1])
    forget()
    await read()
    expect(html()).toContain("Signing sets meadow, shop to “Off”.")
    given.api.myAgents = async () => null
    forget()
    await read()
    expect(html()).toContain("Signing sets meadow, shop to “Off”.")
  })

  it("the key list alone says what the unread settings cannot: no approvals any more, or maybe not everywhere", async () => {
    given.answer = null
    await read()
    expect(html()).toContain("Your settings could not be read")
    expect(html()).toContain(WEAK)
    given.keys = { ...given.keys, keys: [given.phone, { ...given.laptop, key_added: "" }] }
    forget()
    await read()
    expect(html()).toContain("No approvals, even with a new passkey.")
    expect(words()).toEqual(["Cancel", "Remove anyway", "Add a passkey first"])
    click("Remove anyway") // said, so it goes
    await vi.waitFor(() => { expect(given.order).toEqual(["remove"]) })
  })

  it("the number of a passkey removed before counts: what is older is in doubt", async () => {
    const tablet = await newKey("Tablet", given.phone)
    given.answer = came(...all(await approvals(NOW - 90)), ["garden", await approvals(NOW - 50, {}, tablet)])
    given.keys = { ...given.keys, removed: [{ credential_id: tablet.credential_id, at: NOW - 20 }] }
    expect((await plan()).parts[0]).toMatchObject({ unsure: true, signs: [] })
  })

  it("the last passkey takes every approval with it, also where nothing was ever signed, and offers no signature", async () => {
    given.keys = { ...given.keys, keys: [given.phone] }
    const NONE = "No approvals, even with a new passkey"
    expect(await table()).toEqual([["Require Signed Approvals", ["garden,meadow,shop", "All", NONE]]])
    given.answer = came(...await everything())
    expect((await table()).slice(0, 2)).toEqual([
      ["Require Signed Approvals", ["garden,meadow", "All but routine", NONE], ["shop", "Host only", NONE]],
      ["Accept foreign requests from", ["garden,meadow", "People I approve", "Anyone, without asking you"], ["shop", "Nobody", "Anyone, without asking you"]]])
    await read(true)
    expect(html(true)).toContain("Last passkey")
    expect(html(true)).not.toContain("signature")
    expect(words(true)).toEqual(["Cancel", "Remove anyway", "Add a passkey first"])
    click("Add a passkey first", true)
    expect([vi.mocked(given.props.onAdd).mock.calls.length, given.order]).toEqual([1, []])
    click("Remove anyway", true)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() })
    expect(given.order).toEqual(["remove"])
  })

  it("signs no record again that has ended, and says what its \"Nobody\" still held", async () => {
    const at = NOW - 40 * DAY
    given.answer = came(...all(await approvals(at)), ...all(await requests(at)), ["shop", await follow(at)], ["garden", await pattern(at, { until: at + DAY })])
    expect(await table()).toEqual([["Accept foreign requests from", ["shop", "Nobody", "Anyone, without asking you"]]])
    expect((await plan()).signs).toEqual([])
    await read()
    expect(html()).toContain("Ended: not signed again.")
  })

  it.each([
    ["two of one second", async () => came(["garden", await approvals(NOW - 9)], ["garden", await approvals(NOW - 9, { default: "none" })])],
    ["one of the future", async () => came(["garden", await approvals(NOW + 200)])],
    ["a newer one kept here that did not come back yet", async () => {
      const raw = await approvals(NOW - 5, {}, given.laptop)
      saveApprovals("ann", { default: "most", homes: [], until: NOW + DAY, iat: NOW - 5, envelope: new TextDecoder().decode(raw), exp: NOW + DAY, took: ["garden"], old: {}, failed: [] })
      return came(["garden", await approvals(NOW - 9)])
    }],
    ["a subject that holds as many records as the stream keeps", async () => {
      const raw = await follow(NOW - 9, {}, given.laptop)
      return came(...Array.from({ length: 32 }, (): Row => ["shop", raw]))
    }],
    ["a newer one an agent states", async () => {
      given.api.myAgents = async () => ({ agents: [{ name: "a", home: "garden", last_login: 0, approvals: { level: "host", iat: NOW - 5 } }] })
      return came(["garden", await approvals(NOW - 9)])
    }],
  ])("signs no setting again that is in doubt, and says so: %s", async (_why, records) => {
    given.answer = await records()
    const got = await plan()
    expect(got.parts.find((p) => p.label === "Require Signed Approvals")).toMatchObject({ unsure: true, rows: [], signs: [] })
    await read()
    expect(html()).toContain("Changed elsewhere: not signed again.")
  })

  it.each([
    ["the server could not read them", () => { given.answer = { state: "unreadable", records: [] } }],
    ["the console has no such route", () => { given.answer = null }],
    ["the call was refused", () => { given.answer = new Error("403") }],
    ["the key list was not read", () => { given.api.keysList = async () => { throw new Error("down") } }],
    ["the homes were not read", () => { given.api.homes = async () => { throw new Error("down") } }],
    ["a record cannot be judged", () => { given.answer = { state: "complete", records: [{ home: "garden", envelope: "%" }] } }],
  ])("says that the settings could not be read, never that nothing ends, and still removes: %s", async (_why, fails) => {
    fails()
    await read()
    expect(html()).toContain("Your settings could not be read")
    expect(html()).not.toContain("No setting ends")
    expect(words()).toEqual(["Cancel", "Remove"])
    click("Remove")
    await vi.waitFor(() => { expect(given.order).toEqual(["remove"]) })
  })

  it("says while the server still reads, and reads again", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      given.answer = { state: "reading", records: [] }
      expect(html()).toContain("Reading your settings")
      expect(words()).toEqual(["Cancel", "Remove"])
      given.answer = came(...await everything())
      await vi.waitFor(async () => { await vi.advanceTimersByTimeAsync(500); expect(html()).toContain("Without “Phone”") }, { interval: 5 })
    } finally { vi.useRealTimers() }
  })
})

describe("RT-6.55 step 5 a setting whose passkey was removed (#1768)", () => {
  it("a follow says Off, with the way to sign it, until one signed since", () => {
    const s = { on: true, whose: "owner", sandboxed: true, repo: "", hosts: "", owner: "erin", until: NOW + 80 * DAY } as const
    const look = followLook(s, "erin", NOW), at = followNumber(s)
    expect(removedLook(look, s, at)).toEqual({ value: "Off", to: "Coordinator", why: "passkey removed", removed: true })
    expect(removedLook(look, s, at + 1)).toEqual({ value: "Off", why: "passkey removed" }) // another record than this copy
    expect(removedLook(look, s, at - 1)).toBe(look)
    expect(removedLook(look, s, undefined)).toBe(look)
    expect(removedLook({ value: "Off" }, undefined, at)).toEqual({ value: "Off" })
  })

  it.each([["the ended record itself", 0, true], ["an older one", 1, false]])("the form starts from this browser's copy only where that is %s", (_what, above, own) => {
    saveFollow("ann", "shop", { on: true, whose: "any", sandboxed: true, repo: "github.com/acme/*", hosts: "", owner: "erin", until: NOW + 80 * DAY })
    const lost = new Map([["shop", followNumber(loadFollows("ann").shop) + above]])
    const shop = { name: "shop", owner: "s-erin", owner_anchor: "erin", state: "active" } as const
    const drawn = renderToStaticMarkup(<OtherHomes api={given.api} me={{ anchor: "ann" } as Operator} names={{}} member={[shop]} open="shop" lost={lost} keys="key" />)
    expect(drawn).toContain("passkey removed")
    expect(drawn.includes("github.com/acme/*\"")).toBe(own)
    expect(drawn.includes("Sign: Accept tasks from in shop")).toBe(own)
    expect(/(Save|Stop) with passkey/.test(drawn)).toBe(own)
  })

  it("a form that stands open lets go of an older copy's values once the ended record is known", () => {
    saveFollow("ann", "shop", { on: true, whose: "any", sandboxed: true, repo: "github.com/acme/*", hosts: "", owner: "erin", until: NOW + 80 * DAY })
    const shop = { name: "shop", owner: "s-erin", owner_anchor: "erin", state: "active" } as const
    const at = followNumber(loadFollows("ann").shop)
    const picked = (lost?: number) => render(() => flat(OtherHomes({
      api: given.api, me: { anchor: "ann" } as Operator, names: {}, member: [shop], open: "shop", keys: "key", ...(lost ? { lost: new Map([["shop", lost]]) } : {}) })))
      .find((e) => e.props["aria-label"] === "Accept tasks from in shop")?.props.value
    expect(picked()).toBe("on")
    picked(at)
    expect(picked(at)).toBe("on") // the ended record itself
    picked(at + 1)
    expect(picked(at + 1)).toBe("off")
  })

  it("a home without a coordinator says Coordinator, and \"Sign\" beside it signs \"No coordinator\" anew", async () => {
    const at = NOW + 40 // above this browser's clock
    savePattern("ann", "garden", { pattern: "ad-hoc", iat: at, until: NOW + DAY })
    const lost = new Map([["garden", at]])
    expect(patternKept("ann", "garden", lost)).toBeNull()
    expect(patternKept("ann", "garden", undefined)?.pattern).toBe("ad-hoc")
    const draw = (view: KeysView, own?: OwnPatterns) => render(() => PatternSwitch({ home: "garden", by: { api: given.api, anchor: "ann", view, lost, own }, tasks: null }))
    const left = { ...given.keys, keys: [given.laptop] }
    // read back, the removed key's record counts for nothing: Coordinator Yes, Reviewers No
    expect(renderToStaticMarkup(draw(left, NOTHING_COUNTS))).toMatch(PRESSED_FALLBACK)
    expect(renderToStaticMarkup(draw(left, NOTHING_COUNTS))).toMatch(/Coordinator of garden.*No coordinator: passkey removed/)
    // not read back yet, and no host says: neither pressed (RT-6.70 step 8)
    expect(renderToStaticMarkup(draw(left))).not.toContain('aria-pressed="true"')
    const off = flat(render(() => PatternSwitch({ home: "garden", by: { api: given.api, anchor: "ann", view: left, lost }, tasks: null, noRight: true })))
      .find((e) => e.props["aria-label"] === "Sign: No coordinator in garden")
    expect(off?.props).toMatchObject({ disabled: true, title: NO_RIGHT_TIP })
    const sign = flat(draw(left)).find((e) => e.props["aria-label"] === "Sign: No coordinator in garden")
    ;(sign?.props.onClick as () => void)()
    await vi.waitFor(() => { expect(loadPattern("ann", "garden")).toMatchObject({ pattern: "ad-hoc", iat: at + 1 }) })
    expect(renderToStaticMarkup(draw(left))).not.toContain("passkey removed")
  })

  it("\"Sign\" beside the switch signs the record that ended anew with its \"Designated Reviewers\" (RT-6.70 step 8)", async () => {
    const at = NOW + 40
    savePattern("ann", "garden", { pattern: "coordinator", iat: at, until: NOW + DAY, reviewers: true })
    const lost = new Map([["garden", at]])
    const draw = () => render(() => PatternSwitch({ home: "garden", by: { api: given.api, anchor: "ann", view: { ...given.keys, keys: [given.laptop] }, lost }, tasks: null }))
    expect(renderToStaticMarkup(draw())).toContain("Designated Reviewers: passkey removed")
    const sign = flat(draw()).find((e) => e.props["aria-label"] === "Sign: Designated Reviewers in garden")
    ;(sign?.props.onClick as () => void)()
    await vi.waitFor(() => { expect(loadPattern("ann", "garden")).toEqual({ pattern: "coordinator", iat: at + 1, until: expect.any(Number) as number, reviewers: true }) })
  })

  it.each([["the copy is of an older record", NOW - 9, NOW + DAY], ["its end is over", NOW, NOW - 1], ["it said Coordinator", NOW, NOW + DAY, "coordinator"]] as [string, number, number, ("ad-hoc" | "coordinator")?][])(
    "a home whose own record ended says Coordinator alone where %s", (_why, iat, until, pattern = "ad-hoc") => {
      savePattern("ann", "garden", { pattern, iat, until })
      const drawn = renderToStaticMarkup(render(() => PatternSwitch({
        home: "garden", by: { api: given.api, anchor: "ann", view: given.keys, lost: new Map([["garden", NOW]]), own: NOTHING_COUNTS }, tasks: null })))
      expect(drawn).toMatch(PRESSED_FALLBACK)
      expect(drawn).not.toContain("passkey removed")
      expect(drawn).not.toContain("Sign: No coordinator")
    })
})
