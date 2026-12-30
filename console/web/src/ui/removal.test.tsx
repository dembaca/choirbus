// RT-6.55 step 5: what ends with a passkey, and signing it with another one first (#1768). The records are really
// signed (softPasskey) and judged by the hosts' rules (trust/ownSettings.ts, held to the hosts by the shared vectors).
import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
import { mockApi } from "../api/mock"
import { TrustRefused, type ConsoleApi, type HomesAnswer, type KeysView, type MyAgent, type PersonKey, type TrustOwn } from "../api/types"
import { BUSY_TEXT, LOCK_MS } from "../trust/alone"
import { loadApprovals, saveApprovals } from "../trust/approvalsStore"
import { chatApprovalsEnvelope, followEnvelope, foreignRequestsEnvelope, keyAddedEnvelope, patternEnvelope } from "../trust/build"
import { followNumber, loadFollows, nextFollowIat, saveFollow } from "../trust/followStore"
import { loadForeign } from "../trust/foreignStore"
import { NO_ANSWER_TEXT, SEND_MS } from "../trust/limit"
import { ownSettings } from "../trust/ownSettings"
import { loadPattern, savePattern } from "../trust/patternStore"
import { b64u, loads, TERM_MAX, unb64u, type Bytes, type Json } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { forget, leave, pageGlobals, render } from "./hookTestHelper"
import { patternKept, PatternSwitch } from "./PatternSwitch"
import { grouped } from "./removal"
import { otherKey, READ_MS, readRemoval } from "./removalSign"
import { RemoveKeyDialog, type RemoveKeyProps } from "./RemoveKeyDialog"
import { followLook, removedLook } from "./TrustFollow"

const NOW = Math.floor(Date.now() / 1000), DAY = 86400, ORIGIN = "https://console.example"
const soft = softPasskey(ORIGIN)
const data = {
  owned: [{ name: "meadow" }, { name: "garden" }, { name: "old", retired: { by: "s0", admin: false, at: 1 } }],
  member: [{ name: "shop", owner: "s-erin", owner_anchor: "erin", state: "active" }], offered: [], names: {},
} as unknown as HomesAnswer

let phone: PersonKey, laptop: PersonKey, keys: KeysView, answer: TrustOwn | null | Error, api: ConsoleApi
let order: string[], refuse: (home: string) => Error | null, prompts: number, dismiss: (n: number) => boolean
let props: RemoveKeyProps
const gate = vi.fn((then: () => void, _force?: boolean, _not?: () => void) => { then() })

/** `by`: the key that signed it in. */
async function newKey(label: string, by?: PersonKey): Promise<PersonKey> {
  const made = await soft.credentials.create({}) as { rawId: ArrayBuffer; response: { getPublicKey(): ArrayBuffer } }
  const k: PersonKey = { credential_id: b64u(new Uint8Array(made.rawId)), alg: "ES256", public_key: b64u(new Uint8Array(made.response.getPublicKey())), label, added: 1 }
  return by ? signedIn(k, by) : k
}
const signedIn = async (k: PersonKey, by: PersonKey): Promise<PersonKey> => ({ ...k, key_added: b64u(await keyAddedEnvelope({
  signer: "ann", signerKey: by.credential_id, key: { cred: k.credential_id, pub: k.public_key, alg: k.alg, label: k.label }, now: NOW, rp: "console.example" })) })
/** The laptop came first and signed the phone in: it counts for sure once the phone is gone. */
const laptopFirst = async (...more: PersonKey[]): Promise<void> => {
  laptop = { ...laptop }
  delete laptop.key_added
  phone = await signedIn(phone, laptop)
  props.k = phone
  keys = { ...keys, keys: [laptop, phone, ...more] }
}

