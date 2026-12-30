// RT-6.55 step 5: what ends with a passkey, and signing it with another one first (#1768). The records are really
// signed (softPasskey) and judged by the hosts' rules (trust/ownSettings.ts, held to the hosts by the shared vectors).
import { isValidElement, type ReactElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
import { mockApi } from "../api/mock"
import { TrustRefused, type ConsoleApi, type HomesAnswer, type KeysView, type MyAgent, type PersonKey, type TrustOwn } from "../api/types"
import { loadApprovals, saveApprovals } from "../trust/approvalsStore"
import { chatApprovalsEnvelope, followEnvelope, foreignRequestsEnvelope, patternEnvelope } from "../trust/build"
import { followNumber, loadFollows, nextFollowIat, saveFollow } from "../trust/followStore"
import { loadForeign } from "../trust/foreignStore"
import { ownSettings } from "../trust/ownSettings"
import { loadPattern, savePattern } from "../trust/patternStore"
import { b64u, loads, TERM_MAX, unb64u, type Bytes, type Json } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { forget, leave, pageGlobals, render } from "./hookTestHelper"
import { patternKept, PatternSwitch } from "./PatternSwitch"
import { grouped } from "./removal"
import { otherKey, readRemoval } from "./removalSign"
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

/** `by`: signed in by a listed key; the hosts and the login service check that, the page only sees that it is there. */
async function newKey(label: string, by?: "signed in"): Promise<PersonKey> {
  const made = await soft.credentials.create({}) as { rawId: ArrayBuffer; response: { getPublicKey(): ArrayBuffer } }
  return { credential_id: b64u(new Uint8Array(made.rawId)), alg: "ES256", public_key: b64u(new Uint8Array(made.response.getPublicKey())), label, added: 1, ...(by ? { key_added: "AAAA" } : {}) }
}

beforeEach(async () => {
  forget()
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
  order = []; prompts = 0; refuse = () => null; dismiss = () => false
  vi.stubGlobal("PublicKeyCredential", class {})
  vi.stubGlobal("navigator", { credentials: soft.credentials })
  phone = await newKey("Phone"); laptop = await newKey("Laptop", "signed in")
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
    const older = await requests(NOW - 200, { default: "nobody", homes: [{ home: "garden", level: "approved", people: [] }] }, laptop)
    answer = came(...all(await approvals(NOW - 200, { default: "none" }, laptop)), ["meadow", older], ["garden", older], ...await everything())
    const [first, second] = await table()
    expect(first).toEqual(["Require Signed Approvals", ["garden,meadow", "All but routine", "Off or All"], ["shop", "Host only", "Host only or All"]])
    expect(second).toEqual(["Accept foreign requests from", ["garden", "People I approve", "Anyone, without asking you"],
      ["meadow", "People I approve", "Nobody"], ["shop", "Nobody", "Anyone, without asking you"]])
  })

  it("takes the least strict of what each remaining passkey signed, while it runs", async () => {
    const tablet = await newKey("Tablet", "signed in")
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
    expect(html()).toContain("No other passkey counts for approvals.")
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

  it("the number of a passkey removed before counts: what is older is in doubt", async () => {
    const tablet = await newKey("Tablet", "signed in")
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

  it("says while the server still reads, reads again, and may remove meanwhile", async () => {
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
    await vi.waitFor(() => { expect(prompts).toBe(3) }, { timeout: 5000 })
    await idle()
    expect(html()).toContain("Coordinator: garden: not signed (Changed meanwhile")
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
    dismiss = (n) => n === 2
    afterGesture(1, () => { answer = null })
    click(SIGN)
    await vi.waitFor(() => { expect(prompts).toBe(2) })
    await idle()
    expect(order).toEqual(["gesture 1", "gesture 2"])
    expect(html()).toContain("Your settings could not be read")
    answer = was
    click("Try again")
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(prompts).toBe(5)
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

  it("judges and sends within this browser's lock, taken after the gesture", async () => {
    await start()
    person()
    const request = vi.fn(async (_name: string, job: () => Promise<unknown>) => { order.push("lock"); const got = await job(); order.push("free"); return got })
    vi.stubGlobal("navigator", { ...navigator, locks: { request } })
    click(SIGN)
    await vi.waitFor(() => { expect(props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(order.slice(0, 6)).toEqual(["gesture 1", "lock", "send meadow", "send garden", "send shop", "free"])
    expect(request.mock.calls.map(([name]) => name)).toEqual(Array(4).fill("cb.removal.ann"))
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
    expect(html()).toContain("Not removed: your passkeys changed meanwhile.")
    expect([order, vi.mocked(props.reload).mock.calls.length]).toEqual([[], 1])
    click("Remove anyway")
    await vi.waitFor(() => { expect(order).toEqual(["remove"]) })
  })

  it("the same where the settings could not be read", async () => {
    answer = null
    await read()
    keys = { ...keys, keys: [phone] }
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain("Not removed: your passkeys changed meanwhile.") })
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
    await start()
    person()
    const tablet = await newKey("Tablet", "signed in")
    let sends = 0
    const send = api.trustSend, list = api.keysList
    api.trustSend = async (b) => {
      await send(b)
      if (++sends < 8) return
      if (how === "gone") keys = { ...keys, keys: [phone, tablet] }
      else api.keysList = async () => { throw new Error("down") }
    }
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("Not removed: your passkeys") }, { timeout: 5000 })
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
