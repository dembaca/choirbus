import { describe, expect, it, vi } from "vitest"
import { TrustRefused } from "../api/types"
import { PasskeyError } from "../trust/passkey"
import { failed, footOf, signRows, StaleLogin, startOf, titleOf, type SignItem, type SignRun } from "./signRun"

const UNTIL = 1_807_776_000
const cancelled = (): DOMException => new DOMException("no", "NotAllowedError")

/** A clock on which each gesture takes `ms`. */
function clockOf(ms: number): () => number {
  let now = 0
  return () => (now += ms)
}

type Answer = "ok" | Error | DOMException
const item = (id: string, answers: Answer[]): SignItem & { sign: ReturnType<typeof vi.fn> } => ({
  id, what: "Accept tasks from", lines: [{ home: id, text: "Coordinator" }], on: false, until: null,
  sign: vi.fn(async () => {
    const next = answers.shift() ?? "ok"
    if (next !== "ok") throw next
    return UNTIL
  }),
})

/** Runs the dialog from a click; the last state, and every one that was shown. */
async function click(from: SignRun, ms = 5000, open: () => boolean = () => true) {
  const seen: SignRun[] = []
  await signRows(from, (run) => { seen.push(run); return open() }, clockOf(ms))
  return { run: seen[seen.length - 1], seen }
}
const states = (run: SignRun): string[] => run.rows.map((r) => r.state)

describe("RT-6.64 step 8: signing the settings one after another", () => {
  it("goes on by itself after each signature and shows each new end", async () => {
    const rows = [item("a", []), item("b", []), item("c", [])]
    const start = startOf(rows)
    expect([titleOf(start), footOf(start)]).toEqual(["Sign 3 settings", { kind: "start", touches: 3 }])
    const { run, seen } = await click(start)
    expect(seen.map(states)).toEqual([
      ["now", "open", "open"], ["ok", "open", "open"], ["ok", "now", "open"], ["ok", "ok", "open"],
      ["ok", "ok", "now"], ["ok", "ok", "ok"],
    ])
    expect(footOf(seen[2])).toEqual({ kind: "waiting", count: "2 of 3" })
    expect([titleOf(run), footOf(run)]).toEqual(["3 settings signed", { kind: "done" }])
    expect(run.rows.map((r) => [r.item.on, r.item.until])).toEqual([[true, UNTIL], [true, UNTIL], [true, UNTIL]])
  })

  it("starts the first gesture within the click", () => {
    const first = item("a", [])
    void signRows(startOf([first]), () => true)
    expect(first.sign).toHaveBeenCalledTimes(1)
  })

  it("stops after a cancelled one, leaves the others, and repeats it alone at the end", async () => {
    const rows = [item("a", []), item("b", [cancelled()]), item("c", [])]
    const stopped = (await click(startOf(rows))).run
    expect([states(stopped), footOf(stopped)]).toEqual([["ok", "cancelled", "open"], { kind: "paused", count: "2 of 3" }])
    expect(rows[2].sign).not.toHaveBeenCalled()
    const rest = (await click(stopped)).run
    expect([states(rest), footOf(rest)]).toEqual([["ok", "cancelled", "ok"], { kind: "again", count: "2 of 3 signed" }])
    const done = (await click(rest)).run
    expect(footOf(done)).toEqual({ kind: "done" })
    expect(rows.map((r) => r.sign.mock.calls.length)).toEqual([1, 2, 1])
  })

  it("goes on after a refused one, keeps its reason, and repeats it alone", async () => {
    const rows = [item("a", []), item("b", [new TrustRefused("refused", 403)]), item("c", [])]
    const { run } = await click(startOf(rows))
    expect([states(run), footOf(run)]).toEqual([["ok", "refused", "ok"], { kind: "again", count: "2 of 3 signed" }])
    expect(run.rows[1].why).toContain("no agent of yours runs there")
    expect(states((await click(run)).run)).toEqual(["ok", "ok", "ok"])
    expect(rows.map((r) => r.sign.mock.calls.length)).toEqual([1, 2, 1])
  })

  it("waits for Continue where the browser refuses a gesture nobody clicked for, and never tries again by itself", async () => {
    const rows = [item("a", []), item("b", [cancelled(), cancelled()]), item("c", [])]
    const stopped = (await click(startOf(rows), 5)).run
    expect([states(stopped), footOf(stopped)]).toEqual([["ok", "open", "open"], { kind: "paused", count: "2 of 3" }])
    expect(rows[1].sign).toHaveBeenCalledTimes(1)
    // the same quick answer to a click is the person's own
    expect(states((await click(stopped, 5)).run)).toEqual(["ok", "cancelled", "open"])
    expect(rows[1].sign).toHaveBeenCalledTimes(2)
  })

  it("asks each row at most once in a run, however often it is refused", async () => {
    const rows = ["a", "b", "c"].map((id) => item(id, Array.from({ length: 9 }, () => new Error("down"))))
    expect(footOf((await click(startOf(rows))).run)).toEqual({ kind: "again", count: "0 of 3 signed" })
    expect(rows.map((r) => r.sign.mock.calls.length)).toEqual([1, 1, 1])
  })

  it("offers Log in again once the login is too old, and what was signed stays signed", async () => {
    const rows = [item("a", []), item("b", [new StaleLogin("/login?fresh=1")]), item("c", [])]
    const { run } = await click(startOf(rows))
    expect(states(run)).toEqual(["ok", "open", "open"])
    expect([run.login, footOf(run)]).toEqual(["/login?fresh=1", { kind: "login", count: "2 of 3" }])
    expect(rows[2].sign).not.toHaveBeenCalled()
  })

  it("starts no further gesture after Later", async () => {
    const rows = [item("a", []), item("b", [])]
    let open = true
    rows[0].sign.mockImplementation(async () => { open = false; return UNTIL })
    await click(startOf(rows), 5000, () => open)
    expect(rows[1].sign).not.toHaveBeenCalled()
  })

  it("reads a failure as what it is", () => {
    const asked = { byClick: false, ms: 5000 }
    expect(failed(cancelled(), asked)).toEqual({ state: "cancelled" })
    expect(failed(new DOMException("x", "AbortError"), asked).state).toBe("cancelled")
    expect(failed(new PasskeyError("cancelled", "no gesture was made"), asked).state).toBe("cancelled")
    expect(failed(new PasskeyError("unsupported", "this browser has no passkeys"), asked)).toEqual({ state: "refused", why: "this browser has no passkeys" })
    expect(failed(new TrustRefused("login_stale", 403, "/login?fresh=1"), asked)).toEqual({ state: "open", login: "/login?fresh=1" })
  })

  it("counts one setting as one", () => {
    expect(titleOf(startOf([item("a", [])]))).toBe("Sign 1 setting")
  })
})
