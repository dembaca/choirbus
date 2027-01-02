// RT-6.55 step 5: signing with another passkey first, then removing (#1768).
import { describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))
import { TrustRefused, type KeysView, type TrustOwn } from "../api/types"
import { BUSY_TEXT, LOCK_MS } from "../trust/alone"
import { loadApprovals, saveApprovals } from "../trust/approvalsStore"
import { followNumber, loadFollows, nextFollowIat, saveFollow } from "../trust/followStore"
import { loadForeign } from "../trust/foreignStore"
import { NO_ANSWER_TEXT, SEND_MS } from "../trust/limit"
import { ownSettings } from "../trust/ownSettings"
import { loadPattern, savePattern } from "../trust/patternStore"
import { loads, TERM_MAX, unb64u, type Json } from "../trust/signedobj"
import { softPasskey } from "../trust/softPasskey"
import { forget, leave } from "./hookTestHelper"
import { READ_MS, readRemoval } from "./removalSign"
import { failureText } from "./TrustParts"
import {
  all, approvals, buttons, came, click, DAY, everything, follow, gate, given, html, laptopFirst, newKey,
  NOT_AS_SHOWN, NOW, ORIGIN, pattern, person, read, removalPage, type Row, SIGN, words,
} from "./removalTestHelper"

removalPage(softPasskey(ORIGIN))

