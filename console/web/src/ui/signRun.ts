// Signing the settings that went out without a signature, one passkey gesture each, in one dialog (RT-6.64 step 8).
// The dialog's states and the run through its rows, without React and without the browser's passkey.
import { TrustRefused } from "../api/types"
import { PasskeyError } from "../trust/passkey"
import { failureText } from "./TrustParts"

/** A setting without a signature: what it says, whether it holds now and until when, and the one gesture over it. */
export interface SignItem {
  id: string
  what: string
  lines: { home: string; text: string }[]
  on: boolean
  until: number | null
  /** Signs and sends it; answers the new end. It throws what stopped it. */
  sign: () => Promise<number>
}

export type RowState = "open" | "now" | "ok" | "cancelled" | "refused"
export interface SignRow { item: SignItem; state: RowState; why?: string }

/** `at`: the row of the last gesture. `stale`: the login was too old for it; a fresh one goes on there. */
export interface SignRun { rows: SignRow[]; at: number; stale: boolean }

/** The login ran out before or during a gesture's send. */
export class StaleLogin extends Error {
  constructor() {
    super("the login is older than 10 minutes")
    this.name = "StaleLogin"
  }
}

export const startOf = (items: readonly SignItem[]): SignRun =>
  ({ rows: items.map((item) => ({ item, state: "open" })), at: 0, stale: false })

/** Below this a browser that refuses a gesture nobody clicked for never asked the person. */
const ASKED_MS = 1000

function isCancelled(e: unknown): boolean {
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

const withRow = (run: SignRun, at: number, row: Omit<SignRow, "item">, stale = false): SignRun =>
  ({ rows: run.rows.map((r, i) => i === at ? { item: r.item, ...row } : r), at, stale })

const nextOpen = (run: SignRun): number => run.rows.findIndex((r) => r.state === "open")

/** "Try again": the rows that did not work are open anew. */
const reopened = (run: SignRun): SignRun => nextOpen(run) >= 0 ? run
  : { ...run, rows: run.rows.map((r) => r.state === "ok" ? r : { item: r.item, state: "open" }) }

/** One gesture over the row `at`. */
async function signRow(run: SignRun, at: number, tried: { byClick: boolean; clock: () => number }): Promise<SignRun> {
  const began = tried.clock()
  try {
    const until = await run.rows[at].item.sign()
    const signed = withRow(run, at, { state: "ok" })
    return { ...signed, rows: signed.rows.map((r, i) => i === at ? { ...r, item: { ...r.item, on: true, until } } : r) }
  } catch (e: unknown) {
    const { stale, ...row } = failed(e, { byClick: tried.byClick, ms: tried.clock() - began })
    return withRow(run, at, row, stale)
  }
}

/** Whether the next gesture starts by itself: after a signature or a refusal, never after one that was cancelled,
 * that the browser wants a click for, or that the login was too old for. */
const goesOn = (run: SignRun): boolean => ["ok", "refused"].includes(run.rows[run.at].state)

/** From a click: signs the open rows one after another, each at most once, so it always ends. `show` gets every
 * state and answers whether the dialog is still open. The first gesture starts within the click, or, with `byClick`
 * false, after the pop-up of a fresh login the click opened. */
export async function signRows(from: SignRun, show: (run: SignRun) => boolean,
                               { byClick = true, clock = Date.now }: { byClick?: boolean; clock?: () => number } = {}): Promise<void> {
  let run = reopened({ ...from, stale: false })
  let clicked = byClick
  for (let at = nextOpen(run); at >= 0; at = nextOpen(run)) {
    run = withRow(run, at, { state: "now" })
    show(run)
    run = await signRow(run, at, { byClick: clicked, clock })
    const open = show(run)
    if (!open || !goesOn(run)) return
    clicked = false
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
