import { useState } from "react"
import { changedForeignHomes } from "./foreignState"
import type { Approvals } from "./useApprovals"
import type { Foreign } from "./useForeign"

export type Step = "approvals" | "foreign"

/** What each question was opened over: the settings as the page showed them (`basisOf`, standing.ts). */
export type Seen = Record<Step, string>
/** The gestures still to come: which record each signs, and what the first question was opened over. */
export interface Flow { steps: Step[]; at: number; wanted: "picked" | "renew"; seen: Seen }

const stepsOf = (approvals: boolean, foreign: boolean): Step[] =>
  [...(approvals ? ["approvals" as const] : []), ...(foreign ? ["foreign" as const] : [])]

/** What "Sign" signs. A person who never had a passkey can send their foreign requests and nothing else (RT-6.64):
 * those go alone, and picked approvals stay picked. */
const pickedSteps = (a: Approvals, f: Foreign): Step[] => f.unsigned && f.pending ? ["foreign"] : stepsOf(a.pending, f.pending)

/** The first of the open homes with a change of its own, while neither default changed: its forms hold "Sign"
 * and "Discard". null: the box does. */
export function pairOf(a: Approvals, f: Foreign, open: readonly (string | null)[]): string | null {
  if (!(a.pending || f.pending) || a.draft.def !== a.base.def || f.draft.def !== f.base.def) return null
  const foreign = changedForeignHomes(f.base, f.draft)
  return open.find((h): h is string => h !== null && (a.pairAt(h) === h || foreign.includes(h))) ?? null
}

/** The foreign record alone, with nobody to show and nothing to lose: no question before its gesture. */
const signsAtClick = (steps: Step[], wanted: Flow["wanted"], quiet?: (wanted: Flow["wanted"]) => boolean): boolean =>
  steps.length === 1 && steps[0] === "foreign" && quiet?.(wanted) === true

/** What the approvals' own gesture signs: a pick that turns signing off was asked about already. */
const approvalsWanted = (a: Approvals, wanted: Flow["wanted"]): "renew" | "off" | "picked" =>
  wanted === "picked" && a.asks ? "off" : wanted

/** Whether the setting is still the one a question was opened over, and may be signed. */
const holds = (step: Step, seen: Seen, a: Approvals, f: Foreign): boolean => {
  const s = step === "foreign" ? f : a
  return !s.locked && s.basis === seen[step]
}

/** One "Sign", "Discard" and "Renew" over the two records (ADR-045 point 2, "two records, two gestures"). Signed
 * approvals alone go their own way, as before. With foreign requests among them the page asks before each
 * gesture and shows who will be approved; a gesture that fails leaves the ones before it signed. A question whose
 * setting changes or locks meanwhile closes: the page shows the present state. */
export function useSettingsSigning(a: Approvals, f: Foreign, quiet?: (wanted: Flow["wanted"]) => boolean) {
  const [opened, setFlow] = useState<Flow | null>(null)
  // a gesture that runs changes the setting itself, and checks it itself
  const flow = opened !== null && (a.busy || f.busy || holds(opened.steps[opened.at], opened.seen, a, f)) ? opened : null
  if (opened !== flow) setFlow(null)
  // what goes on after "Turn signing off?"
  const [asked, setAsked] = useState<{ wanted: Flow["wanted"]; seen: Seen } | null>(null)
  const asksOff = asked !== null && holds("approvals", asked.seen, a, f) ? asked.wanted : null
  if (asked !== null && asksOff === null) setAsked(null)
  const ask = (wanted: Flow["wanted"]): void => { setAsked({ wanted, seen: { approvals: a.basis, foreign: f.basis } }) }
  const open = (wanted: Flow["wanted"], steps: Step[]): void => {
    // the foreign record alone, with nobody to show and nothing to lose: the click is the gesture (#1594)
    if (signsAtClick(steps, wanted, quiet)) { void f.sign(wanted); return }
    setFlow({ steps, at: 0, wanted, seen: { approvals: a.reload(), foreign: f.reload() } })
  }
  const picked = (): void => { open("picked", pickedSteps(a, f)) }
  /** Signed approvals alone go without a question while they still run: nothing changes then. */
  const renewed = (): void => {
    if (!f.renewable && a.ended === null) { a.renew(); return }
    open("renew", stepsOf(a.renewable, f.renewable))
  }
  const next = (was: Flow): void => { setFlow(was.at + 1 < was.steps.length ? { ...was, at: was.at + 1 } : null) }
  /** The click that starts one gesture: nothing is awaited before it. */
  const gesture = (): void => {
    if (flow === null) return
    const step = flow.steps[flow.at]
    const done = step === "foreign" ? f.sign(flow.wanted) : a.go(approvalsWanted(a, flow.wanted))
    void done.then((signed) => { if (signed) next(flow); else setFlow(null) })
  }
  const pending = a.pending || f.pending
  return {
    pending, flow, asksOff: asksOff !== null, gesture,
    busy: a.busy || f.busy,
    unsigned: f.unsigned && f.pending,
    renewable: !pending && (a.renewable || f.renewable),
    pairAt: (row: string | null) => pairOf(a, f, [row, a.editing]),
    sign: (): void => {
      if (!f.pending) { a.sign(); return }
      const asks = a.asks && pickedSteps(a, f).includes("approvals")
      if (asks) ask("picked")
      else picked()
    },
    renew: (): void => { if (a.renewable && a.renewsOff) ask("renew"); else renewed() },
    discard: (): void => { a.discard(); f.discard() },
    cancel: (): void => { setFlow(null); setAsked(null) },
    confirmOff: (): void => { setAsked(null); if (asksOff === "renew") renewed(); else picked() },
  }
}

/** What useHomeSettings adds (#1812, `signGate`): `noRight` with `why` where a picked home, or every home of
 * the person's own agents, may not be written — the "Sign" of what is picked stays off, in the box as in the
 * row; `boxOff`, its tooltip, where none of her agents' homes may be written at all — "Renew" and the "Sign"
 * of what waits for a signature stay off too. Each is set only then. */
export type SettingsSigning = ReturnType<typeof useSettingsSigning> & { noRight?: boolean; why?: string; boxOff?: string }