describe("RT-6.55 step 5 signing with another passkey, then removing (#1768)", () => {
  const start = async (): Promise<Row[]> => {
    const rows = await everything()
    given.answer = came(...rows)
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
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() })
    expect(given.order).toEqual(["remove"])
  })

  it("signs first and removes last; every setting keeps its value, its end and every other field", async () => {
    const rows = await start(), sent: Row[] = []
    const send = given.api.trustSend
    given.api.trustSend = async (b) => { await send(b); sent.push([b.home, new TextEncoder().encode(b.envelope)]) }
    person()
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(given.order.filter((o) => !o.startsWith("send"))).toEqual(["gesture 1", "gesture 2", "gesture 3", "gesture 4", "remove"])
    expect(given.order.at(-1)).toBe("remove")

    const objects = (of: Row[]) => new Map(of.map(([, raw]) => {
      const o = loads(unb64u((loads(raw) as { object: string }).object)) as Record<string, Json>
      return [String(o.kind), o] as const
    }))
    const was = objects(rows), is = objects(sent)
    expect([...is.keys()].sort()).toEqual([...was.keys()].sort())
    for (const [kind, { iat, exp, nonce, signer_key, ...rest }] of is) {
      const { iat: iat0, exp: exp0, nonce: nonce0, signer_key: key0, ...before } = was.get(kind) as Record<string, Json>
      expect(rest).toEqual(before) // the value and `until` among them
      expect([Number(iat) > Number(iat0), exp !== exp0, nonce !== nonce0, key0, signer_key]).toEqual([true, true, true, given.phone.credential_id, given.laptop.credential_id])
    }

    // what the hosts find once the key is gone
    const left = { ...given.keys, keys: [given.laptop], removed: [{ credential_id: given.phone.credential_id, at: NOW }] }
    const own = await ownSettings([...rows, ...sent].map(([home, raw]) => ({ home, raw })), "ann", left, NOW + 60)
    expect([own.approvals.state, own.requests.state, own.follow.get("shop")?.state, own.pattern.get("garden")?.state]).toEqual(Array(4).fill("in-force"))
    expect(sent.map(([h]) => h).sort()).toEqual(["garden", "garden", "garden", "meadow", "meadow", "shop", "shop", "shop"])
  })

  it("keeps what it signed in this browser, so the page shows it and numbers go on above it", async () => {
    await start()
    person()
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(loadApprovals("ann")).toMatchObject({ default: "most", until: NOW - 100 + 30 * DAY, took: ["meadow", "garden", "shop"], failed: [], old: {} })
    expect(loadForeign("ann")).toMatchObject({ default: "approved", until: NOW - 100 + 30 * DAY, own: ["shop"] })
    expect(loadPattern("ann", "garden")).toMatchObject({ pattern: "ad-hoc", until: NOW - 100 + 50 * DAY })
    expect(loadPattern("ann", "garden")).not.toHaveProperty("reviewers") // the record had none
    const kept = loadFollows("ann").shop
    expect(kept).toMatchObject({ on: true, owner: "erin", repo: "github.com/acme/*", hosts: "one", until: NOW - 100 + 20 * DAY })
    expect(followNumber(kept)).toBeGreaterThan(NOW - 100)
    expect(nextFollowIat(kept, 0)).toBe(followNumber(kept) + 1)
    saveFollow("ann", "shop", { ...kept, iat: undefined, until: NOW - 200 + TERM_MAX, on: false } as never) // an older one, though its end is later
    expect(loadFollows("ann").shop?.on).toBe(true)
  })

  it("signs a pattern with \"Designated Reviewers\" anew with them, on the bus and in this browser (RT-6.70 step 8)", async () => {
    given.answer = came(["garden", await pattern(NOW - 100, { pattern: "coordinator", reviewers: true })])
    await read()
    person()
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(loadPattern("ann", "garden")).toMatchObject({ pattern: "coordinator", reviewers: true, until: NOW - 100 + 50 * DAY })
  })

  it("removes nothing after a dismissed signature, says what is signed, and \"Try again\" goes on with the rest", async () => {
    await start()
    person()
    given.dismiss = (n) => n === 2
    click(SIGN)
    await vi.waitFor(() => { expect(given.prompts).toBe(2) })
    await idle()
    expect(given.props.remove).not.toHaveBeenCalled()
    expect(given.props.onClose).not.toHaveBeenCalled()
    for (const said of ["Require Signed Approvals: signed", "Accept foreign requests from: not signed: cancelled", "Accept tasks from: shop: not signed", "1 of 4 signed"]) expect(html()).toContain(said)
    click("Try again")
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(given.prompts).toBe(5) // the first setting's gesture is not asked again
    expect(given.order.filter((o) => o === "remove" || o === "gesture 5")).toEqual(["gesture 5", "remove"])
  })

  it("removes nothing while a home lacks a signed setting, and sends it there without another gesture", async () => {
    await start()
    person()
    given.refuse = (home) => home === "meadow" ? new TrustRefused("unavailable", 503, null) : null
    click(SIGN)
    await vi.waitFor(() => { expect(given.prompts).toBe(4) }, { timeout: 5000 })
    await idle()
    expect(given.order).not.toContain("remove")
    expect(html()).toContain("2 of 4 signed")
    given.refuse = () => null
    given.order = []
    click("Try again")
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() })
    expect([given.prompts, given.order]).toEqual([4, ["send meadow", "send meadow", "remove"]])
  })

  it("a login that runs out while the dialog is open is asked for again, in the click", async () => {
    await start()
    person()
    given.refuse = () => new TrustRefused("login_stale", 403, "/login?fresh=1")
    click(SIGN)
    await vi.waitFor(() => { expect(words()).toContain("Sign in again") })
    await idle()
    expect(given.order).not.toContain("remove")
    expect(given.prompts).toBe(1)
    given.refuse = () => null
    let back: () => void = () => {}
    gate.mockImplementation((then) => { given.order.push("pop-up"); back = then })
    given.order = []
    click("Sign in again")
    expect([given.order, gate.mock.lastCall?.[1]]).toEqual([["pop-up"], true]) // within the click
    back()
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect([given.prompts, given.order.at(-1)]).toEqual([4, "remove"]) // what was signed goes out as it is
  })

  it("after the pop-up a browser that wants a click for the prompt gets one", async () => {
    await start()
    person()
    vi.spyOn(Date, "now").mockReturnValue(NOW * 1000) // refused at once: nobody saw a prompt
    let back: () => void = () => {}
    gate.mockImplementationOnce((then) => { back = then })
    given.dismiss = (n) => n === 1
    click(SIGN)
    back()
    await vi.waitFor(() => { expect(words()).toContain("Continue") })
    expect(html()).not.toContain("cancelled")
    expect(given.order).toEqual(["gesture 1"])
  })

  it("sends nothing and removes nothing once the dialog is closed during a gesture", async () => {
    await start()
    person()
    const real = navigator.credentials
    vi.stubGlobal("navigator", { credentials: { get: async (o: CredentialRequestOptions) => { const got = await real.get(o); leave(); return got } } })
    click(SIGN)
    await vi.waitFor(() => { expect(given.prompts).toBe(1) })
    await new Promise((r) => { setTimeout(r, 50) })
    expect(given.order).toEqual(["gesture 1"])
  })

  it("replaces no setting that this browser signed anew while the dialog was open", async () => {
    await start()
    person()
    savePattern("ann", "garden", { pattern: "coordinator", iat: NOW - 5, until: NOW + DAY })
    click(SIGN)
    await vi.waitFor(() => { expect(given.prompts).toBe(1) }, { timeout: 5000 })
    await idle()
    expect(html()).toContain("Require Signed Approvals: not signed (Changed meanwhile")
    expect(given.order).not.toContain("remove")
    click("Try again") // reads anew
    await read()
    expect(html()).toContain("Changed elsewhere in garden: not signed again.")
  })

  it("a removal that fails leaves the dialog open, and the next try only removes", async () => {
    await start()
    person()
    vi.mocked(given.props.remove).mockResolvedValueOnce(false)
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.remove).toHaveBeenCalledTimes(1) }, { timeout: 5000 })
    await idle()
    expect(given.props.onClose).not.toHaveBeenCalled()
    expect(html()).toContain("4 of 4 signed")
    click("Try again")
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() })
    expect(given.prompts).toBe(4)
  })

  /** Runs `then` after the gesture `n`, before anything is sent. */
  const afterGesture = (n: number, then: () => void | Promise<void>): void => {
    const real = navigator.credentials
    vi.stubGlobal("navigator", { ...navigator, credentials: { get: async (o: CredentialRequestOptions) => { const got = await real.get(o); if (given.prompts === n) await then(); return got } } })
  }

  it.each([
    ["a newer record came", async (rows: Row[]) => { const next = came(...rows, ["meadow", await approvals(NOW - 5, { default: "none" })]); return () => { given.answer = next } }],
    ["the key that signs was removed", async () => () => { given.keys = { ...given.keys, keys: [given.phone] } }],
    ["the key that signs counts for approvals no more", async () => () => { given.keys = { ...given.keys, keys: [given.phone, { ...given.laptop, key_added: "" }] } }],
    ["another setting would end too", async (rows: Row[]) => { const next = came(...rows, ["meadow", await pattern(NOW - 5, { home: "meadow" })]); return () => { given.answer = next } }],
    ["another tab kept a newer copy", async () => {
      const raw = await approvals(NOW - 5, {}, given.laptop)
      return () => { saveApprovals("ann", { default: "none", homes: [], until: NOW + DAY, iat: NOW - 5, envelope: new TextDecoder().decode(raw), exp: NOW + DAY, took: ["garden"], old: {}, failed: [] }) }
    }],
  ])("reads anew between the gesture and the sending, and sends nothing: %s", async (_why, changed) => {
    const change = await changed(await start())
    person()
    given.dismiss = (n) => n > 1
    afterGesture(1, change)
    click(SIGN)
    await vi.waitFor(() => { expect(given.prompts).toBeGreaterThan(0) })
    await idle()
    expect(given.order.filter((o) => !o.startsWith("gesture"))).toEqual([])
    expect(html()).toContain("Require Signed Approvals: not signed (Changed meanwhile")
  })

  it("what cannot be read anew after the gesture stops the sending, and the next try asks for no second gesture", async () => {
    await start()
    person()
    const was = given.answer
    afterGesture(1, () => { given.answer = null })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("not signed (Your settings could not be read)") })
    await idle()
    expect(given.order).toEqual(["gesture 1"]) // no further passkey either
    given.answer = was
    click("Try again")
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(given.prompts).toBe(4)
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
    expect(given.order).toEqual(["gesture 1"])
    vi.stubGlobal("navigator", { credentials })
    click("Try again")
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(given.prompts).toBe(4)
  })

  it("the console's limit ends the run there too: one gesture, and a Try again starts at the first unsigned row (#1910)", async () => {
    await start()
    person()
    given.refuse = () => new TrustRefused("rate", 429, null)
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("not signed (") })
    await idle()
    // the limit is no refusal to go on from: no second passkey, the row keeps its own text
    expect([given.prompts, given.order]).toEqual([1, ["gesture 1"]])
    expect(html()).toContain(failureText(new TrustRefused("rate", 429, null)))
    // Try again reopens every unsigned row, so it starts at the first: the run goes on and ends
    given.refuse = () => null
    click("Try again")
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(given.prompts).toBe(4)
  })

  it.each([["shop", "Accept tasks from: shop"], ["everywhere", "Require Signed Approvals"]])("a send without an answer frees the lock, says that it may have been sent and ends the run: %s", async (where, what) => {
    given.answer = where === "shop" ? came(["shop", await follow(NOW - 100)], ["garden", await pattern(NOW - 100)]) : came(...await everything())
    await read()
    person()
    const { credentials } = navigator, send = given.api.trustSend, hangs = vi.fn(() => new Promise<void>(() => {}))
    given.api.trustSend = hangs
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      vi.stubGlobal("navigator", { credentials, locks: { request: async (_n: string, _h: object, job: () => Promise<unknown>) => { try { return await job() } finally { given.order.push("free") } } } })
      click(SIGN)
      await vi.waitFor(() => { expect(hangs).toHaveBeenCalled() })
      expect(given.order).toEqual(["gesture 1"])
      await vi.advanceTimersByTimeAsync(SEND_MS)
      await vi.waitFor(() => { expect(html()).toContain(`${what}: not signed (${NO_ANSWER_TEXT})`) })
    } finally { vi.useRealTimers() }
    await idle()
    expect([given.order, hangs.mock.calls.length]).toEqual([["gesture 1", "free"], 1]) // no further home, no further passkey
    given.api.trustSend = send
    click("Try again")
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(given.prompts).toBe(where === "shop" ? 2 : 4)
  })

  it("judges what changed while the sign-in pop-up was open", async () => {
    const next = came(...await start(), ["meadow", await approvals(NOW - 5, { default: "none" })])
    person()
    given.dismiss = (n) => n > 1
    let back: () => void = () => {}
    gate.mockImplementationOnce((then) => { back = then })
    click(SIGN)
    given.answer = next
    back()
    await vi.waitFor(() => { expect(given.prompts).toBeGreaterThan(0) })
    await idle()
    expect(given.order.some((o) => o.startsWith("send"))).toBe(false)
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
    expect(given.order).toEqual([]) // nothing goes without the fresh login
    not?.()
    expect(buttons().filter((b) => b.props.disabled === true)).toHaveLength(0)
    click("Remove only")
    expect([gate.mock.calls.length, given.order]).toEqual([2, []])
  })

  it("no reading replaces the plan while an act runs, and the reading goes on after it", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      const wait = async (ms: number): Promise<void> => { await vi.advanceTimersByTimeAsync(ms); await Promise.resolve() }
      given.answer = came(...await everything())
      html()
      await vi.waitFor(async () => { await vi.advanceTimersByTimeAsync(1); expect(html()).toContain("4 signatures") }, { interval: 5 })
      let not: (() => void) | undefined
      gate.mockImplementation((_then, _force, none) => { not = none })
      click(SIGN)
      given.answer = came()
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
    given.answer = came(["garden", await pattern(at)])
    await read()
    person()
    vi.spyOn(Date, "now").mockReturnValue(NOW * 1000)
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(loadPattern("ann", "garden")?.iat).toBe(at + 1)
  })

  it("judges, sends and removes within this browser's lock, taken after the gesture", async () => {
    await start()
    person()
    const request = vi.fn(async (_name: string, _how: object, job: () => Promise<unknown>) => { given.order.push("lock"); const got = await job(); given.order.push("free"); return got })
    vi.stubGlobal("navigator", { ...navigator, locks: { request } })
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect(given.order.slice(0, 6)).toEqual(["gesture 1", "lock", "send meadow", "send garden", "send shop", "free"])
    expect(given.order.slice(-3)).toEqual(["lock", "remove", "free"])
    expect(request.mock.calls.map(([name]) => name)).toEqual(Array(5).fill("cb.sign.ann"))
  })

  it.each([["shop", "Accept tasks from: shop"], ["garden", "Coordinator: garden"]])("a home with an agent of the person's that refuses a setting of its own stops the removal: %s", async (home, what) => {
    given.answer = came(home === "shop" ? ["shop", await follow(NOW - 100)] : ["garden", await pattern(NOW - 100)])
    await read()
    person()
    for (const no of [new TrustRefused("refused", 403, null), new TrustRefused("unavailable", 503, null)]) {
      given.refuse = () => no
      click(given.order.length === 0 ? SIGN : "Try again")
      await vi.waitFor(() => { expect(given.prompts).toBe(1) })
      await idle()
      expect(html()).toContain(`${what}: not signed (`)
    }
    expect(given.order).toEqual(["gesture 1"])
  })

  it("with the person's agents unread every refusal counts, and nothing is removed", async () => {
    given.api.myAgents = async () => null
    given.answer = came(...all(await approvals(NOW - 100)), ["shop", await follow(NOW - 100)])
    await read()
    person()
    given.refuse = (home) => home === "shop" ? new TrustRefused("refused", 403, null) : null
    click(SIGN)
    await vi.waitFor(() => { expect(given.prompts).toBe(2) }, { timeout: 5000 })
    await idle()
    expect(html()).toContain("0 of 2 signed")
    expect(given.order).not.toContain("remove")
  })

  it.each(["Remove only", SIGN])("%s: a key that went meanwhile in another tab closes the dialog and reads the page's list anew", async (label) => {
    await start()
    person()
    if (label === SIGN) afterGesture(4, () => { const send = given.api.trustSend; given.api.trustSend = async (b) => { await send(b); given.keys = { ...given.keys, keys: [given.laptop] } } })
    else given.keys = { ...given.keys, keys: [given.laptop] }
    click(label)
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() }, { timeout: 5000 })
    expect([given.order.includes("remove"), vi.mocked(given.props.reload).mock.calls.length]).toEqual([false, 1])
  })

  it("a key that is gone when the dialog reads reloads the page's list too", async () => {
    given.keys = { ...given.keys, keys: [given.laptop] }
    html()
    await vi.waitFor(() => { expect(given.props.onClose).toHaveBeenCalled() })
    expect(given.props.reload).toHaveBeenCalledTimes(1)
  })

  it("Remove only takes no last key that the dialog did not call the last", async () => {
    await start()
    given.keys = { ...given.keys, keys: [given.phone] }
    click("Remove only")
    await vi.waitFor(() => { expect(html()).toContain("Last passkey") })
    expect(html()).toContain(NOT_AS_SHOWN)
    expect([given.order, vi.mocked(given.props.reload).mock.calls.length]).toEqual([[], 1])
    click("Remove anyway")
    await vi.waitFor(() => { expect(given.order).toEqual(["remove"]) })
  })

  it("the same where the settings could not be read", async () => {
    given.answer = null
    await read()
    given.keys = { ...given.keys, keys: [given.phone] }
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    expect(given.order).toEqual([])
  })

  it("Remove only takes no last key that counts for approvals unsaid either", async () => {
    await start()
    given.keys = { ...given.keys, keys: [given.phone, { ...given.laptop, key_added: "" }] }
    click("Remove only")
    await vi.waitFor(() => { expect(html()).toContain("No other passkey counts for approvals.") })
    expect(given.order).toEqual([])
  })

  it.each(["gone", "unread"])("after the signatures the key stays where the one that signed is %s", async (how) => {
    const tablet = await newKey("Tablet", given.phone)
    await start()
    person()
    let sends = 0
    const send = given.api.trustSend, list = given.api.keysList
    given.api.trustSend = async (b) => {
      await send(b)
      if (++sends < 8) return
      if (how === "gone") given.keys = { ...given.keys, keys: [given.phone, tablet] }
      else given.api.keysList = async () => { throw new Error("down") }
    }
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain(how === "gone" ? NOT_AS_SHOWN : "Not removed: your settings could not be read.") }, { timeout: 5000 })
    expect(given.order).not.toContain("remove")
    given.api.keysList = list
  })

  it("Remove only works where neither the settings nor the list can be read", async () => {
    given.api.keysList = async () => { throw new Error("down") }
    await read()
    click("Remove")
    await vi.waitFor(() => { expect(given.order).toEqual(["remove"]) })
  })

  it("removes nothing where the page was left while the list was read", async () => {
    await start()
    let done: (v: KeysView) => void = () => {}
    given.api.keysList = () => new Promise((r) => { done = r })
    click("Remove only")
    leave()
    done(given.keys)
    await new Promise((r) => { setTimeout(r, 20) })
    expect(given.order).toEqual([])
  })

  /** A new follow by the phone: it would end too. */
  const oneMore = async (rows: Row[]): Promise<TrustOwn> => came(...rows, ["meadow", await pattern(NOW - 5, { home: "meadow" })])

  it("Remove only stops where a setting came that the dialog did not name, and shows it", async () => {
    await read()
    expect(html()).toContain("No setting ends with it.")
    given.answer = await oneMore([])
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain("No coordinator") })
    expect(html()).toContain(NOT_AS_SHOWN)
    expect(given.order).toEqual([])
    click("Remove only")
    await vi.waitFor(() => { expect(given.order).toEqual(["remove"]) })
  })

  it.each(["another setting", "a newer one of a signed kind"])("stops before the removal where %s was signed after the last gesture", async (what) => {
    const rows = await start(), next = what === "another setting" ? await oneMore(rows) : came(...rows, ["garden", await pattern(NOW + 50)])
    person()
    let sends = 0
    const send = given.api.trustSend
    given.api.trustSend = async (b) => { await send(b); if (++sends === 8) given.answer = next }
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) }, { timeout: 4000 })
    expect(given.order).not.toContain("remove")
  })

  it.each([
    ["a setting in doubt", async () => came(["garden", await approvals(NOW - 9)], ["garden", await approvals(NOW - 9, { default: "none" })])],
    ["another value that signing again brings", async () => came(...all(await approvals(NOW - 100, { homes: [] })), ["shop", await approvals(NOW - 100, { homes: [] })], ["meadow", await approvals(NOW - 50, { default: "host", homes: [] }, given.laptop)])],
  ])("Remove only stops at %s that the dialog did not name", async (what, next) => {
    given.answer = what === "a setting in doubt" ? came() : came(...all(await approvals(NOW - 100, { homes: [] })))
    await read()
    given.answer = await next()
    click(what === "a setting in doubt" ? "Remove" : "Remove only")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    expect(given.order).toEqual([])
  })

  it.each(["still reads", "does not say"])("Remove takes no key before the dialog said anything of the settings: the server %s", async (how) => {
    given.answer = { state: "reading", records: [] }
    html()
    await new Promise((r) => { setTimeout(r, 20) })
    expect(html()).toContain("Reading your settings")
    if (how === "does not say") given.answer = null
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain("Not removed: your settings could not be read.") })
    await idle()
    expect(given.order).toEqual([])
  })

  it("Remove during the first reading stops where it finds a setting", async () => {
    let done: (v: TrustOwn) => void = () => {}
    const got = came(...await everything()), own = given.api.trustOwn
    given.api.trustOwn = () => new Promise<TrustOwn>((r) => { done = r })
    html()
    given.api.trustOwn = own
    given.answer = got
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    done(got)
    expect(given.order).toEqual([])
  })

  it.each([
    ["none counts for approvals any more", () => [given.phone, { ...given.laptop, key_added: "" }], "No approvals, even with a new passkey."],
    ["some hosts may not count the one left", () => [given.phone, given.laptop], "Some of your hosts may not count “Laptop” for approvals."],
  ])("with the settings unread Remove only stops at what the key list says anew: %s", async (_what, next, says) => {
    const now = next(), { key_added: _, ...first } = given.laptop
    given.keys = { ...given.keys, keys: [first, given.phone] }
    given.answer = null
    await read()
    expect(words()).toEqual(["Cancel", "Remove"])
    expect(html()).not.toContain(says)
    given.keys = { ...given.keys, keys: now }
    click("Remove")
    await vi.waitFor(() => { expect(html()).toContain(says) })
    expect(html()).toContain(NOT_AS_SHOWN)
    expect(given.order).toEqual([])
  })

  it("sends nothing where the key that signs came to count on fewer hosts than shown", async () => {
    const weak = given.laptop
    await laptopFirst()
    const list = [given.phone, weak]
    await start()
    person()
    afterGesture(1, () => { given.keys = { ...given.keys, keys: list } })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("Changed meanwhile") })
    expect(given.order).toEqual(["gesture 1"])
  })

  it("a removal that failed is judged anew at the next try", async () => {
    const next = await oneMore(await start())
    person()
    vi.mocked(given.props.remove).mockResolvedValueOnce(false)
    click(SIGN)
    await vi.waitFor(() => { expect(given.props.remove).toHaveBeenCalledTimes(1) }, { timeout: 4000 })
    await idle()
    given.answer = next
    click("Try again")
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) })
    expect(given.props.remove).toHaveBeenCalledTimes(1)
  })

  it("settings that can be read no more are said before Remove only takes the key", async () => {
    await start()
    given.answer = null
    click("Remove only")
    await vi.waitFor(() => { expect(html()).toContain("Your settings could not be read") })
    expect(given.order).toEqual([])
    await idle()
    click("Remove")
    await vi.waitFor(() => { expect(given.order).toEqual(["remove"]) })
  })

  it("removes nothing where another tab removed the key that signed while this one waited", async () => {
    await start()
    person()
    const { credentials } = navigator
    const request = async (_name: string, _how: object, job: () => Promise<unknown>) => { if (given.order.filter((o) => o.startsWith("send")).length === 8) given.keys = { ...given.keys, keys: [given.phone] }; return job() }
    vi.stubGlobal("navigator", { credentials, locks: { request } })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain(NOT_AS_SHOWN) }, { timeout: 4000 })
    expect(given.order).not.toContain("remove")
  })

  it("asks for no further passkey once something changed", async () => {
    const next = came(...await start(), ["meadow", await approvals(NOW - 5, { default: "none" })])
    person()
    afterGesture(1, () => { given.answer = next })
    click(SIGN)
    await vi.waitFor(() => { expect(html()).toContain("Changed meanwhile") })
    await idle()
    expect(given.order).toEqual(["gesture 1"])
  })

  it("reads no longer than the limit, and lets the next tab go on, also from a closed dialog", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      const got = readRemoval({ ...given.api, trustOwn: () => new Promise(() => {}) }, "ann", given.phone)
      await vi.advanceTimersByTimeAsync(READ_MS)
      expect(await got).toEqual({ state: "unread", keys: given.keys })
      const none = readRemoval({ ...given.api, keysList: () => new Promise(() => {}) }, "ann", given.phone)
      await vi.advanceTimersByTimeAsync(READ_MS)
      expect(await none).toEqual({ state: "unread", keys: null })
    } finally { vi.useRealTimers() }
  })

  it("a dialog closed while it waited for another tab reads nothing", async () => {
    await start()
    person()
    const reads = vi.fn(given.api.trustOwn), { credentials } = navigator
    given.api.trustOwn = reads
    let go: () => void = () => {}
    const request = async (_name: string, _how: object, job: () => Promise<unknown>) => { await new Promise<void>((r) => { go = r }); return job() }
    vi.stubGlobal("navigator", { credentials, locks: { request } })
    click(SIGN)
    await vi.waitFor(() => { expect(given.prompts).toBe(1) })
    await new Promise((r) => { setTimeout(r, 20) })
    leave()
    go()
    await new Promise((r) => { setTimeout(r, 20) })
    expect([reads.mock.calls.length, given.order]).toEqual([0, ["gesture 1"]])
  })

  it("sends nothing where the dialog was closed while it read anew", async () => {
    await start()
    person()
    const own = given.api.trustOwn
    given.api.trustOwn = async () => { const got = await own(); if (given.prompts > 0) leave(); return got }
    click(SIGN)
    await vi.waitFor(() => { expect(given.prompts).toBe(1) })
    await new Promise((r) => { setTimeout(r, 50) })
    expect(given.order).toEqual(["gesture 1"])
  })

  it("a reading that runs into a click is not shown", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      given.answer = came(...await everything())
      html()
      await vi.waitFor(async () => { await vi.advanceTimersByTimeAsync(1); expect(html()).toContain("4 signatures") }, { interval: 5 })
      let done: (v: TrustOwn) => void = () => {}
      const reads = vi.fn(() => new Promise<TrustOwn>((r) => { done = r }))
      given.api.trustOwn = reads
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
      given.api.trustOwn = () => new Promise<TrustOwn>((r) => { done = r })
      html()
      let not: (() => void) | undefined
      gate.mockImplementation((_then, _force, none) => { not = none })
      click("Remove")
      done(got)
      for (let i = 0; i < 20; i++) await vi.advanceTimersByTimeAsync(1)
      expect(html()).toContain("Reading your settings")
      not?.()
      given.api.trustOwn = async () => got
      await vi.advanceTimersByTimeAsync(2_000)
      await new Promise<void>((r) => { const t = setInterval(() => { clearInterval(t); r() }, 100) }) // the real clock
      expect(html()).toContain("4 signatures")
    } finally { vi.useRealTimers() }
  })
})
