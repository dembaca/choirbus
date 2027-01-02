import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))

vi.mock("../trust/passkey", async (orig) => ({
  ...(await orig<typeof import("../trust/passkey")>()),
  sign: vi.fn(async () => ({ authenticator_data: "AA", client_data_json: "AA", signature: "AA" })),
}))

import { mockApi } from "../api/mock"
import { TrustRefused, type HomesAnswer, type Operator } from "../api/types"
import { loadApprovals, saveApprovals } from "../trust/approvalsStore"
import { loadForeign, saveForeign } from "../trust/foreignStore"
import { sign } from "../trust/passkey"
import { b64u } from "../trust/signedobj"
import { forget, listing, pageGlobals, render, scoped } from "./hookTestHelper"
import { ownFound } from "./ownInTest"
import { RATE_WAIT_MS } from "./rateWait"
import { SignedApprovals } from "./SignedApprovals"
import { useApprovals } from "./useApprovals"
import { useForeign } from "./useForeign"
import { useSettingsSigning } from "./useSettingsSigning"

const NOW = 1_800_000_000
const me = { username: "ann", anchor: "ann", displayName: "Ann", groups: [] } as unknown as Operator
const data = { owned: [{ name: "shop" }, { name: "acme" }], offered: [], member: [], names: {} } as unknown as HomesAnswer
const ENVELOPE = "{\"signed\":1}"
const REFUSED = "Refused: no agent of yours runs there."
const TOO_OLD = "Too old to send again. Renew it."
const STOPPED = "Changed meanwhile: sending stopped."
const NONE_KEPT = "Nothing was sent: this browser keeps no current setting."

type Setting = "approvals" | "foreign"
type Lacks = { old?: string[]; failed?: string[] }
/** What the browser kept: `old` homes run an earlier record, for `failed` ones the last send failed. */
function keep(which: Setting, { old = [], failed = [] }: Lacks, more: object = {}): void {
  const delivery = { iat: NOW, until: NOW + 1000, exp: NOW + 500, envelope: ENVELOPE, took: ["shop"], failed,
    old: Object.fromEntries(old.map((h) => [h, NOW + 900])), ...more }
  if (which === "approvals") saveApprovals("ann", { default: "most", homes: [], ...delivery })
  else saveForeign("ann", { default: "approved", homes: [], ...delivery })
}
const kept = (which: Setting) => which === "approvals" ? loadApprovals("ann") : loadForeign("ann")

/** A console whose homes answer as `says` has it, in turn where there are several; the others take the record. */
function api(says: Record<string, string[]> = {}, holds: string[] = []) {
  const trustSend = vi.fn(async ({ home }: { home: string; envelope: string }) => {
    const no = says[home]?.shift()
    if (no !== undefined) throw new TrustRefused(no, 403, no === "login_stale" ? "/login?fresh=1" : null)
  })
  const records = holds.map((home) => ({ home, envelope: b64u(new TextEncoder().encode(ENVELOPE)) }))
  return { ...mockApi(), ...listing("a2V5"), trustSend, trustOwn: vi.fn(async () => ({ state: "complete" as const, records })) }
}

/** The Manage page: `again` clicks the setting's button, `line` is what stands in its line, `rest` all the others. */
function open(which: Setting, a: ReturnType<typeof api>, waits: string[] = [], more: { mine?: null; unchecked?: boolean } = {}) {
  const page = () => render(() => {
    const at = { own: ownFound, api: a as never, me, data, mine: [], waits, ...more }
    const approvals = useApprovals(at), foreign = useForeign({ ...at, view: null })
    return { approvals, foreign, settings: useSettingsSigning(approvals, foreign) }
  })
  const html = (): string => {
    const p = page()
    return scoped("box", () => renderToStaticMarkup(
      <SignedApprovals a={p.approvals} f={p.foreign} s={p.settings} api={a as never} me={me} data={data} notesInRow />)).replace(/<!-- -->/g, "")
  }
  const LINE = /<div class="approvals-(?:missing|answer)".*?<\/div>/g
  return {
    /** The button as the page drew it: the click may come later. */
    button: () => page()[which].again,
    again: () => { page()[which].again() },
    line: () => (html().match(LINE) ?? []).join("").replace(/<[^>]*>/g, "|").replace(/\|\s*(?=\|)/g, ""),
    links: () => html().match(/<a href="\/login\?fresh=1">/g) ?? [],
    /** The line is drawn as a warning. */
    warns: () => html().includes("approvals-missing"),
    foreign: () => page().foreign,
    rest: () => html().replace(LINE, ""),
  }
}