beforeEach(async () => {
  forget()
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
  order = []; prompts = 0; refuse = () => null; dismiss = () => false
  vi.stubGlobal("PublicKeyCredential", class {})
  vi.stubGlobal("navigator", { credentials: soft.credentials })
  phone = await newKey("Phone"); laptop = await newKey("Laptop", phone)
  keys = { rp_id: "console.example", origin: ORIGIN, removed: [], keys: [phone, laptop] }
  answer = { state: "complete", records: [] }
  const mine = ["meadow", "garden", "shop"].map((home) => ({ name: `a-${home}`, home, last_login: 0 }) as MyAgent)
  api = {
    ...mockApi(), keysList: async () => keys, homes: async () => data, myAgents: async () => mine,
    trustOwn: async () => { if (answer instanceof Error) throw answer; return answer },
    trustSend: async ({ home }) => { const no = refuse(home); if (no) throw no; order.push(`send ${home}`) },
  }
  props = {
    api, anchor: "ann", k: phone, gate, note: null, onClose: vi.fn(), onAdd: vi.fn(), reload: vi.fn(async () => {}),
    remove: vi.fn(async () => { order.push("remove"); return true }),
  }
  gate.mockReset().mockImplementation((then) => { then() })
})
afterEach(() => { leave(); forget(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

const by = (iat: number, k = phone) => ({ signer: "ann", signerKey: k.credential_id, rp: "console.example", now: iat })
const approvals = (iat: number, over: object = {}, k = phone) => chatApprovalsEnvelope({
  ...by(iat, k), default: "most", homes: [{ home: "shop", level: "host" }], until: iat + 30 * DAY, ...over })
const requests = (iat: number, over: object = {}, k = phone) => foreignRequestsEnvelope({
  ...by(iat, k), default: "approved", homes: [{ home: "garden", level: "approved", people: ["erin"] }, { home: "shop", level: "nobody", people: [] }], until: iat + 30 * DAY, ...over })
const follow = (iat: number, over: object = {}, k = phone) => followEnvelope({
  ...by(iat, k), home: "shop", persons: ["erin"], anyOwner: false, sandboxed: true, repo: "github.com/acme/*", hosts: ["one"], until: iat + 20 * DAY, ...over })
const pattern = (iat: number, over: object = {}, k = phone) => patternEnvelope({ ...by(iat, k), home: "garden", pattern: "ad-hoc", until: iat + 50 * DAY, ...over })
type Row = [string, Bytes]
const came = (...rows: Row[]): TrustOwn => ({ state: "complete", records: rows.map(([home, raw]) => ({ home, envelope: b64u(raw) })) })
const all = (raw: Bytes, homes = ["meadow", "garden", "shop"]): Row[] => homes.map((h) => [h, raw])
const everything = async (iat = NOW - 100): Promise<Row[]> =>
  [...all(await approvals(iat)), ...all(await requests(iat)), ["shop", await follow(iat)], ["garden", await pattern(iat)]]

const plan = async () => {
  const got = await readRemoval(api, "ann", phone)
  if (got.state !== "read") throw new Error(got.state)
  return got.plan
}
const table = async () => (await plan()).parts.map((p) => [p.label, ...grouped(p.rows).map((r) => [r.homes.join(), r.now, r.without])])

type El = ReactElement<Record<string, unknown> & { children?: ReactNode }>
function flat(node: ReactNode): El[] {
  if (Array.isArray(node)) return node.flatMap(flat)
  if (!isValidElement(node)) return []
  const el = node as El
  return typeof el.type === "function" ? flat((el.type as (p: unknown) => ReactNode)(el.props)) : [el, ...flat(el.props.children)]
}
const tree = (last = false): ReactNode => render(() => RemoveKeyDialog({ ...props, last }))
const html = (last = false): string => renderToStaticMarkup(tree(last)).replaceAll("&amp;", "&")
const buttons = (last = false) => flat(tree(last)).filter((e) => e.type === "button")
const words = (last = false): string[] => buttons(last).map((e) => String(e.props.children))
const click = (label: string, last = false): void => {
  const b = buttons(last).find((e) => String(e.props.children) === label)
  if (b === undefined || b.props.disabled === true) throw new Error(`no button ${label}: ${words(last).join(", ")}`)
  ;(b.props.onClick as () => void)()
}
const read = async (last = false): Promise<void> => { await vi.waitFor(() => { expect(html(last)).not.toContain("Reading your settings") }) }
const NOT_AS_SHOWN = "Not removed: your settings or passkeys changed meanwhile."
const SIGN = "Sign with “Laptop” & remove"

/** Counts the prompts, and lets some of them be dismissed after the person saw them. */
function person(): void {
  const real = soft.credentials.get
  vi.stubGlobal("navigator", { credentials: { ...soft.credentials, get: async (o: CredentialRequestOptions) => {
    const n = ++prompts
    order.push(`gesture ${n}`)
    expect(o.publicKey?.allowCredentials?.map((c) => b64u(new Uint8Array(c.id as ArrayBuffer)))).toEqual([laptop.credential_id]) // never the one that goes
    if (dismiss(n)) throw new DOMException("dismissed", "AbortError")
    return real(o)
  } } })
  let at = NOW * 1000
  vi.spyOn(Date, "now").mockImplementation(() => at += 1100) // each prompt stands for over a second: it was seen
}

describe("RT-6.55 step 5 what ends with a passkey (#1768)", () => {
  it("lists each setting it signed, home by home, with what the hosts do without it", async () => {
    answer = came(...await everything())
    expect(await table()).toEqual([
      ["Require Signed Approvals", ["garden,meadow", "All but routine", "All"], ["shop", "Host only", "All"]],
      ["Accept foreign requests from", ["garden,meadow", "People I approve", "Anyone, without asking you"], ["shop", "Nobody", "Anyone, without asking you"]],
      ["Accept tasks from", ["shop", "Coordinator", "Off"]],
      ["Coordinator", ["garden", "No coordinator", "Coordinator"]],
    ])
    expect((await plan()).signs.map((s) => s.id)).toEqual(["chat-approvals", "foreign-requests", "follow shop", "pattern garden"])
  })

  it("leaves out what another passkey signed, and what changes nothing", async () => {
    answer = came(...all(await approvals(NOW - 9, {}, laptop)), ["shop", await follow(NOW - 9, {}, laptop)], ["garden", await pattern(NOW - 9, { pattern: "coordinator" })],
      ["meadow", await requests(NOW - 50)], ["meadow", await requests(NOW - 9, {}, laptop)], ["shop", await approvals(NOW - 99, { default: "none" })])
    expect(await table()).toEqual([])
    await read()
    expect(html()).toContain("No setting ends with it.")
    expect(words()).toEqual(["Cancel", "Remove"])
  })

  it("names no stricter value than may hold without the passkey", async () => {
    await laptopFirst()
    const older = await requests(NOW - 200, { default: "nobody", homes: [{ home: "garden", level: "approved", people: [] }] }, laptop)
    answer = came(...all(await approvals(NOW - 200, { default: "none" }, laptop)), ["meadow", older], ["garden", older], ...await everything())
    const [first, second] = await table()
    expect(first).toEqual(["Require Signed Approvals", ["garden,meadow", "All but routine", "Off or All"], ["shop", "Host only", "Host only or All"]])
    expect(second).toEqual(["Accept foreign requests from", ["garden", "People I approve", "Anyone, without asking you"],
      ["meadow", "People I approve", "Nobody"], ["shop", "Nobody", "Anyone, without asking you"]])
  })

  it("names the least strict value that may hold, while it runs", async () => {
    const tablet = await newKey("Tablet", phone)
    keys = { ...keys, keys: [phone, laptop, tablet] }
    answer = came(...all(await approvals(NOW - 300, { default: "host" }, laptop)), ["meadow", await approvals(NOW - 200, { default: "all", homes: [] }, tablet)],
      ["garden", await approvals(NOW - 100 * DAY, { default: "none", until: NOW - 50 * DAY }, tablet)], ...await everything())
    expect((await table())[0]).toEqual(["Require Signed Approvals", ["garden,meadow", "All but routine", "Host only or All"], ["shop", "Host only", "Host only or All"]])
    expect((await plan()).signs[0].id).toBe("chat-approvals")
  })

  it("names only homes that hold the very record, and none that is retired, left or has another owner", async () => {
    answer = came(["old", await approvals(NOW - 9)], ["away", await approvals(NOW - 10)], ["shop", await follow(NOW - 9, { persons: ["carl"] })],
      ["shop", await pattern(NOW - 9, { home: "shop" })])
    expect(await table()).toEqual([])
    const one = await approvals(NOW - 9)
    answer = came(["garden", one], ["meadow", await approvals(NOW - 30)])
    expect(await table()).toEqual([["Require Signed Approvals", ["garden,meadow", "All but routine", "All"]]]) // each home reads its own
  })

  it("judges each home by the records of that home alone, and signs the newest of all again", async () => {
    answer = came(["garden", await approvals(NOW - 9, { default: "host" }, laptop)], ["meadow", await approvals(NOW - 30)],
      ["garden", await requests(NOW - 9, {}, laptop)], ["shop", await requests(NOW - 30)])
    expect(await table()).toEqual([["Require Signed Approvals", ["meadow", "All but routine", "All"]],
      ["Accept foreign requests from", ["shop", "Nobody", "Anyone, without asking you"]]])
    expect((await plan()).signs.map((a) => [a.id, a.record.iat])).toEqual([["chat-approvals", NOW - 9], ["foreign-requests", NOW - 9]])
  })

  it("a follow of a home whoever owns it ends too", async () => {
    answer = came(["shop", await follow(NOW - 9, { persons: [], anyOwner: true })])
    expect(await table()).toEqual([["Accept tasks from", ["shop", "Coordinator", "Off"]]])
  })

  it("only a key that counts for approvals signs an approvals setting; the others go on with any key", async () => {
    laptop = { ...laptop, key_added: undefined } as unknown as PersonKey
    keys = { ...keys, keys: [phone, laptop] }
    answer = came(...await everything())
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
    keys = { ...keys, keys: [phone, own, laptop] }
    localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: own.credential_id, label: "Own", alg: "ES256", pub: own.public_key }))
    const signer = async (): Promise<string | undefined> => {
      const got = await plan()
      return otherKey(keys, "ann", phone, got.signs, "console.example")?.key.label
    }
    answer = came(...await everything())
    expect(await signer()).toBe("Laptop")
    answer = came(["shop", await follow(NOW - 9)])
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
      const raw = await approvals(NOW - 9, {}, laptop)
      return came(...Array.from({ length: 32 }, (): Row => ["shop", raw]))
    }],
    ["a pattern that a full subject may have pushed out", "Coordinator", async () => {
      const raw = await approvals(NOW - 9, {}, laptop)
      return came(...Array.from({ length: 32 }, (): Row => ["garden", raw]))
    }],
  ])("says that a setting of one home is unsure: %s", async (_why, label, records) => {
    answer = await records()
    expect((await plan()).parts.find((p) => p.label === label)).toMatchObject({ unsure: true, rows: [], signs: [] })
  })

  const WEAK = "Some of your hosts may not count “Laptop” for approvals."

  it("says that some hosts may not count a key whose own signer goes, beside every way out", async () => {
    answer = came(...await everything())
    await read()
    expect(html()).toContain(WEAK)
    expect(words()).toEqual(["Cancel", "Remove only", SIGN])
    answer = came()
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
    phone = await signedIn(phone, desk)
    laptop = await signedIn(laptop, phone)
    props.k = phone
    keys = { ...keys, keys: [desk, phone, laptop] }
    localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: laptop.credential_id, label: "Laptop", alg: "ES256", pub: laptop.public_key }))
    answer = came(...await everything())
    await read()
    expect(words()).toContain("Sign with “Desk” & remove")
    expect(html()).toContain(WEAK)
    keys = { ...keys, keys: [...keys.keys, await newKey("Tablet", laptop)] }
    forget()
    await read()
    expect(html()).toContain("Some of your hosts may not count “Laptop”, “Tablet” for approvals.")
  })

  it("leaves that line out where every agent of the person's logged in after the key came", async () => {
    answer = came(...await everything())
    const agents = (...at: number[]) => at.map((last_login, i) => ({ name: `a${i}`, home: "garden", last_login }))
    laptop = { ...laptop, added: 100 }
    keys = { ...keys, keys: [phone, laptop] }
    const shown = async (mine: MyAgent[] | null): Promise<boolean> => {
      api.myAgents = async () => mine
      forget()
      await read()
      expect(words()).toContain(SIGN)
      return html().includes("may not count")
    }
    expect(await shown(agents(101, 200))).toBe(false)
    for (const mine of [agents(101, 100), agents(101, 0), [], null]) expect(await shown(mine)).toBe(true)
    // an agent whose login time is not known came while the dialog stood
    expect(await shown(agents(101))).toBe(false)
    api.myAgents = async () => agents(101, 0)
    click("Remove only")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    expect(order).toEqual([])
  })

  it("a removal's time far in the future is a list that was not read, as on the page (RT-6.52 step 1f)", async () => {
    answer = came(...await everything())
    const at = (ahead: number) => { keys = { ...keys, removed: [{ credential_id: "b2xk", at: NOW + DAY + ahead }] } }
    at(-60)
    expect((await readRemoval(api, "ann", phone)).state).toBe("read")
    at(60)
    expect((await readRemoval(api, "ann", phone)).state).toBe("unread")
    await read()
    expect(html()).toContain("Your settings could not be read")
  })

  it("leaves out a home where nothing changes, but not one whose value signing changes", async () => {
    const lv = (home: string, level: string) => ({ home, level })
    answer = came(...all(await approvals(NOW - 90, { homes: [lv("meadow", "all")] })))
    await read()
    const homes = () => [...html().matchAll(/removal__homes">([^<]*)<\/td><td>([^<]*)<\/td><td[^>]*>([^<]*)</g)].map((m) => m.slice(1))
    expect(homes()).toEqual([["garden, shop", "All but routine", "All"]])
    answer = came(...all(await approvals(NOW - 90, { homes: [lv("meadow", "all")] })), ["garden", await approvals(NOW - 50, { default: "none", homes: [] }, laptop)])
    forget()
    await read()
    expect(homes()).toEqual([["meadow", "All", "All"], ["shop", "All but routine", "All"]])
    expect(html()).toContain("Signing sets meadow, shop to “Off”.") // the old values stand in the table
    // also where the key that goes signed nothing in the home
    answer = came(["shop", await approvals(NOW - 90)], ["garden", await approvals(NOW - 95, { default: "host" }, laptop)])
    forget()
    await read()
    expect(homes()).toEqual([["garden", "Host only", "Host only"], ["meadow", "All", "All"], ["shop", "Host only", "All"]])
    expect(html()).toContain("Signing sets garden, meadow to “All but routine”.")
  })

  it("keeps the row of a setting that is signed though no home's value changes", async () => {
    answer = came(...all(await approvals(NOW - 90, { homes: ["garden", "meadow", "shop"].map((home) => ({ home, level: "all" })) })))
    await read()
    expect(html()).toContain("garden, meadow, shop")
    expect(html()).toContain("1 signature")
  })

  it("says \"Nobody\" for sure only where every remaining key says it and one counts for sure", async () => {
    const nobody = { default: "nobody", homes: [] }, WAY = "Anyone, without asking you"
    const without = async () => (await table()).find(([label]) => label === "Accept foreign requests from")?.[1]?.[2]
    answer = came(["garden", await requests(NOW - 200, nobody, laptop)], ["garden", await requests(NOW - 100)])
    expect(await without()).toBe(`Nobody or ${WAY}`) // the laptop may not count
    await laptopFirst()
    answer = came(["garden", await requests(NOW - 200, nobody, laptop)], ["garden", await requests(NOW - 100)])
    expect(await without()).toBe("Nobody")
    await laptopFirst(await newKey("Tablet", laptop)) // it never said so
    answer = came(["garden", await requests(NOW - 200, nobody, laptop)], ["garden", await requests(NOW - 100)])
    expect(await without()).toBe(`Nobody or ${WAY}`)
  })

  it("says each home where signing the newest setting again brings another value", async () => {
    answer = came(["shop", await approvals(NOW - 90, { default: "host", homes: [] })], ["garden", await approvals(NOW - 9, { default: "none", homes: [] })],
      ["shop", await requests(NOW - 90, { default: "approved", homes: [] })],
      ["garden", await requests(NOW - 9, { default: "approved", homes: [{ home: "shop", level: "approved", people: ["carl"] }] })])
    api.myAgents = async () => ["garden", "shop"].map((home) => ({ name: `a-${home}`, home, last_login: 0 }))
    await read()
    expect(html()).toContain("Signing sets shop to “Off”.")
    expect(html()).toContain("Signing sets shop to “People I approve” (other people).")
    expect(html()).not.toContain("Signing sets meadow") // no agent of the person's and no record there
    expect(html()).not.toContain("Signing sets garden")
    api.myAgents = async () => null
    forget()
    await read()
    expect(html()).toContain("Signing sets meadow, shop to “Off”.")
  })

  it("the key list alone says what the unread settings cannot: no approvals any more, or maybe not everywhere", async () => {
    answer = null
    await read()
    expect(html()).toContain("Your settings could not be read")
    expect(html()).toContain(WEAK)
    keys = { ...keys, keys: [phone, { ...laptop, key_added: "" }] }
    forget()
    await read()
    expect(html()).toContain("No approvals, even with a new passkey.")
    expect(words()).toEqual(["Cancel", "Remove anyway", "Add a passkey first"])
    click("Remove anyway") // said, so it goes
    await vi.waitFor(() => { expect(order).toEqual(["remove"]) })
  })

  it("the number of a passkey removed before counts: what is older is in doubt", async () => {
    const tablet = await newKey("Tablet", phone)
    answer = came(...all(await approvals(NOW - 90)), ["garden", await approvals(NOW - 50, {}, tablet)])
    keys = { ...keys, removed: [{ credential_id: tablet.credential_id, at: NOW - 20 }] }
    expect((await plan()).parts[0]).toMatchObject({ unsure: true, signs: [] })
  })

  it("the last passkey takes every approval with it, also where nothing was ever signed, and offers no signature", async () => {
    keys = { ...keys, keys: [phone] }
    const NONE = "No approvals, even with a new passkey"
    expect(await table()).toEqual([["Require Signed Approvals", ["garden,meadow,shop", "All", NONE]]])
    answer = came(...await everything())
    expect((await table()).slice(0, 2)).toEqual([
      ["Require Signed Approvals", ["garden,meadow", "All but routine", NONE], ["shop", "Host only", NONE]],
      ["Accept foreign requests from", ["garden,meadow", "People I approve", "Anyone, without asking you"], ["shop", "Nobody", "Anyone, without asking you"]]])
    await read(true)
    expect(html(true)).toContain("Last passkey")
    expect(html(true)).not.toContain("signature")
    expect(words(true)).toEqual(["Cancel", "Remove anyway", "Add a passkey first"])
    click("Add a passkey first", true)
    expect([vi.mocked(props.onAdd).mock.calls.length, order]).toEqual([1, []])
    click("Remove anyway", true)
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() })
    expect(order).toEqual(["remove"])
  })

  it("signs no record again that has ended, and says what its \"Nobody\" still held", async () => {
    const at = NOW - 40 * DAY
    answer = came(...all(await approvals(at)), ...all(await requests(at)), ["shop", await follow(at)], ["garden", await pattern(at, { until: at + DAY })])
    expect(await table()).toEqual([["Accept foreign requests from", ["shop", "Nobody", "Anyone, without asking you"]]])
    expect((await plan()).signs).toEqual([])
    await read()
    expect(html()).toContain("Ended: not signed again.")
  })

  it.each([
    ["two of one second", async () => came(["garden", await approvals(NOW - 9)], ["garden", await approvals(NOW - 9, { default: "none" })])],
    ["one of the future", async () => came(["garden", await approvals(NOW + 200)])],
    ["a newer one kept here that did not come back yet", async () => {
      const raw = await approvals(NOW - 5, {}, laptop)
      saveApprovals("ann", { default: "most", homes: [], until: NOW + DAY, iat: NOW - 5, envelope: new TextDecoder().decode(raw), exp: NOW + DAY, took: ["garden"], old: {}, failed: [] })
      return came(["garden", await approvals(NOW - 9)])
    }],
    ["a subject that holds as many records as the stream keeps", async () => {
      const raw = await follow(NOW - 9, {}, laptop)
      return came(...Array.from({ length: 32 }, (): Row => ["shop", raw]))
    }],
    ["a newer one an agent states", async () => {
      api.myAgents = async () => [{ name: "a", home: "garden", last_login: 0, approvals: { level: "host", iat: NOW - 5 } }]
      return came(["garden", await approvals(NOW - 9)])
    }],
  ])("signs no setting again that is in doubt, and says so: %s", async (_why, records) => {
    answer = await records()
    const got = await plan()
    expect(got.parts.find((p) => p.label === "Require Signed Approvals")).toMatchObject({ unsure: true, rows: [], signs: [] })
    await read()
    expect(html()).toContain("Changed elsewhere: not signed again.")
  })

  it.each([
    ["the server could not read them", () => { answer = { state: "unreadable", records: [] } }],
    ["the console has no such route", () => { answer = null }],
    ["the call was refused", () => { answer = new Error("403") }],
    ["the key list was not read", () => { api.keysList = async () => { throw new Error("down") } }],
    ["the homes were not read", () => { api.homes = async () => { throw new Error("down") } }],
    ["a record cannot be judged", () => { answer = { state: "complete", records: [{ home: "garden", envelope: "%" }] } }],
  ])("says that the settings could not be read, never that nothing ends, and still removes: %s", async (_why, fails) => {
    fails()
    await read()
    expect(html()).toContain("Your settings could not be read")
    expect(html()).not.toContain("No setting ends")
    expect(words()).toEqual(["Cancel", "Remove"])
    click("Remove")
    await vi.waitFor(() => { expect(order).toEqual(["remove"]) })
  })

  it("says while the server still reads, and reads again", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      answer = { state: "reading", records: [] }
      expect(html()).toContain("Reading your settings")
      expect(words()).toEqual(["Cancel", "Remove"])
      answer = came(...await everything())
      await vi.waitFor(async () => { await vi.advanceTimersByTimeAsync(500); expect(html()).toContain("Without “Phone”") }, { interval: 5 })
    } finally { vi.useRealTimers() }
  })
})

