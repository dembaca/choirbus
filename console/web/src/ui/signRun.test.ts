import { describe, expect, it, vi } from "vitest"
import { TrustRefused, type ConsoleApi } from "../api/types"
import { Busy } from "../trust/alone"
import { NO_ANSWER_TEXT, NoAnswer } from "../trust/limit"
import { PasskeyError } from "../trust/passkey"
import { failureText, sender } from "./TrustParts"
import { failed, footOf, RunStopped, SentStopping, signRows, StaleLogin, startOf, titleOf, UnsureStopping, type SignItem, type SignRun } from "./signRun"

const UNTIL = 1_807_776_000
const cancelled = (): DOMException => new DOMException("no", "NotAllowedError")

/** A clock on which each gesture takes `ms`. */
function clockOf(ms: number): () => number {
  let now = 0
  return () => (now += ms)
}

type Answer = "ok" | Error | DOMException
const item = (id: string, answers: Answer[]): SignItem & { sign: ReturnType<typeof vi.fn> } => ({
  id, seen: id, what: "Accept tasks from", lines: [{ home: id, text: "Coordinator" }], on: false, until: null,
  sign: vi.fn(async () => {
    const next = answers.shift() ?? "ok"
    if (next !== "ok") throw next
    return UNTIL
  }),
})

/** Runs the dialog from a click (`byClick` false: after the pop-up it opened); the last state, and every one that
 * was shown. */