beforeEach(() => {
  forget()
  vi.useFakeTimers({ now: NOW * 1000 })
  for (const [name, value] of Object.entries(pageGlobals())) vi.stubGlobal(name, value)
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })
const settle = () => vi.advanceTimersByTimeAsync(10)

describe.each([["approvals", "Not updated"], ["foreign", "Accept foreign requests from, not updated"]] as const)(
  "RT-6.52 step 1b \"Send again\" says beside the button what came of the click: %s", (which, what) => {
    it("says nothing before a click", () => {
      keep(which, { old: ["acme"] })
      expect(open(which, api()).line()).toBe(`|${what}: acme|Send again|`)
    })

    it("a home that refuses and where no agent of theirs runs stays listed, with the reason", async () => {
      keep(which, { old: ["acme"] })
      const a = api({ acme: ["refused", "refused"] }), p = open(which, a)
      for (const clicks of [1, 2]) { // every click
        p.again()
        await settle()
        expect(a.trustSend).toHaveBeenCalledTimes(clicks)
        expect(p.line()).toBe(`|${what}: acme|${REFUSED}|Send again|`)
      }
    })

    it("a refusing home that leaves the list says why", async () => {
      keep(which, { failed: ["acme"] })
      const p = open(which, api({ acme: ["refused"] }))
      p.again()
      await settle()
      expect(p.line()).toBe(`|acme refused: no agent of yours runs there.|`)
    })

    it("a refusal names every refusing home where one of them leaves the list", async () => {
      keep(which, { failed: ["acme"], old: ["left"] })
      const p = open(which, api({ acme: ["refused"], left: ["refused"] }))
      p.again()
      await settle()
      expect(p.line()).toBe(`|${what}: left|acme, left refused: no agent of yours runs there.|Send again|`)
    })

    it.each([["no list of their agents came", { mine: null }], ["the list is too old to say anything", { unchecked: true }]] as const)(
      "a refusal claims nothing about their agents where %s", async (_why, more) => {
        keep(which, { old: ["acme"] })
        const p = open(which, api({ acme: ["refused", "refused"] }), [], more)
        p.again()
        await settle()
        expect(p.line()).toBe(`|${what}: acme|Refused.|Send again|`)
        keep(which, { failed: ["acme"] }, { iat: NOW + 1 })
        forget()
        const q = open(which, api({ acme: ["refused"] }), [], more)
        q.again()
        await settle()
        expect(q.line()).toBe("|acme refused.|")
      })

    it("one home takes it and another refuses: the refusal is said", async () => {
      keep(which, { old: ["acme", "left"] })
      const p = open(which, api({ left: ["refused"] }))
      p.again()
      await settle()
      expect(p.line()).toBe(`|${what}: left|${REFUSED}|Send again|`)
    })

    it("a home that takes it leaves the list, and the line says sent", async () => {
      keep(which, { old: ["acme"] })
      const p = open(which, api())
      p.again()
      await settle()
      expect(p.line()).toBe("|Sent.|")
      expect(p.warns()).toBe(false)
    })

    it("a home that holds the record already is skipped, and the line says so", async () => {
      keep(which, { old: ["acme"] })
      const a = api({}, ["acme"]), p = open(which, a)
      p.again()
      await settle()
      expect(a.trustSend).not.toHaveBeenCalled()
      expect(p.line()).toBe("|Already there.|")
    })

    it("a failure stands beside the button, once, with its way out", async () => {
      keep(which, { failed: ["acme"] })
      const p = open(which, api({ acme: ["login_stale"] }), ["acme"])
      p.again()
      await settle()
      expect(p.line()).toContain(`|${what}: acme|Your login is older than 10 minutes`)
      expect(p.line()).toContain("|Sign in again|Send again|")
      expect(p.links()).toHaveLength(1)
      expect(p.rest()).not.toContain("older than 10 minutes")
    })

    it("nothing is sent of a record too old by the click, and the line says so", async () => {
      keep(which, { old: ["acme"] }, which === "approvals" ? { until: NOW + 500 } : {})
      const a = api(), p = open(which, a), click = p.button()
      vi.setSystemTime((NOW + 600) * 1000)
      click()
      await settle()
      expect(a.trustSend).not.toHaveBeenCalled()
      expect(p.line()).toContain(`|${TOO_OLD}|`)
    })

    it("nothing is sent where the browser keeps no record, and the line says so", async () => {
      const a = api(), p = open(which, a)
      p.again()
      await settle()
      expect(a.trustSend).not.toHaveBeenCalled()
      expect(p.line()).toBe(`|${NONE_KEPT}|`)
    })

    it("a setting another tab replaced while the page waited at the limit says so", async () => {
      keep(which, { failed: ["acme"] })
      const p = open(which, api({ acme: ["rate"] }), ["acme"])
      p.again()
      await settle()
      expect(p.line()).toContain("Waiting to send…")
      keep(which, {}, { iat: NOW + 5, envelope: "{\"signed\":2}" })
      await vi.advanceTimersByTimeAsync(RATE_WAIT_MS)
      expect(p.line()).toBe(`|${STOPPED}|`)
      expect(kept(which)?.iat).toBe(NOW + 5)
    })
  })