describe("RT-6.55 step 5 signing with another passkey, then removing (#1768)", () => {
  const start = async (): Promise<Row[]> => {
    const rows = await everything()
    answer = came(...rows)
    await read()
    return rows
  }
  const idle = async (): Promise<void> => { await vi.waitFor(() => { expect(buttons().some((b) => b.props.disabled === true)).toBe(false) }, { timeout: 5000 }) }

  it("shows the signatures needed and three ways out", async () => {
    await start()
    expect(html()).toContain("Remove “Phone”?")
    expect(html()).toContain("4 signatures")
    expect(html()).not.toContain("Last passkey")
    expect(words()).toEqual(["Cancel", "Remove only", SIGN])
    click("Remove only")
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() })
    expect(order).toEqual(["remove"])
  })

  it("signs first and removes last; every setting keeps its value, its end and every other field", async () => {
    const rows = await start(), sent: Row[] = []
    const send = api.trustSend
    api.trustSend = async (b) => { await send(b); sent.push([b.home, new TextEncoder().encode(b.envelope)]) }
    person()
    click(SIGN)
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(order.filter((o) => !o.startsWith("send"))).toEqual(["gesture 1", "gesture 2", "gesture 3", "gesture 4", "remove"])
    expect(order.at(-1)).toBe("remove")

    const objects = (of: Row[]) => new Map(of.map(([, raw]) => {
      const o = loads(unb64u((loads(raw) as { object: string }).object)) as Record<string, Json>
      return [String(o.kind), o] as const
    }))
    const was = objects(rows), is = objects(sent)
    expect([...is.keys()].sort()).toEqual([...was.keys()].sort())
    for (const [kind, { iat, exp, nonce, signer_key, ...rest }] of is) {
      const { iat: iat0, exp: exp0, nonce: nonce0, signer_key: key0, ...before } = was.get(kind) as Record<string, Json>
      expect(rest).toEqual(before) // the value and `until` among them
      expect([Number(iat) > Number(iat0), exp !== exp0, nonce !== nonce0, key0, signer_key]).toEqual([true, true, true, phone.credential_id, laptop.credential_id])
    }

    // what the hosts find once the key is gone
    const left = { ...keys, keys: [laptop], removed: [{ credential_id: phone.credential_id, at: NOW }] }
    const own = await ownSettings([...rows, ...sent].map(([home, raw]) => ({ home, raw })), "ann", left, NOW + 60)
    expect([own.approvals.state, own.requests.state, own.follow.get("shop")?.state, own.pattern.get("garden")?.state]).toEqual(Array(4).fill("in-force"))
    expect(sent.map(([h]) => h).sort()).toEqual(["garden", "garden", "garden", "meadow", "meadow", "shop", "shop", "shop"])
  })

  it("keeps what it signed in this browser, so the page shows it and numbers go on above it", async () => {
    await start()
    person()
    click(SIGN)
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(loadApprovals("ann")).toMatchObject({ default: "most", until: NOW - 100 + 30 * DAY, took: ["meadow", "garden", "shop"], failed: [], old: {} })
    expect(loadForeign("ann")).toMatchObject({ default: "approved", until: NOW - 100 + 30 * DAY, own: ["shop"] })
    expect(loadPattern("ann", "garden")).toMatchObject({ pattern: "ad-hoc", until: NOW - 100 + 50 * DAY })
    const kept = loadFollows("ann").shop
    expect(kept).toMatchObject({ on: true, owner: "erin", repo: "github.com/acme/*", hosts: "one", until: NOW - 100 + 20 * DAY })
    expect(followNumber(kept)).toBeGreaterThan(NOW - 100)
    expect(nextFollowIat(kept, 0)).toBe(followNumber(kept) + 1)
    saveFollow("ann", "shop", { ...kept, iat: undefined, until: NOW - 200 + TERM_MAX, on: false } as never) // an older one, though its end is later
    expect(loadFollows("ann").shop?.on).toBe(true)
  })

  it("removes nothing after a dismissed signature, says what is signed, and \"Try again\" goes on with the rest", async () => {
    await start()
    person()
    dismiss = (n) => n === 2
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBe(2) })
    await idle()
    expect(props.remove).not.toHaveBeenCalled()
    expect(props.onClose).not.toHaveBeenCalled()
    for (const said of ["Require Signed Approvals: signed", "Accept foreign requests from: not signed: cancelled", "Accept tasks from: shop: not signed", "1 of 4 signed"]) expect(html()).toContain(said)
    click("Try again")
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(prompts).toBe(5) // the first setting's gesture is not asked again
    expect(order.filter((o) => o === "remove" || o === "gesture 5")).toEqual(["gesture 5", "remove"])
  })

  it("removes nothing while a home lacks a signed setting, and sends it there without another gesture", async () => {
    await start()
    person()
    refuse = (home) => home === "meadow" ? new TrustRefused("unavailable", 503, null) : null
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBe(4) }, { timeout: 5000 })
    await idle()
    expect(order).not.toContain("remove")
    expect(html()).toContain("2 of 4 signed")
    refuse = () => null
    order = []
    click("Try again")
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() })
    expect([prompts, order]).toEqual([4, ["send meadow", "send meadow", "remove"]])
  })

  it("a home without an agent of the person's takes none and stops nothing", async () => {
    await start()
    api.myAgents = async () => [{ name: "a", home: "garden", last_login: 0 }]
    forget()
    await read()
    person()
    refuse = (home) => home === "garden" ? null : new TrustRefused("refused", 403, null)
    click(SIGN)
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(order.at(-1)).toBe("remove")
  })

  it("a login that runs out while the dialog is open is asked for again, in the click", async () => {
    await start()
    person()
    refuse = () => new TrustRefused("login_stale", 403, "/login?fresh=1")
    click(SIGN)
    await vi.waitFor(() => { expect(words()).toContain("Sign in again") })
    await idle()
    expect(order).not.toContain("remove")
    expect(prompts).toBe(1)
    refuse = () => null
    let back: () => void = () => {}
    gate.mockImplementation((then) => { order.push("pop-up"); back = then })
    order = []
    click("Sign in again")
    expect([order, gate.mock.lastCall?.[1]]).toEqual([["pop-up"], true]) // within the click
    back()
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect([prompts, order.at(-1)]).toEqual([4, "remove"]) // what was signed goes out as it is
  })

  it("after the pop-up a browser that wants a click for the prompt gets one", async () => {
    await start()
    person()
    vi.spyOn(Date, "now").mockReturnValue(NOW * 1000) // refused at once: nobody saw a prompt
    let back: () => void = () => {}
    gate.mockImplementationOnce((then) => { back = then })
    dismiss = (n) => n === 1
    click(SIGN)
    back()
    await vi.waitFor(() => { expect(words()).toContain("Continue") })
    expect(html()).not.toContain("cancelled")
    expect(order).toEqual(["gesture 1"])
  })

  it("sends nothing and removes nothing once the dialog is closed during a gesture", async () => {
    await start()
    person()
    const real = navigator.credentials
    vi.stubGlobal("navigator", { credentials: { get: async (o: CredentialRequestOptions) => { const got = await real.get(o); leave(); return got } } })
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBe(1) })
    await new Promise((r) => { setTimeout(r, 50) })
    expect(order).toEqual(["gesture 1"])
  })

  it("replaces no setting that this browser signed anew while the dialog was open", async () => {
    await start()
    person()
    savePattern("ann", "garden", { pattern: "coordinator", iat: NOW - 5, until: NOW + DAY })
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBe(1) }, { timeout: 5000 })
    await idle()
    expect(html()).toContain("Require Signed Approvals: not signed (Changed meanwhile")
    expect(order).not.toContain("remove")
    click("Try again") // reads anew
    await read()
    expect(html()).toContain("Changed elsewhere: not signed again.")
  })

  it("a removal that fails leaves the dialog open, and the next try only removes", async () => {
    await start()
    person()
    vi.mocked(props.remove).mockResolvedValueOnce(false)
    click(SIGN)
    await vi.waitFor(() => { expect(props.remove).toHaveBeenCalledTimes(1) }, { timeout: 5000 })
    await idle()
    expect(props.onClose).not.toHaveBeenCalled()
    expect(html()).toContain("4 of 4 signed")
    click("Try again")
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() })
    expect(prompts).toBe(4)
  })

  /** Runs `then` after the gesture `n`, before anything is sent. */
  const afterGesture = (n: number, then: () => void | Promise<void>): void => {
    const real = navigator.credentials
    vi.stubGlobal("navigator", { ...navigator, credentials: { get: async (o: CredentialRequestOptions) => { const got = await real.get(o); if (prompts === n) await then(); return got } } })
  }

  it.each([
    ["a newer record came", async (rows: Row[]) => { const next = came(...rows, ["meadow", await approvals(NOW - 5, { default: "none" })]); return () => { answer = next } }],
    ["the key that signs was removed", async () => () => { keys = { ...keys, keys: [phone] } }],
    ["the key that signs counts for approvals no more", async () => () => { keys = { ...keys, keys: [phone, { ...laptop, key_added: "" }] } }],
    ["another setting would end too", async (rows: Row[]) => { const next = came(...rows, ["meadow", await pattern(NOW - 5, { home: "meadow" })]); return () => { answer = next } }],
    ["another tab kept a newer copy", async () => {
      const raw = await approvals(NOW - 5, {}, laptop)
      return () => { saveApprovals("ann", { default: "none", homes: [], until: NOW + DAY, iat: NOW - 5, envelope: new TextDecoder().decode(raw), exp: NOW + DAY, took: ["garden"], old: {}, failed: [] }) }
    }],
  ])("reads anew between the gesture and the sending, and sends nothing: %s", async (_why, changed) => {
    const change = await changed(await start())
    person()
    dismiss = (n) => n > 1
    afterGesture(1, change)
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBeGreaterThan(0) })
    await idle()
    expect(order.filter((o) => !o.startsWith("gesture"))).toEqual([])
    expect(html()).toContain("Require Signed Approvals: not signed (Changed meanwhile")
  })

  it("what cannot be read anew after the gesture stops the sending, and the next try asks for no second gesture", async () => {
    await start()
    person()
    const was = answer
    afterGesture(1, () => { answer = null })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("not signed (Your settings could not be read)") })
    await idle()
    expect(order).toEqual(["gesture 1"]) // no further passkey either
    answer = was
    click("Try again")
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(prompts).toBe(4)
  })

  it("another tab that holds the lock too long ends the run, and the next try asks for no second gesture", async () => {
    await start()
    person()
    const { credentials } = navigator
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      const waits = vi.fn((_name: string, { signal }: { signal: AbortSignal }) =>
        new Promise((_, no) => { signal.addEventListener("abort", () => { no(new DOMException("aborted", "AbortError")) }) }))
      vi.stubGlobal("navigator", { credentials, locks: { request: waits } })
      click(SIGN)
      await vi.waitFor(() => { expect(waits).toHaveBeenCalled() })
      await vi.advanceTimersByTimeAsync(LOCK_MS)
      await vi.waitFor(() => { expect(html()).toContain(`Require Signed Approvals: not signed (${BUSY_TEXT})`) })
    } finally { vi.useRealTimers() }
    await idle()
    expect(order).toEqual(["gesture 1"])
    vi.stubGlobal("navigator", { credentials })
    click("Try again")
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(prompts).toBe(4)
  })

  it.each([["shop", "Accept tasks from: shop"], ["everywhere", "Require Signed Approvals"]])("a send without an answer frees the lock, says that it may have been sent and ends the run: %s", async (where, what) => {
    answer = where === "shop" ? came(["shop", await follow(NOW - 100)], ["garden", await pattern(NOW - 100)]) : came(...await everything())
    await read()
    person()
    const { credentials } = navigator, send = api.trustSend, hangs = vi.fn(() => new Promise<void>(() => {}))
    api.trustSend = hangs
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      vi.stubGlobal("navigator", { credentials, locks: { request: async (_n: string, _h: object, job: () => Promise<unknown>) => { try { return await job() } finally { order.push("free") } } } })
      click(SIGN)
      await vi.waitFor(() => { expect(hangs).toHaveBeenCalled() })
      expect(order).toEqual(["gesture 1"])
      await vi.advanceTimersByTimeAsync(SEND_MS)
      await vi.waitFor(() => { expect(html()).toContain(`${what}: not signed (${NO_ANSWER_TEXT})`) })
    } finally { vi.useRealTimers() }
    await idle()
    expect([order, hangs.mock.calls.length]).toEqual([["gesture 1", "free"], 1]) // no further home, no further passkey
    api.trustSend = send
    click("Try again")
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(prompts).toBe(where === "shop" ? 2 : 4)
  })

  it("judges what changed while the sign-in pop-up was open", async () => {
    const next = came(...await start(), ["meadow", await approvals(NOW - 5, { default: "none" })])
    person()
    dismiss = (n) => n > 1
    let back: () => void = () => {}
    gate.mockImplementationOnce((then) => { back = then })
    click(SIGN)
    answer = next
    back()
    await vi.waitFor(() => { expect(prompts).toBeGreaterThan(0) })
    await idle()
    expect(order.some((o) => o.startsWith("send"))).toBe(false)
  })

  it("one act at a time, the sign-in pop-up included, and a pop-up without a login frees the buttons", async () => {
    await start()
    person()
    let not: (() => void) | undefined
    gate.mockImplementation((_then, _force, none) => { not = none })
    const act = Object.fromEntries(buttons().map((b) => [String(b.props.children), b.props.onClick as () => void]))
    act[SIGN]() // the same drawn page: no new state in between
    act[SIGN]()
    act["Remove only"]()
    expect(gate).toHaveBeenCalledTimes(1)
    expect(buttons().filter((b) => b.props.disabled === true)).toHaveLength(2)
    expect(order).toEqual([]) // nothing goes without the fresh login
    not?.()
    expect(buttons().filter((b) => b.props.disabled === true)).toHaveLength(0)
    click("Remove only")
    expect([gate.mock.calls.length, order]).toEqual([2, []])
  })

  it("no reading replaces the plan while an act runs, and the reading goes on after it", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      const wait = async (ms: number): Promise<void> => { await vi.advanceTimersByTimeAsync(ms); await Promise.resolve() }
      answer = came(...await everything())
      html()
      await vi.waitFor(async () => { await vi.advanceTimersByTimeAsync(1); expect(html()).toContain("4 signatures") }, { interval: 5 })
      let not: (() => void) | undefined
      gate.mockImplementation((_then, _force, none) => { not = none })
      click(SIGN)
      answer = came()
      await wait(40_000)
      expect(html()).toContain("4 signatures")
      not?.()
      await wait(40_000)
      await vi.waitFor(() => { expect(html()).toContain("No setting ends with it.") })
    } finally { vi.useRealTimers() }
  })

  it("focus goes to Cancel before the button that was clicked is disabled", async () => {
    await start()
    const cancel = buttons()[0] as unknown as { ref: { current: { focus: () => void } | null } }
    const focus = vi.fn(() => { expect(buttons().some((b) => b.props.disabled === true)).toBe(true) })
    cancel.ref.current = { focus }
    gate.mockImplementation(() => {})
    click(SIGN)
    expect(focus).toHaveBeenCalledTimes(1)
  })

  it("numbers what it signs above the record it replaces, also one ahead of this clock", async () => {
    const at = NOW + 50
    answer = came(["garden", await pattern(at)])
    await read()
    person()
    vi.spyOn(Date, "now").mockReturnValue(NOW * 1000)
    click(SIGN)
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(loadPattern("ann", "garden")?.iat).toBe(at + 1)
  })

  it("judges, sends and removes within this browser's lock, taken after the gesture", async () => {
    await start()
    person()
    const request = vi.fn(async (_name: string, _how: object, job: () => Promise<unknown>) => { order.push("lock"); const got = await job(); order.push("free"); return got })
    vi.stubGlobal("navigator", { ...navigator, locks: { request } })
    click(SIGN)
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(order.slice(0, 6)).toEqual(["gesture 1", "lock", "send meadow", "send garden", "send shop", "free"])
    expect(order.slice(-3)).toEqual(["lock", "remove", "free"])
    expect(request.mock.calls.map(([name]) => name)).toEqual(Array(5).fill("cb.sign.ann"))
  })

  it.each([["shop", "Accept tasks from: shop"], ["garden", "Coordinator: garden"]])("a home with an agent of the person's that refuses a setting of its own stops the removal: %s", async (home, what) => {
    answer = came(home === "shop" ? ["shop", await follow(NOW - 100)] : ["garden", await pattern(NOW - 100)])
    await read()
    person()
    for (const no of [new TrustRefused("refused", 403, null), new TrustRefused("unavailable", 503, null)]) {
      refuse = () => no
      click(order.length === 0 ? SIGN : "Try again")
      await vi.waitFor(() => { expect(prompts).toBe(1) })
      await idle()
      expect(html()).toContain(`${what}: not signed (`)
    }
    expect(order).toEqual(["gesture 1"])
  })

  it("with the person's agents unread every refusal counts, and nothing is removed", async () => {
    api.myAgents = async () => null
    answer = came(...all(await approvals(NOW - 100)), ["shop", await follow(NOW - 100)])
    await read()
    person()
    refuse = (home) => home === "shop" ? new TrustRefused("refused", 403, null) : null
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBe(2) }, { timeout: 5000 })
    await idle()
    expect(html()).toContain("0 of 2 signed")
    expect(order).not.toContain("remove")
  })

  it.each(["Remove only", SIGN])("%s: a key that went meanwhile in another tab closes the dialog and reads the page's list anew", async (label) => {
    await start()
    person()
    if (label === SIGN) afterGesture(4, () => { const send = api.trustSend; api.trustSend = async (b) => { await send(b); keys = { ...keys, keys: [laptop] } } })
    else keys = { ...keys, keys: [laptop] }
    click(label)
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect([order.includes("remove"), vi.mocked(props.reload).mock.calls.length]).toEqual([false, 1])
  })

  it("a key that is gone when the dialog reads reloads the page's list too", async () => {
    keys = { ...keys, keys: [laptop] }
    html()
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() })
    expect(props.reload).toHaveBeenCalledTimes(1)
  })

  it("Remove only takes no last key that the dialog did not call the last", async () => {
    await start()
    keys = { ...keys, keys: [phone] }
    click("Remove only")
    await vi.waitFor(() => { expect(html()).toContain("Last passkey") })
    expect(html()).toContain(NOT_AS_SHOWN)
    expect([order, vi.mocked(props.reload).mock.calls.length]).toEqual([[], 1])
    click("Remove anyway")
    await vi.waitFor(() => { expect(order).toEqual(["remove"]) })
  })

  it("the same where the settings could not be read", async () => {
    answer = null
    await read()
    keys = { ...keys, keys: [phone] }
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    expect(order).toEqual([])
  })

  it("Remove only takes no last key that counts for approvals unsaid either", async () => {
    await start()
    keys = { ...keys, keys: [phone, { ...laptop, key_added: "" }] }
    click("Remove only")
    await vi.waitFor(() => { expect(html()).toContain("No other passkey counts for approvals.") })
    expect(order).toEqual([])
  })

  it.each(["gone", "unread"])("after the signatures the key stays where the one that signed is %s", async (how) => {
    const tablet = await newKey("Tablet", phone)
    await start()
    person()
    let sends = 0
    const send = api.trustSend, list = api.keysList
    api.trustSend = async (b) => {
      await send(b)
      if (++sends < 8) return
      if (how === "gone") keys = { ...keys, keys: [phone, tablet] }
      else api.keysList = async () => { throw new Error("down") }
    }
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain(how === "gone" ? NOT_AS_SHOWN : "Not removed: your settings could not be read.") }, { timeout: 5000 })
    expect(order).not.toContain("remove")
    api.keysList = list
  })

  it("Remove only works where neither the settings nor the list can be read", async () => {
    api.keysList = async () => { throw new Error("down") }
    await read()
    click("Remove")
    await vi.waitFor(() => { expect(order).toEqual(["remove"]) })
  })

  it("removes nothing where the page was left while the list was read", async () => {
    await start()
    let done: (v: KeysView) => void = () => {}
    api.keysList = () => new Promise((r) => { done = r })
    click("Remove only")
    leave()
    done(keys)
    await new Promise((r) => { setTimeout(r, 20) })
    expect(order).toEqual([])
  })

  /** A new follow by the phone: it would end too. */
  const oneMore = async (rows: Row[]): Promise<TrustOwn> => came(...rows, ["meadow", await pattern(NOW - 5, { home: "meadow" })])

  it("Remove only stops where a setting came that the dialog did not name, and shows it", async () => {
    await read()
    expect(html()).toContain("No setting ends with it.")
    answer = await oneMore([])
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain("No coordinator") })
    expect(html()).toContain(NOT_AS_SHOWN)
    expect(order).toEqual([])
    click("Remove only")
    await vi.waitFor(() => { expect(order).toEqual(["remove"]) })
  })

  it.each(["another setting", "a newer one of a signed kind"])("stops before the removal where %s was signed after the last gesture", async (what) => {
    const rows = await start(), next = what === "another setting" ? await oneMore(rows) : came(...rows, ["garden", await pattern(NOW + 50)])
    person()
    let sends = 0
    const send = api.trustSend
    api.trustSend = async (b) => { await send(b); if (++sends === 8) answer = next }
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) }, { timeout: 4000 })
    expect(order).not.toContain("remove")
  })

  it.each([
    ["a setting in doubt", async () => came(["garden", await approvals(NOW - 9)], ["garden", await approvals(NOW - 9, { default: "none" })])],
    ["another value that signing again brings", async () => came(...all(await approvals(NOW - 100, { homes: [] })), ["shop", await approvals(NOW - 100, { homes: [] })], ["meadow", await approvals(NOW - 50, { default: "host", homes: [] }, laptop)])],
  ])("Remove only stops at %s that the dialog did not name", async (what, next) => {
    answer = what === "a setting in doubt" ? came() : came(...all(await approvals(NOW - 100, { homes: [] })))
    await read()
    answer = await next()
    click(what === "a setting in doubt" ? "Remove" : "Remove only")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    expect(order).toEqual([])
  })

  it.each(["still reads", "does not say"])("Remove takes no key before the dialog said anything of the settings: the server %s", async (how) => {
    answer = { state: "reading", records: [] }
    html()
    await new Promise((r) => { setTimeout(r, 20) })
    expect(html()).toContain("Reading your settings")
    if (how === "does not say") answer = null
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain("Not removed: your settings could not be read.") })
    await idle()
    expect(order).toEqual([])
  })

  it("Remove during the first reading stops where it finds a setting", async () => {
    let done: (v: TrustOwn) => void = () => {}
    const got = came(...await everything()), own = api.trustOwn
    api.trustOwn = () => new Promise<TrustOwn>((r) => { done = r })
    html()
    api.trustOwn = own
    answer = got
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    done(got)
    expect(order).toEqual([])
  })

  it.each([
    ["none counts for approvals any more", () => [phone, { ...laptop, key_added: "" }], "No approvals, even with a new passkey."],
    ["some hosts may not count the one left", () => [phone, laptop], "Some of your hosts may not count “Laptop” for approvals."],
  ])("with the settings unread Remove only stops at what the key list says anew: %s", async (_what, next, says) => {
    const now = next(), { key_added: _, ...first } = laptop
    keys = { ...keys, keys: [first, phone] }
    answer = null
    await read()
    expect(words()).toEqual(["Cancel", "Remove"])
    expect(html()).not.toContain(says)
    keys = { ...keys, keys: now }
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain(says) })
    expect(html()).toContain(NOT_AS_SHOWN)
    expect(order).toEqual([])
  })

  it("sends nothing where the key that signs came to count on fewer hosts than shown", async () => {
    const weak = laptop
    await laptopFirst()
    const list = [phone, weak]
    await start()
    person()
    afterGesture(1, () => { keys = { ...keys, keys: list } })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("Changed meanwhile") })
    expect(order).toEqual(["gesture 1"])
  })

  it("a removal that failed is judged anew at the next try", async () => {
    const next = await oneMore(await start())
    person()
    vi.mocked(props.remove).mockResolvedValueOnce(false)
    click(SIGN)
    await vi.waitFor(() => { expect(props.remove).toHaveBeenCalledTimes(1) }, { timeout: 4000 })
    await idle()
    answer = next
    click("Try again")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    expect(props.remove).toHaveBeenCalledTimes(1)
  })

  it("settings that can be read no more are said before Remove only takes the key", async () => {
    await start()
    answer = null
    click("Remove only")
    await vi.waitFor(() => { expect(html()).toContain("Your settings could not be read") })
    expect(order).toEqual([])
    await idle()
    click("Remove")
    await vi.waitFor(() => { expect(order).toEqual(["remove"]) })
  })

  it("removes nothing where another tab removed the key that signed while this one waited", async () => {
    await start()
    person()
    const { credentials } = navigator
    const request = async (_name: string, _how: object, job: () => Promise<unknown>) => { if (order.filter((o) => o.startsWith("send")).length === 8) keys = { ...keys, keys: [phone] }; return job() }
    vi.stubGlobal("navigator", { credentials, locks: { request } })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) }, { timeout: 4000 })
    expect(order).not.toContain("remove")
  })

  it("asks for no further passkey once something changed", async () => {
    const next = came(...await start(), ["meadow", await approvals(NOW - 5, { default: "none" })])
    person()
    afterGesture(1, () => { answer = next })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("Changed meanwhile") })
    await idle()
    expect(order).toEqual(["gesture 1"])
  })

  it("reads no longer than the limit, and lets the next tab go on, also from a closed dialog", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      const got = readRemoval({ ...api, trustOwn: () => new Promise(() => {}) }, "ann", phone)
      await vi.advanceTimersByTimeAsync(READ_MS)
      expect(await got).toEqual({ state: "unread", keys })
      const none = readRemoval({ ...api, keysList: () => new Promise(() => {}) }, "ann", phone)
      await vi.advanceTimersByTimeAsync(READ_MS)
      expect(await none).toEqual({ state: "unread", keys: null })
    } finally { vi.useRealTimers() }
  })

  it("a dialog closed while it waited for another tab reads nothing", async () => {
    await start()
    person()
    const reads = vi.fn(api.trustOwn), { credentials } = navigator
    api.trustOwn = reads
    let go: () => void = () => {}
    const request = async (_name: string, _how: object, job: () => Promise<unknown>) => { await new Promise<void>((r) => { go = r }); return job() }
    vi.stubGlobal("navigator", { credentials, locks: { request } })
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBe(1) })
    await new Promise((r) => { setTimeout(r, 20) })
    leave()
    go()
    await new Promise((r) => { setTimeout(r, 20) })
    expect([reads.mock.calls.length, order]).toEqual([0, ["gesture 1"]])
  })

  it("sends nothing where the dialog was closed while it read anew", async () => {
    await start()
    person()
    const own = api.trustOwn
    api.trustOwn = async () => { const got = await own(); if (prompts > 0) leave(); return got }
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBe(1) })
    await new Promise((r) => { setTimeout(r, 50) })
    expect(order).toEqual(["gesture 1"])
  })

  it("a reading that runs into a click is not shown", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      answer = came(...await everything())
      html()
      await vi.waitFor(async () => { await vi.advanceTimersByTimeAsync(1); expect(html()).toContain("4 signatures") }, { interval: 5 })
      let done: (v: TrustOwn) => void = () => {}
      const reads = vi.fn(() => new Promise<TrustOwn>((r) => { done = r }))
      api.trustOwn = reads
      await vi.advanceTimersByTimeAsync(30_000)
      expect(reads).toHaveBeenCalledTimes(1)
      gate.mockImplementation(() => {})
      click(SIGN)
      done(came())
      for (let i = 0; i < 20; i++) await vi.advanceTimersByTimeAsync(1)
      expect(html()).toContain("4 signatures")
    } finally { vi.useRealTimers() }
  })

  it("a click during the first reading, then no login: the settings are there within two seconds", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      let done: (v: TrustOwn) => void = () => {}
      const got = came(...await everything())
      api.trustOwn = () => new Promise<TrustOwn>((r) => { done = r })
      html()
      let not: (() => void) | undefined
      gate.mockImplementation((_then, _force, none) => { not = none })
      click("Remove")
      done(got)
      for (let i = 0; i < 20; i++) await vi.advanceTimersByTimeAsync(1)
      expect(html()).toContain("Reading your settings")
      not?.()
      api.trustOwn = async () => got
      await vi.advanceTimersByTimeAsync(2_000)
      await new Promise<void>((r) => { const t = setInterval(() => { clearInterval(t); r() }, 100) }) // the real clock
      expect(html()).toContain("4 signatures")
    } finally { vi.useRealTimers() }
  })
})

