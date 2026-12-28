import { useCallback, useEffect, useState } from "react"
import type { ConsoleApi, HomesAnswer, KeysView, MyAgent, Operator } from "../api/types"
import { loadApprovals, type SavedApprovals } from "../trust/approvalsStore"
import type { ApprovalLevel } from "../trust/signedobj"
import { goneHomes, sendAgain, signApprovals, stillLacking, targetsFor, type Gone, type SignResult } from "./approvalsSign"
import { boxState, holding, newerElsewhere, NO_PICKS, pairHome, statedNumber, type Picks, type Setting } from "./approvalsState"
import { followSignerOf } from "./TrustFollow"
import { useWaiting, type Waiting } from "./rateWait"
import { failureText, loadKey } from "./TrustParts"
import { loginOld, thenFresh } from "./freshLogin"

export interface ApprovalsIn {
  api: ConsoleApi; me: Operator; data: HomesAnswer | null
  /** The person's own agents signed in now (`GET /v1/my-agents`): their homes must take the record, and what
   * they state shows in the rows. Undefined until it was read, null where the service has no such list. */
  mine?: readonly MyAgent[] | null
  now?: number
  /** Told the person as `/v1/me` answered after a fresh login in the pop-up (freshLogin.ts). */
  onMe?: (me: Operator) => void
}

export interface Note { text: string; login: string | null }

/** What a click starts: the setting picked, "renew" (what this browser signed last, signed anew) or "again"
 * (the last record to the homes that lack it: as it is while it may be sent, after that signed anew). */
type Wanted = "picked" | "off" | "renew" | "again"

/** Whether a kept record settles what is picked on the page: not after "Send again", which sends what was
 * signed before and leaves a pick that is not signed yet. */
export const settlesPick = (wanted: Wanted): boolean => wanted !== "again"

type Signing = ApprovalsIn & { view: KeysView | null; draft: Setting; waiting?: Waiting }

const nowSec = (): number => Math.floor(Date.now() / 1000)

function useSaved(anchor: string): [SavedApprovals | null, (s: SavedApprovals | null) => void] {
  const [saved, setSaved] = useState<SavedApprovals | null>(() => loadApprovals(anchor))
  // the anchor arrives after the first paint, and another tab of this browser may sign
  useEffect(() => {
    const read = (): void => { setSaved(loadApprovals(anchor)) }
    read()
    window.addEventListener("storage", read)
    return () => { window.removeEventListener("storage", read) }
  }, [anchor])
  return [saved, setSaved]
}

/** The passkey to sign with, or why none can. */
export function signerNow(me: Operator, view: KeysView | null): { key: string; rp: string } | Note {
  const signer = followSignerOf(view, loadKey(me.anchor ?? "")?.cred ?? null, location.hostname)
  return signer.key === null ? { text: signer.why ?? "", login: null } : { key: signer.key, rp: signer.rp }
}

const targets = ({ data, mine, me }: Signing) => targetsFor(data, mine, me.anchor ?? "")

/** A record of `setting`, signed now. */
function signNew(props: Signing, setting: Setting, last: SavedApprovals | null): Promise<SignResult> | Note {
  const signer = signerNow(props.me, props.view)
  if (!("key" in signer)) return signer
  return signApprovals({
    api: props.api, anchor: props.me.anchor ?? "", signerKey: signer.key, rp: signer.rp, now: nowSec(), last,
    level: setting.def, homes: Object.entries(setting.homes).map(([home, level]) => ({ home, level })),
    targets: targets(props), stated: statedNumber(props.mine, nowSec()), waiting: props.waiting,
  })
}

/** What this browser signed last, as a setting: null where it no longer holds or a newer one was signed elsewhere. */
function known(last: SavedApprovals | null, mine: Signing["mine"]): Setting | null {
  const held = newerElsewhere(last, mine) ? null : holding(last, nowSec())
  return held === null ? null : boxState(held, NO_PICKS, nowSec(), false).base
}

/** Whether the signed record itself may still be sent. */
const resendable = (last: SavedApprovals | null): last is SavedApprovals => last !== null && nowSec() < last.exp

function start(props: Signing, wanted: Wanted, last: SavedApprovals | null): Promise<SignResult> | Note | null {
  if (wanted === "picked" || wanted === "off") return signNew(props, props.draft, last)
  if (newerElsewhere(last, props.mine)) return null // neither an old setting nor an old record goes out again
  if (wanted === "again" && resendable(last)) {
    return sendAgain({
      api: props.api, anchor: props.me.anchor ?? "", last, now: nowSec(), targets: targets(props), waiting: props.waiting,
    })
  }
  const setting = known(last, props.mine)
  return setting === null ? null : signNew(props, setting, last) // null: nothing left to renew
}