describe("RT-6.52 step 1b the line of \"Send again\" and a signature from \"Sign all\"", () => {
  const start = (says: Record<string, string[]>) => {
    localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: "a2V5", pub: "cHVi", alg: "ES256", label: "phone" }))
    keep("foreign", { old: ["acme"] })
    return open("foreign", api(says), ["acme"])
  }
  const WHAT = "Accept foreign requests from, not updated"

  it("the signature's wait at the limit is not the line's, and the word of an earlier click goes", async () => {
    const p = start({ acme: ["refused", "rate"] })
    p.again()
    await settle()
    expect(p.line()).toContain("The bus refused it")
    const signed = p.foreign().signLast()
    await settle()
    expect(p.foreign().note?.text).toBe("Waiting to send…")
    expect(p.line()).not.toContain("Waiting")
    await vi.advanceTimersByTimeAsync(RATE_WAIT_MS)
    expect((await signed).problem).toBeNull()
    expect(p.line()).toBe("")
  })

  it("a home the signature did not reach is listed without the word of an earlier click", async () => {
    const p = start({ acme: ["refused", "login_stale"] })
    p.again()
    await settle()
    const signed = p.foreign().signLast()
    await settle()
    expect((await signed).login).toBe("/login?fresh=1")
    expect(p.line()).toBe(`|${WHAT}: acme, shop|Send again|`)
  })

  it("a signature that finds a click's round still going leaves the line to it", async () => {
    const p = start({ acme: ["rate"] })
    p.again()
    await settle()
    expect((await p.foreign().signLast()).saved).toBeNull()
    expect(p.line()).toContain("Waiting to send…")
    await vi.advanceTimersByTimeAsync(RATE_WAIT_MS)
    expect(p.line()).toBe("|Sent.|")
  })
})

describe("RT-6.52 step 1b \"Send again\" of signed approvals older than 7 days", () => {
  it.each([["takes", {}, "|Sent.|"], ["refuses", { acme: ["refused"] }, `|Not updated: acme|${REFUSED}|Send again|`]])(
    "signs the same setting anew, and the line says what came of it: the home %s it", async (_how, says: Record<string, string[]>, line) => {
      localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: "a2V5", pub: "cHVi", alg: "ES256", label: "phone" }))
      keep("approvals", { old: ["acme"] }, { exp: NOW - 1 })
      const a = api(says), p = open("approvals", a)
      p.again()
      await settle()
      expect(sign).toHaveBeenCalled()
      expect(a.trustSend.mock.calls.map(([to]) => to.home)).toEqual(["shop", "acme"])
      expect(p.line()).toBe(line)
    })

  it.each([["takes", {}, "|Sent.|"], ["refuses", { left: ["refused"] }, "|left refused: no agent of yours runs there.|"]])(
    "goes to a listed home that is no target otherwise too: the home %s it", async (_how, says: Record<string, string[]>, line) => {
      localStorage.setItem("cb.trust.key.ann", JSON.stringify({ cred: "a2V5", pub: "cHVi", alg: "ES256", label: "phone" }))
      keep("approvals", { failed: ["left"] }, { exp: NOW - 1 })
      const a = api(says), p = open("approvals", a)
      p.again()
      await settle()
      expect(a.trustSend.mock.calls.map(([to]) => to.home)).toEqual(["shop", "acme", "left"])
      expect(p.line()).toBe(line)
    })
})
