import { useCallback, useEffect, useRef, useState } from "react"
import type { ConsoleApi, HomesAnswer, KeysView, MyAgent, Operator } from "../api/types"
import { loadApprovals, type SavedApprovals } from "../trust/approvalsStore"
import type { ApprovalLevel } from "../trust/signedobj"
import { answered, goneHomes, NONE_KEPT, sendAgain, signApprovals, stillLacking, targetsFor, TOO_OLD, type Gone, type SignResult, type Targets } from "./approvalsSign"
import { boxState, approvalNumbers, endedOf, NO_PICKS, pairHome, settingOf, statedNumber, turnsOff, type Picks, type Setting } from "./approvalsState"
import { KeysChanged } from "../trust/unsigned"
import { approvalsSignerOf } from "./TrustFollow"
import { useWaiting, type Waiting } from "./rateWait"
import { failureText, loadKey } from "./TrustParts"
import { useLeft } from "./useLeft"
import { loginOld, thenFresh } from "./freshLogin"
import type { Own } from "./ownRead"
import { basisOf, CHANGED_TEXT, copyOf, keyRemoved, locked, newestKnown, standingOf, statedTop, undecided, type Standing } from "./standing"

export interface ApprovalsIn {
  api: ConsoleApi; me: Operator; data: HomesAnswer | null
  /** The person's own agents signed in now (`GET /v1/my-agents`): their homes must take the record, and what
   * they state shows in the rows. Undefined until it was read, null where the service has no such list. */
  mine?: readonly MyAgent[] | null
  /** The homes without an agent of theirs where the login service gives the login the right (#1902, `waitsIn`): the record waits there. */
  waits?: readonly string[]
  /** `mine` is too old to say where an agent of theirs runs (`agentsKnown`). */
  unchecked?: boolean
  /** What was read back from the bus (RT-6.52 step 1f). */
  own: Own
  now?: number
  /** Told the person as `/v1/me` answered after a fresh login in the pop-up (freshLogin.ts). */
  onMe?: (me: Operator) => void
}

export interface Note { text: string; login: string | null }

/** What a round says: what failed, else the word of "Send again", else nothing. */
export const noteOf = (got: Pick<SignResult, "problem" | "said" | "login">): Note | null => {
  const text = got.problem ?? got.said
  return text === undefined ? null : { text, login: got.login }
}

/** Where a note stands: `againNote` beside "Send again", `note` beside the "Sign" that was clicked. */
export const placed = (note: Note | null, again: boolean): { note: Note | null; againNote: Note | null } =>
  again ? { note: null, againNote: note } : { note, againNote: null }

/** What a click starts: the setting picked, "renew" (what was signed last, signed anew, after its end too) or "again"
 * (the last record to the homes that lack it: as it is while it may be sent, after that signed anew). */
type Wanted = "picked" | "off" | "renew" | "again"

/** Whether a kept record settles what is picked on the page: not after "Send again", which sends what was
 * signed before and leaves a pick that is not signed yet. */
export const settlesPick = (wanted: Wanted): boolean => wanted !== "again"

type Page = ApprovalsIn & { view: KeysView | null }
/** `basis`: what the page showed at the click (`basisOf`). `latest`: the page as it is now; the click's own `me` may be
 * newer, by the fresh login of the pop-up. `left`: the page is gone. */
type Signing = Page & { draft: Setting; over: number | null; basis: string; latest: () => Page; left: () => boolean; waiting?: Waiting }

const nowSec = (): number => Math.floor(Date.now() / 1000)

function useSaved(anchor: string, turn: number): [SavedApprovals | null, (s: SavedApprovals | null) => void] {
  const [saved, setSaved] = useState<SavedApprovals | null>(() => loadApprovals(anchor))
  const [seen, setSeen] = useState(turn)
  if (seen !== turn) { setSeen(turn); setSaved(loadApprovals(anchor)) } // a reading may have kept a newer one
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
  const signer = approvalsSignerOf(view, loadKey(me.anchor ?? "")?.cred ?? null, location.hostname)
  return signer.key === null ? { text: signer.why ?? "", login: null } : { key: signer.key, rp: signer.rp }
}