describe("RT-6.55 step 5 a setting whose passkey was removed (#1768)", () => {
  it("a follow says Off, with the way to sign it, until one signed since", () => {
    const s = { on: true, whose: "owner", sandboxed: true, repo: "", hosts: "", owner: "erin", until: NOW + 80 * DAY } as const
    const look = followLook(s, "erin", NOW), at = followNumber(s)
    expect(removedLook(look, s, at)).toEqual({ value: "Off", to: "Coordinator", why: "passkey removed", removed: true })
    expect(removedLook(look, s, at - 1)).toBe(look)
    expect(removedLook(look, s, undefined)).toBe(look)
    expect(removedLook({ value: "Off" }, undefined, at)).toEqual({ value: "Off" })
  })

  it("a home without a coordinator says Coordinator, and \"Sign\" beside it signs \"No coordinator\" anew", async () => {
    const at = NOW + 40 // above this browser's clock
    savePattern("ann", "garden", { pattern: "ad-hoc", iat: NOW - 9, until: NOW + DAY })
    const lost = new Map([["garden", at]])
    expect(patternKept("ann", "garden", lost)).toBeNull()
    expect(patternKept("ann", "garden", undefined)?.pattern).toBe("ad-hoc")
    const draw = (view: KeysView) => render(() => PatternSwitch({ home: "garden", by: { api, anchor: "ann", view, lost }, tasks: null }))
    const left = { ...keys, keys: [laptop] }
    expect(renderToStaticMarkup(draw(left))).toMatch(/aria-pressed="true"[^>]*>.*Coordinator<\/button>.*No coordinator: passkey removed/)
    const sign = flat(draw(left)).find((e) => e.props["aria-label"] === "Sign: No coordinator in garden")
    ;(sign?.props.onClick as () => void)()
    await vi.waitFor(() => { expect(loadPattern("ann", "garden")).toMatchObject({ pattern: "ad-hoc", iat: at + 1 }) })
    expect(renderToStaticMarkup(draw(left))).not.toContain("passkey removed")
  })
})