async function click(from: SignRun, ms = 5000, byClick = true) {
  const seen: SignRun[] = []
  await signRows(from, (run) => { seen.push(run); return true }, { byClick, clock: clockOf(ms) })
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

  it("ends at a row that stops the run, and asks for none after it (#1768)", async () => {
    const rows = [item("a", []), item("b", [new RunStopped("changed")]), item("c", [])]
    const { run } = await click(startOf(rows))
    expect([states(run), run.rows[1].why, rows[2].sign.mock.calls.length]).toEqual([["ok", "refused", "open"], "changed", 0])
  })

  it.each([
    ["no answer in time", new NoAnswer(NO_ANSWER_TEXT)],
    ["another tab that still sends", new Busy()],
    ["the console's limit", new TrustRefused("rate", 429)],
  ])("stops the run at the row where %s struck, the row open with its text (#1910)", async (_what, stop) => {
    const rows = [item("a", []), item("b", [stop]), item("c", [])]
    const { run } = await click(startOf(rows))
    // the row keeps its place and its words: the next click asks it, not the one after it
    expect([states(run), run.rows[1].why, rows[2].sign.mock.calls.length]).toEqual([["ok", "open", "open"], failureText(stop), 0])
    expect(footOf(run)).toEqual({ kind: "paused", count: "2 of 3" })
    expect(states((await click(run)).run)).toEqual(["ok", "ok", "ok"])
  })

  it("keeps a row open with its text where nothing went out and the fate is unknown (#1910)", async () => {
    const rows = [item("a", []), item("b", [new UnsureStopping(NO_ANSWER_TEXT)]), item("c", [])]
    const { run } = await click(startOf(rows))
    expect([states(run), run.rows[1].why, rows[2].sign.mock.calls.length]).toEqual([["ok", "open", "open"], NO_ANSWER_TEXT, 0])
    // a plain RunStopped is still a refusal: the removal dialog's "changed meanwhile" case
    const changed = (await click(startOf([item("a", []), item("b", [new RunStopped("changed")])]))).run
    expect([states(changed), changed.rows[1].why]).toEqual([["ok", "refused"], "changed"])
  })

  it("keeps a row signed where its record went to some homes, and asks for no next gesture (#1910)", async () => {
    const rows = [item("a", []), item("b", [new SentStopping(UNTIL, NO_ANSWER_TEXT)]), item("c", [])]
    const { run } = await click(startOf(rows))
    expect([states(run), run.rows[1].why, run.rows[1].item.until, rows[2].sign.mock.calls.length])
      .toEqual([["ok", "ok", "open"], NO_ANSWER_TEXT, UNTIL, 0])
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

  it("waits for a click too where the browser refuses the first gesture after the fresh login's pop-up", async () => {
    const rows = [item("a", []), item("b", [new StaleLogin(), cancelled()]), item("c", [])]
    const old = (await click(startOf(rows))).run
    const refused = (await click(old, 5, false)).run
    expect([states(refused), footOf(refused)]).toEqual([["ok", "open", "open"], { kind: "paused", count: "2 of 3" }])
    expect(footOf((await click(refused, 5)).run)).toEqual({ kind: "done" })
    // one the person was asked for and cancelled is theirs
    const asked = [item("a", [cancelled()])]
    expect(states((await click(startOf(asked), 5000, false)).run)).toEqual(["cancelled"])
  })

  it("stops at the row the login is too old for, and what was signed stays signed", async () => {
    const rows = [item("a", []), item("b", [new StaleLogin()]), item("c", [])]
    const { run } = await click(startOf(rows))
    expect(states(run)).toEqual(["ok", "open", "open"])
    expect([run.stale, footOf(run)]).toEqual([true, { kind: "login", count: "2 of 3" }])
    expect(rows[2].sign).not.toHaveBeenCalled()
  })

  it("starts no further gesture after Later", async () => {
    const rows = [item("a", []), item("b", [])]
    let open = true
    rows[0].sign.mockImplementation(async () => { open = false; return UNTIL })
    await signRows(startOf(rows), () => open)
    expect(rows[1].sign).not.toHaveBeenCalled()
  })

  it("reads each row anew before its gesture: one gone leaves the list, a changed one waits for a click of its own", async () => {
    const rows = [item("a", []), item("b", []), item("c", [])]
    const b2 = { ...item("b", []), seen: "b2" }
    const now = (i: SignItem) => ({ a: null, b: b2, c: rows[2] })[i.id] ?? null
    const seen: SignRun[] = []
    const show = (run: SignRun) => { seen.push(run); return true }
    await signRows(startOf(rows), show, { now })
    const changed = seen[seen.length - 1]
    expect(changed.rows.map((r) => [r.item.seen, r.state, r.changed])).toEqual([["b2", "open", true], ["c", "open", undefined]])
    expect([rows[0].sign, rows[1].sign, b2.sign, rows[2].sign].map((s) => s.mock.calls.length)).toEqual([0, 0, 0, 0])
    await signRows(changed, show, { now })
    expect(seen[seen.length - 1].rows.map((r) => [r.item.seen, r.state, r.changed])).toEqual([["b2", "ok", undefined], ["c", "ok", undefined]])
  })

  it("ends at every click, also where a row changes each time or its gesture never gets to send", async () => {
    let n = 0
    const show = vi.fn((_: SignRun) => true)
    const a = item("a", [])
    await signRows(startOf([a]), show, { now: (i) => ({ ...i, seen: String(n++) }) })
    expect([show.mock.calls.length, a.sign.mock.calls.length]).toEqual([1, 0])
    a.sign.mockImplementation(async (check: () => void) => { check(); return UNTIL })
    let calls = 0 // another record only at the check, the row's again after it
    await signRows(startOf([a]), show, { now: (i) => ({ ...i, seen: ++calls === 2 ? "x" : i.seen }) })
    expect(a.sign).toHaveBeenCalledTimes(1)
    expect(states(show.mock.calls[show.mock.calls.length - 1][0])).toEqual(["open"])
  })

  it("reads a failure as what it is", () => {
    const asked = { byClick: false, ms: 5000 }
    expect(failed(cancelled(), asked)).toEqual({ state: "cancelled" })
    expect(failed(new DOMException("x", "AbortError"), asked).state).toBe("cancelled")
    expect(failed(new PasskeyError("cancelled", "no gesture was made"), asked).state).toBe("cancelled")
    expect(failed(new PasskeyError("unsupported", "this browser has no passkeys"), asked)).toEqual({ state: "refused", why: "this browser has no passkeys" })
    expect(failed(new TrustRefused("login_stale", 403, "/login?fresh=1"), asked)).toEqual({ state: "open", stale: true })
  })

  it("counts one setting as one", () => {
    expect(titleOf(startOf([item("a", [])]))).toBe("Sign 1 setting")
  })
})

describe("#1883: a signed send is not resent by the retry", () => {
  it("a signed send answered with a 429 is sent exactly once by sender", async () => {
    const send = vi.fn().mockRejectedValue(new TrustRefused("rate", 429))
    const sent = sender({ trustSend: send } as unknown as ConsoleApi)
    await expect(sent("dev", new Uint8Array([7]))).rejects.toBeInstanceOf(TrustRefused)
    expect(send).toHaveBeenCalledTimes(1)
  })
})