const targets = ({ data, mine, me, waits, unchecked }: Signing): Targets =>
  ({ ...targetsFor(data, mine, me.anchor ?? "", waits), unchecked: unchecked || mine == null })

/** The number the next record goes above. */
const toPass = ({ mine, own: { side } }: Signing): number =>
  Math.max(statedNumber(mine, nowSec(), side.above, side.refused ?? 0), side.ended ?? 0)

/** A record of `setting`, signed now. */
function signNew(props: Signing, setting: Setting, last: SavedApprovals | null, to = targets(props)): Promise<SignResult> | Note {
  const signer = signerNow(props.me, props.view)
  if (!("key" in signer)) return signer
  return signApprovals({
    api: props.api, anchor: props.me.anchor ?? "", signerKey: signer.key, rp: signer.rp, now: nowSec(), last,
    level: setting.def, homes: Object.entries(setting.homes).map(([home, level]) => ({ home, level })),
    targets: to, stated: toPass(props), waiting: props.waiting,
    check: () => { if (sameNow(props) === null) throw new Error(CHANGED_TEXT) },
  })
}

const stated = ({ mine, own }: ApprovalsIn, now: number): number => statedTop(approvalNumbers(mine), own.side, now)

const standing = (i: ApprovalsIn & { over: number | null }, saved: SavedApprovals | null, now = nowSec()): Standing =>
  standingOf({ saved: copyOf(saved, i.own.side), stated: stated(i, now), mine: i.mine, side: i.own.side, over: i.over })

/** The copy in storage while the setting and the person are still those the page showed at the click, else null: asked at
 * the click, after the pop-up and again after the gesture (RT-6.52 step 1b). */
function sameNow({ latest, left, me, over, basis }: Signing): { last: SavedApprovals | null } | null {
  const page = latest(), last = loadApprovals(me.anchor ?? "")
  const stands = standing({ ...page, over }, last)
  return left() || locked(stands) || basisOf(page.me, stands, last) !== basis ? null : { last }
}

/** Whether the signed record itself may still be sent. */
const resendable = (last: SavedApprovals): boolean => nowSec() < last.exp

/** Nothing goes out once what the page showed at the click has changed. */
function mustBeSame(props: Signing): void {
  if (sameNow(props) === null) throw new Error(CHANGED_TEXT)
}

/** "Send again": the record itself while it may be sent, after that the same setting signed anew, for every listed home
 * too, also one that is no target otherwise. */
function startAgain(props: Signing, last: SavedApprovals): Promise<SignResult> | Note {
  const to = targets(props)
  if (resendable(last)) {
    return sendAgain({
      api: props.api, anchor: props.me.anchor ?? "", last, now: nowSec(), targets: to, waiting: props.waiting,
      check: () => { mustBeSame(props) },
    })
  }
  if (nowSec() >= last.until) return { text: TOO_OLD, login: null } // an ended setting goes out by "Renew" only
  const now = nowSec(), lacked = stillLacking(last, now, to.gone)
  const job = signNew(props, settingOf(last), last, { ...to, other: [...to.other, ...lacked] })
  return job instanceof Promise ? job.then((got) => answered(got, lacked, now, to.unchecked)) : job
}

function start(props: Signing, wanted: Wanted, last: SavedApprovals | null): Promise<SignResult> | Note {
  if (wanted === "picked" || wanted === "off") return signNew(props, props.draft, last)
  // neither an old setting nor an old record goes out again
  if (last === null || standing(props, last) !== "known") return { text: NONE_KEPT, login: null }
  return wanted === "again" ? startAgain(props, last) : signNew(props, settingOf(last), last)
}

