// Signing the settings that went out without a signature, one passkey gesture each, in one dialog (RT-6.64 step 8).
// The dialog's states and the run through its rows, without React and without the browser's passkey.
import { TrustRefused } from "../api/types"
import { Busy } from "../trust/alone"
import { NoAnswer } from "../trust/limit"
import { PasskeyError } from "../trust/passkey"
import { failureText } from "./TrustParts"

/** A setting without a signature: what it says, whether it holds now and until when, and the one gesture over it. */
export interface SignItem {
  id: string
  what: string
  /** What is signed, home by home; `more`: further texts of the same home. */
  lines: { home: string; text: string; more?: string[] }[]
  on: boolean
  until: number | null
  /** The record behind the row: another word, another record or another content. */
  seen: string
  /** Signs and sends it; answers the new end. It throws what stopped it. `check` is for the moment between the
   * gesture and the sending: it throws where the setting is not the row's any more. */
  sign: (check: () => void) => Promise<number>
}

export type RowState = "open" | "now" | "ok" | "cancelled" | "refused"
/** `changed`: the row was read anew since the person last clicked. */
export interface SignRow { item: SignItem; state: RowState; why?: string; changed?: true }

/** `at`: the row of the last gesture. `stale`: the login was too old for it; a fresh one goes on there. */
export interface SignRun { rows: SignRow[]; at: number; stale: boolean }

/** The login ran out before or during a gesture's send. */
export class StaleLogin extends Error {
  constructor() {
    super("the login is older than 10 minutes")
    this.name = "StaleLogin"
  }
}

/** Ends the run at its row: the rows after it are not asked for. */
export class RunStopped extends Error {}

/** Ends the run although the row's record went out (#1910): some home took it, one or more may have it, so the row
 * stays signed and no next gesture starts by itself. The homes that lack it stand in the box with "Send again". */
export class SentStopping extends RunStopped {
  constructor(readonly until: number, readonly why: string) {
    super(why)
  }
}

/** Ends the run where nothing went out and nobody knows whether anything will (#1910): no answer in time, the
 * console's limit. The row stays open with its text, so the next click asks it again. */
export class UnsureStopping extends RunStopped {
  constructor(readonly why: string) {
    super(why)
  }
}

/** Whether this ends the run where it struck, the row keeping its text (#1910): no answer in time (the record may
 * have arrived), another tab that still sends, the console's limit. A plain refusal does not: RT-6.64 step 8 goes on
 * after it. */
export const stops = (e: unknown): boolean =>
  e instanceof NoAnswer || e instanceof Busy || (e instanceof TrustRefused && e.state === "rate")

/** The setting was changed, stopped or signed elsewhere while its gesture was made: nothing was sent. */
class SettingChanged extends Error {}

export const startOf = (items: readonly SignItem[]): SignRun =>
  ({ rows: items.map((item) => ({ item, state: "open" })), at: 0, stale: false })

/** Below this a browser that refuses a gesture nobody clicked for never asked the person. */
const ASKED_MS = 1000

/** What stands where the browser wants a new click for the passkey, after the fresh login's pop-up. */
export const CLICK_AGAIN = "Signed in. Click again."

/** What a failed gesture outside the dialog says (#1812: the follow, the mandate, the coordinator switch): a
 * browser that refuses a gesture nobody clicked for, after the pop-up, asked the person nothing — that is no
 * "The gesture was cancelled." */
export const gestureText = (e: unknown, { byClick, ms }: Tried): string =>
  isCancelled(e) && !byClick && ms < ASKED_MS ? CLICK_AGAIN : failureText(e)

/** Whether a gesture was cancelled: the browser's NotAllowed or Abort, or the passkey call's own "cancelled"
 * (no credential came back). */
export function isCancelled(e: unknown): boolean {
  if (e instanceof PasskeyError) return e.rule === "cancelled"
  return e instanceof DOMException && ["NotAllowedError", "AbortError"].includes(e.name)
}

/** `byClick`: the gesture started within a click, not after another one or after the fresh login's pop-up. */
export interface Tried { byClick: boolean; ms: number }

/** What a failed gesture makes of its row. A browser that wants a click refuses at once, with the same error as a
 * person who cancels: the row then stays as it was, and the dialog waits for "Continue". */
export function failed(e: unknown, { byClick, ms }: Tried): { state: RowState; why?: string; stale?: boolean } {
  if (e instanceof StaleLogin) return { state: "open", stale: true }
  if (e instanceof TrustRefused && e.state === "login_stale") return { state: "open", stale: true }
  if (!isCancelled(e)) return { state: "refused", why: failureText(e) }
  const unasked = !byClick && ms < ASKED_MS
  return { state: unasked ? "open" : "cancelled" }
}

const withRow = (run: SignRun, at: number, row: SignRow): SignRun =>
  ({ rows: run.rows.map((r, i) => i === at ? row : r), at, stale: false })

const nextOpen = (run: SignRun): number => run.rows.findIndex((r) => r.state === "open")