const keepPick = (): void => {}

type Run = (job: Promise<SignResult>, settled: () => void) => Promise<boolean>

/** The click's job with the login fresh: run it, or keep what storage holds, or say why nothing goes out. */
function begin(props: Signing, wanted: Wanted, { run, done, setSaved, setNote }: {
  run: Run; done: () => void; setSaved: (s: SavedApprovals | null) => void; setNote: (n: Note | null) => void
}): Promise<boolean> {
  const last = loadApprovals(props.me.anchor ?? "")
  const job = start(props, wanted, last)
  if (job instanceof Promise) return run(job, settlesPick(wanted) ? done : keepPick)
  if (job === null) setSaved(last)
  else setNote(job)
  return Promise.resolve(false)
}

/** One signing or sending at a time. Read from storage at the click, so a tab that was left open never signs
 * what another has replaced. */
function useSigning(setSaved: (s: SavedApprovals | null) => void, done: () => void) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const waiting = useWaiting(setNote)

  const run = async (job: Promise<SignResult>, settled: () => void): Promise<boolean> => {
    setBusy(true)
    setNote(null)
    try {
      const got = await job
      // once kept, the record counts as signed; the homes that lack it stay listed with "Send again"
      if (got.saved) { setSaved(got.saved); settled() }
      setNote(got.problem === null ? null : { text: got.problem, login: got.login })
      return got.saved !== null
    } catch (e: unknown) { setNote({ text: failureText(e), login: null }); return false }
    finally { setBusy(false) }
  }
  /** Whether a record was signed or sent and kept. A login older than 10 minutes first gets a fresh one in a
   * pop-up; then the same draft goes on (RT-6.52 step 1b). */
  const sign = (props: Signing, wanted: Wanted): Promise<boolean> => {
    if (busy) return Promise.resolve(false)
    if (loginOld(props.me)) return thenFresh(props, { setBusy, setNote }, (me) => sign({ ...props, me }, wanted))
    return begin({ ...props, waiting: waiting(props.me) }, wanted, { run, done, setSaved, setNote })
  }
  return { busy, note, sign, clear: () => { setNote(null) } }
}

/** What this browser signed, against what the agents state: the state shown, and what may be sent again. */
function shown(saved: SavedApprovals | null, picks: Picks, { data, mine, me }: ApprovalsIn, now: number) {
  const newer = newerElsewhere(saved, mine)
  // until the agents' list was read, nothing tells whether a newer record exists: no Renew, no Send again
  const sure = mine !== undefined && !newer
  const state = boxState(saved, picks, now, newer)
  return { ...state, renewable: sure && state.held !== null && !state.pending, missing: sure && saved !== null ? stillLacking(saved, now, goneHomes(data, me.anchor ?? "")) : [] }
}

/** The page's signed approvals: what this browser signed, what is picked and not yet signed (the default and the
 * homes' own levels), the question before "Off", the member row being edited, and what the buttons do. */
export function useApprovals(input: ApprovalsIn) {
  const anchor = input.me.anchor ?? ""
  const [saved, setSaved] = useSaved(anchor)
  const [picks, setPicks] = useState<Picks>(NO_PICKS)
  const [asking, setAsking] = useState(false)
  const [view, setView] = useState<KeysView | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const signing = useSigning(setSaved, useCallback(() => { setPicks(NO_PICKS) }, []))
  const now = Math.floor((input.now ?? Date.now()) / 1000)
  const state = shown(saved, picks, input, now)
  const go = (wanted: Wanted): Promise<boolean> => signing.sign({ ...input, view, draft: state.draft }, wanted)
  const pick = (next: (was: Picks) => Picks): void => { setPicks(next); signing.clear() }
  return {
    ...state, anchor, now, mine: input.mine, asking, editing, view, setView, go, busy: signing.busy, note: signing.note,
    pick: (def: ApprovalLevel) => { pick((was) => ({ ...was, def })) },
    pickHome: (home: string, level: ApprovalLevel | "") => { pick((was) => ({ ...was, homes: { ...was.homes, [home]: level } })) },
    edit: (home: string | null) => { setEditing(home) },
    pairAt: (own: string | null) => pairHome(state, [own, editing]),
    discard: () => { pick(() => NO_PICKS) },
    sign: () => { if (state.asks) setAsking(true); else void go("picked") },
    confirmOff: () => { setAsking(false); void go("off") },
    cancelOff: () => { setAsking(false) },
    renew: () => { void go("renew") },
    again: () => { void go("again") },
  }
}

export type Approvals = ReturnType<typeof useApprovals>