const keepPick = (): void => {}

type Run = (job: Promise<SignResult>, settled: () => void) => Promise<boolean>

/** The click's job with the login fresh: run it, or say why nothing goes out. Only what the page showed at the click is
 * signed or sent: where the copy, the reading, the agents' numbers or the person changed since, the page shows the
 * present state instead (RT-6.52 step 1b). */
function begin(clicked: Signing, wanted: Wanted, { run, done, setSaved, setNote }: {
  run: Run; done: () => void; setSaved: (s: SavedApprovals | null) => void; setNote: (n: Note | null) => void
}): Promise<boolean> {
  const props = { ...clicked, ...clicked.latest(), me: clicked.me }
  const same = sameNow(clicked)
  if (same === null) {
    setSaved(loadApprovals(props.me.anchor ?? ""))
    setNote({ text: CHANGED_TEXT, login: null })
    return Promise.resolve(false)
  }
  const { last } = same, job = start(props, wanted, last)
  if (job instanceof Promise) return run(job, settlesPick(wanted) ? done : keepPick)
  setSaved(last)
  setNote(job)
  return Promise.resolve(false)
}

/** One signing or sending at a time. Read from storage at the click, so a tab that was left open never signs
 * what another has replaced. */
function useSigning(setSaved: (s: SavedApprovals | null) => void, reread: () => void, done: () => void, onView: (view: KeysView) => void) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const [again, setAgain] = useState(false) // whether the note is about "Send again"
  const waiting = useWaiting(setNote)

  const run = async (job: Promise<SignResult>, settled: () => void): Promise<boolean> => {
    setBusy(true)
    setNote(null)
    try {
      const got = await job
      // once kept, the record counts as signed; the homes that lack it stay listed with "Send again"
      if (got.saved) { setSaved(got.saved); settled() } else reread()
      setNote(noteOf(got))
      return got.saved !== null
    } catch (e: unknown) {
      if (e instanceof KeysChanged && e.view !== null) onView(e.view)
      reread()
      setNote({ text: failureText(e), login: null })
      return false
    }
    finally { setBusy(false) }
  }
  /** Whether a record was signed or sent and kept. A login older than 10 minutes first gets a fresh one in a
   * pop-up; then the same draft goes on (RT-6.52 step 1b). */
  const sign = (props: Signing, wanted: Wanted): Promise<boolean> => {
    if (busy) return Promise.resolve(false)
    setAgain(wanted === "again")
    if (loginOld(props.me)) return thenFresh(props, { setBusy, setNote }, (me) => sign({ ...props, me }, wanted))
    return begin({ ...props, waiting: waiting(props.me) }, wanted, { run, done, setSaved, setNote })
  }
  return { busy, ...placed(note, again), sign, clear: () => { setNote(null) } }
}

/** The level drawn as chosen: none while nothing is known, and after a setting's end or "Start over" until one is
 * picked; "All" where the passkey that signed the setting was removed, for that holds then. */
function pressedOf(s: { standing: Standing; ended: boolean; removed: boolean }, { draft, pending }: ReturnType<typeof boxState>): ApprovalLevel | null {
  if (s.removed) return "all"
  if (locked(s.standing) || undecided({ standing: s.standing, pending })) return null
  return s.ended && !pending ? null : draft.def
}