/** "Try again": the rows that did not work are open anew. */
const reopened = (run: SignRun): SignRun => nextOpen(run) >= 0 ? run
  : { ...run, rows: run.rows.map((r) => r.state === "ok" ? r : { item: r.item, state: "open" }) }

/** A row's setting as the browser holds it now; null where it is not to be signed any more. */
type Now = (item: SignItem) => SignItem | null
/** Takes the dialog's next state; answers whether it is still open. */
type Show = (run: SignRun) => boolean
interface Trying { byClick: boolean; clock: () => number; now: Now }

/** The row `at` read anew. One that is not to be signed any more leaves the list; a changed one shows its new content
 * and is open: it is signed only at a click of its own. */
function reread(run: SignRun, at: number, now: Now): { run: SignRun; how: "same" | "changed" | "gone" } {
  const row = run.rows[at]
  const item = now(row.item)
  if (item === null) return { run: { ...run, rows: run.rows.filter((r) => r !== row) }, how: "gone" }
  if (item.seen === row.item.seen) return { run, how: "same" }
  return { run: withRow(run, at, { item, state: "open", changed: true }), how: "changed" }
}

/** The next open row, read anew; the rows that are not to be signed any more leave the list on the way. `at` -1: none
 * is to be signed at this click. */
function nextRow(from: SignRun, now: Now, show: Show): { run: SignRun; at: number } {
  let run = from
  for (let at = nextOpen(run); at >= 0; at = nextOpen(run)) {
    const read = reread(run, at, now)
    run = read.run
    if (read.how !== "same") show(run)
    if (read.how !== "gone") return { run, at: read.how === "same" ? at : -1 }
  }
  return { run, at: -1 }
}

/** One gesture over the row `at`. `on`: the next one starts by itself, after a signature, a refusal (but `RunStopped`)
 * or a row that left the list; never after one that was cancelled, that the browser wants a click for, or that the login was too old
 * for. */
async function signRow(run: SignRun, at: number, { byClick, clock, now }: Trying): Promise<{ run: SignRun; on: boolean }> {
  const { item } = run.rows[at]
  const check = (): void => { if (now(item)?.seen !== item.seen) throw new SettingChanged() }
  const began = clock()
  try {
    const until = await item.sign(check)
    return { run: withRow(run, at, { item: { ...item, on: true, until }, state: "ok" }), on: true }
  } catch (e: unknown) {
    if (e instanceof SettingChanged) {
      const read = reread(withRow(run, at, { item, state: "open" }), at, now)
      return { run: read.run, on: read.how === "gone" }
    }
    if (e instanceof SentStopping) {
      return { run: withRow(run, at, { item: { ...item, on: true, until: e.until }, state: "ok", why: e.why }), on: false }
    }
    // #1910: the row stays open with its text, so `nextOpen` finds it first and the next click asks it again
    if (e instanceof UnsureStopping) return { run: withRow(run, at, { item, state: "open", why: e.why }), on: false }
    if (stops(e)) return { run: withRow(run, at, { item, state: "open", why: failureText(e) }), on: false }
    const { stale = false, ...row } = failed(e, { byClick, ms: clock() - began })
    return { run: { ...withRow(run, at, { item, ...row }), stale }, on: row.state === "refused" && !(e instanceof RunStopped) }
  }
}

/** From a click: signs the open rows one after another, each at most once, so it always ends. `show` gets every
 * state and answers whether the dialog is still open. Each row is read anew right before its gesture (`now`). The
 * first gesture starts within the click, or, with `byClick` false, after the pop-up of a fresh login the click
 * opened. */
export async function signRows(from: SignRun, show: Show,
                               { byClick = true, clock = Date.now, now = (item) => item }: Partial<Trying> = {}): Promise<void> {
  let next = nextRow(reopened({ ...from, stale: false }), now, show)
  let clicked = byClick
  while (next.at >= 0) {
    const { run, at } = next
    const waiting = withRow(run, at, { item: run.rows[at].item, state: "now" })
    show(waiting)
    const done = await signRow(waiting, at, { byClick: clicked, clock, now })
    if (!show(done.run) || !done.on) return
    clicked = false
    next = nextRow(done.run, now, show)
  }
}

export type Foot =
  | { kind: "start"; touches: number }
  | { kind: "waiting" | "paused" | "login" | "again"; count: string }
  | { kind: "done" }

/** What the dialog's last line says and offers. */
export function footOf(run: SignRun): Foot {
  const states = run.rows.map((r) => r.state)
  const place = `${run.at + 1} of ${states.length}`
  if (states.includes("now")) return { kind: "waiting", count: place }
  if (run.stale) return { kind: "login", count: place }
  if (states.every((s) => s === "ok")) return { kind: "done" }
  if (states.every((s) => s === "open")) return { kind: "start", touches: states.length }
  if (states.includes("open")) return { kind: "paused", count: place }
  return { kind: "again", count: `${states.filter((s) => s === "ok").length} of ${states.length} signed` }
}

export function titleOf(run: SignRun): string {
  const what = `${run.rows.length} ${run.rows.length === 1 ? "setting" : "settings"}`
  return footOf(run).kind === "done" ? `${what} signed` : `Sign ${what}`
}