/** What this browser signed, against what the agents state: the state shown, and what may be sent again. */
function shown(saved: SavedApprovals | null, picks: Picks, input: ApprovalsIn & { over: number | null }, now: number) {
  const { data, mine, me } = input
  const stands = standing(input, saved, now), closed = locked(stands)
  const state = boxState(saved, closed ? NO_PICKS : picks, now, stands !== "known")
  const ended = stands === "known" ? endedOf(saved, now) : null
  // until the agents' list was read, nothing tells whether a newer record exists: no Renew, no Send again
  const sure = mine !== undefined && stands === "known"
  const running = state.held ?? ended
  const removed = keyRemoved(stands, { stated: stated(input, now), side: input.own.side }, saved)
  return {
    ...state, standing: stands, locked: closed, ended, removed, basis: basisOf(me, stands, saved),
    pressed: pressedOf({ standing: stands, ended: ended !== null, removed: removed !== null }, state),
    /** What "Renew" signs, and whether that turns signing off anew. */
    renews: running === null ? state.base : settingOf(running),
    renewsOff: ended !== null && turnsOff(state.base, settingOf(ended)),
    renewable: sure && running !== null && !state.pending,
    missing: sure && saved !== null ? stillLacking(saved, now, goneHomes(data, me.anchor ?? "")) : [],
  }
}

/** The page's signed approvals: what this browser signed, what is picked and not yet signed (the default and the
 * homes' own levels), the question before "Off", the member row being edited, and what the buttons do. */
export function useApprovals(input: ApprovalsIn) {
  const anchor = input.me.anchor ?? ""
  const [saved, setSaved] = useSaved(anchor, input.own.turn)
  const [picks, setPicks] = useState<Picks>(NO_PICKS)
  const [over, setOver] = useState<number | null>(null)
  const [asking, setAsking] = useState<string | null>(null) // the basis of the question before "Off"
  const [view, setView] = useState<KeysView | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const signing = useSigning(setSaved, () => { setSaved(loadApprovals(anchor)) }, useCallback(() => { setPicks(NO_PICKS); setOver(null) }, []), setView)
  const now = Math.floor((input.now ?? Date.now()) / 1000)
  const state = shown(saved, picks, { ...input, over }, now)
  const left = useLeft()
  const page = useRef({ ...input, view })
  page.current = { ...input, view }
  const go = (wanted: Wanted): Promise<boolean> =>
    signing.sign({ ...input, view, draft: state.draft, over, basis: state.basis, latest: () => page.current, left }, wanted)
  if (asking !== null && (state.locked || asking !== state.basis)) setAsking(null)
  const pick = (next: (was: Picks) => Picks): void => { setPicks(next); signing.clear() }
  return {
    ...state, anchor, now, mine: input.mine, own: input.own, asking: !state.locked && asking === state.basis, editing, view, setView, go, busy: signing.busy, note: signing.note, againNote: signing.againNote,
    pick: (def: ApprovalLevel) => { pick((was) => ({ ...was, def })) },
    pickHome: (home: string, level: ApprovalLevel | "") => { pick((was) => ({ ...was, homes: { ...was.homes, [home]: level } })) },
    /** Takes the copy as storage holds it now; answers the basis of what the page shows then. */
    reload: (): string => {
      const last = loadApprovals(anchor)
      setSaved(last)
      return basisOf(input.me, standing({ ...input, over }, last, now), last)
    },
    edit: (home: string | null) => { setEditing(home) },
    pairAt: (own: string | null) => pairHome(state, [own, editing]),
    discard: () => { setOver(null); pick(() => NO_PICKS) },
    /** Picks replace whatever was signed elsewhere, from here on. */
    startOver: () => { setOver(newestKnown({ stated: stated(input, now), side: input.own.side })); pick(() => NO_PICKS) },
    /** Picks what the removed passkey had signed, to be signed anew (#1768). */
    signRemoved: () => {
      if (saved === null || !state.removed?.signs) return
      const { def, homes } = settingOf(saved)
      setOver(newestKnown({ stated: stated(input, now), side: input.own.side }))
      pick(() => ({ def, homes }))
    },
    sign: () => { if (state.asks) setAsking(state.basis); else void go("picked") },
    confirmOff: () => { setAsking(null); void go("off") },
    cancelOff: () => { setAsking(null) },
    renew: () => { void go("renew") },
    again: () => { void go("again") },
  }
}

export type Approvals = ReturnType<typeof useApprovals>
