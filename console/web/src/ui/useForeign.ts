import { alone } from "../trust/alone"
import { useEffect, useRef, useState } from "react"
import type { ConsoleApi, HomesAnswer, KeysView, MyAgent, Operator } from "../api/types"
import { APPROVALS_TERM } from "../trust/approvalsStore"
import { foreignRequestsEnvelope } from "../trust/build"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { LIFE, type ForeignLevel } from "../trust/signedobj"
import { KeysChanged, keyState, stillNever, UNSIGNED, unsignedMark, type SignerKey } from "../trust/unsigned"
import {
  answered, goneHomes, held, holdersOf, homesFor, NONE_KEPT, sendRecord, settled, stillLacking, targetsFor, TOO_OLD, type Gone, type Sent, type Targets,
} from "./approvalsSign"
import {
  endedForeign, entriesOf, foreignBox, foreignNumbers, foreignOver, NO_FOREIGN_PICKS, statedForeign, type ForeignPicks,
  type ForeignSetting,
} from "./foreignState"
import type { Own } from "./ownRead"
import { useWaiting, type Waiting } from "./rateWait"
import { basisOf, CHANGED_TEXT, copyOf, keyRemoved, locked, newestKnown, standingOf, statedTop, undecided, type Standing } from "./standing"
import { stillListed } from "./stillListed"
import { approvalsSignerOf, ownSignerKey } from "./TrustFollow"
import { failureText, loadKey } from "./TrustParts"
import { useLeft } from "./useLeft"
import { noteOf, placed, type Note } from "./useApprovals"
import { loginOld, otherPerson, thenFresh } from "./freshLogin"

export interface ForeignIn {
  api: ConsoleApi; me: Operator; data: HomesAnswer | null
  mine?: readonly MyAgent[] | null
  /** The homes without an agent of theirs where the login service gives the login the right (#1902, `waitsIn`): the record waits there. */
  waits?: readonly string[]
  /** `mine` is too old to say where an agent of theirs runs (`agentsKnown`). */
  unchecked?: boolean
  view: KeysView | null
  /** What was read back from the bus (RT-6.52 step 1f). */
  own: Own
  /** Takes the key list as read right before an unsigned record would have gone out, where it says something new. */
  onView?: (view: KeysView) => void
  now?: number
  onMe?: (me: Operator) => void
}

const nowSec = (): number => Math.floor(Date.now() / 1000)
const keep = (anchor: string) => (r: SavedForeign): void => { saveForeign(anchor, r) }

/** `still` is asked again after each wait at the console's limit, as before the first send. */
const patient = (anchor: string, waiting: Waiting | undefined, still: () => Promise<void>) =>
  waiting && { waiting: { ...waiting, still }, latest: () => loadForeign(anchor) }

/** Throws where a record without a signature must not go out any more; asks nothing for a signed one. */
const mayGo = async (api: ConsoleApi, anchor: string, unsigned: boolean | undefined): Promise<void> => {
  if (unsigned) await stillNever(api, storedKey(anchor))
}

/** What a signature asks (RT-6.52 step 1b, RT-6.64 step 8), each throws: `check` once, between the gesture and the sending,
 * where the setting is not the one shown any more; `person` then too and after each wait at the console's limit, where
 * the page is another person's. Not between two homes of one round: a host takes only what its sender signed. */
export interface Asked { check: () => void; person: () => void }

/** Signs one record with one gesture (or, for a person who never had a passkey, asks the key list once more), sends
 * it to every target and keeps it in this browser. */
export async function signForeign(i: {
  api: ConsoleApi; anchor: string; signerKey: SignerKey; rp: string; now: number; targets: Targets
  setting: ForeignSetting; last: SavedForeign | null
  /** The highest number the agents state (`statedForeign`): a record signed elsewhere. */
  stated?: number
  asked?: Asked
  waiting?: Waiting
}): Promise<Sent<SavedForeign>> {
  // a running number: a host takes only a newer one, so it never repeats or goes back in this browser
  const iat = Math.max(i.now, (i.last?.iat ?? 0) + 1, (i.stated ?? 0) + 1)
  const until = iat + APPROVALS_TERM
  const homes = entriesOf(i.setting)
  // no await before a gesture: the browser asks for the passkey only right after a click
  if (i.signerKey === UNSIGNED) await stillNever(i.api, storedKey(i.anchor))
  const raw = await foreignRequestsEnvelope({
    signer: i.anchor, signerKey: i.signerKey, default: i.setting.def, homes, now: iat, until, rp: i.rp,
  })
  return alone(i.anchor, () => sendForeign(i, { raw, iat, until, homes }))
}

type Signed = { raw: Uint8Array; iat: number; until: number; homes: SavedForeign["homes"] }

/** Sends what the gesture gave, where the setting is still the one shown. */
async function sendForeign(i: Parameters<typeof signForeign>[0], { raw, iat, until, homes }: Signed): Promise<Sent<SavedForeign>> {
  await stillListed(i.api, i.signerKey)
  i.asked?.person()
  i.asked?.check()
  const record: SavedForeign = {
    default: i.setting.def, homes, own: Object.keys(i.setting.own), until, iat, envelope: new TextDecoder().decode(raw),
    exp: iat + LIFE["foreign-requests"], took: [], old: held(i.last, i.now), failed: [],
    ...(i.signerKey === UNSIGNED ? { unsigned: true } : {}),
  }
  const to = homesFor(i.targets, record.old)
  const still = async (): Promise<void> => {
    i.asked?.person()
    await mayGo(i.api, i.anchor, record.unsigned)
    i.asked?.person()
  }
  return sendRecord({
    api: i.api, record, homes: to, required: i.targets.required, keep: keep(i.anchor), patient: patient(i.anchor, i.waiting, still),
  })
}

const targets = ({ data, mine, me, waits, unchecked }: ForeignIn): Targets =>
  ({ ...targetsFor(data, mine, me.anchor ?? "", waits), unchecked: unchecked || mine == null })

const storedKey = (anchor: string): string | null => loadKey(anchor)?.cred ?? null

/** What the next record goes out with, a passkey or none, or why nothing can go out. */
function signerOr({ me, view }: ForeignIn): { key: SignerKey; rp: string } | Note {
  const signer = approvalsSignerOf(view, storedKey(me.anchor ?? ""), location.hostname)
  const key = ownSignerKey(signer)
  return key === null ? { text: signer.why ?? "", login: null } : { key, rp: signer.rp }
}

function useSaved(anchor: string, turn: number): [SavedForeign | null, (s: SavedForeign | null) => void] {
  const [saved, setSaved] = useState<SavedForeign | null>(() => loadForeign(anchor))
  const [seen, setSeen] = useState(turn)
  if (seen !== turn) { setSeen(turn); setSaved(loadForeign(anchor)) } // a reading may have kept a newer one
  useEffect(() => {
    const read = (): void => { setSaved(loadForeign(anchor)) }
    read()
    window.addEventListener("storage", read)
    return () => { window.removeEventListener("storage", read) }
  }, [anchor])
  return [saved, setSaved]
}

/** One signing or sending at a time; true once a record is kept. */
function useRun(setSaved: (s: SavedForeign) => void, reread: () => void, onView: ForeignIn["onView"]) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const [again, setAgain] = useState(false) // whether the note is about "Send again"
  const run = async (job: Promise<Sent<SavedForeign>>, settled: () => void): Promise<boolean> => {
    setBusy(true)
    setNote(null)
    try {
      const got = await job
      if (got.saved) { setSaved(got.saved); settled() } else reread()
      setNote(noteOf(got))
      return got.saved !== null
    } catch (e: unknown) {
      if (e instanceof KeysChanged && e.view !== null) onView?.(e.view)
      reread() // a round that ended after a wait has kept who took the record
      setNote({ text: failureText(e), login: null })
      return false
    } finally { setBusy(false) }
  }
  return { busy, ...placed(note, again), setNote, setAgain, setBusy, run, waiting: useWaiting(setNote) }
}

interface Acting {
  input: ForeignIn; anchor: string; signing: ReturnType<typeof useRun>; setSaved: (s: SavedForeign | null) => void
  /** The number the person chose to start over from; null: they did not. */
  over: number | null
  /** What is picked starts from the copy whose passkey was removed (#1768). */
  restores: boolean
  /** What the page showed at the click (`basisOf`). */
  basis: string
  /** The page as it is now. */
  latest: () => ForeignIn
  /** Whether the page is gone. */
  left: () => boolean
}

const stated = ({ mine, own }: ForeignIn, now: number): number => statedTop(foreignNumbers(mine), own.side, now)

const standsAt = (i: ForeignIn, over: number | null, saved: SavedForeign | null, now = nowSec()): Standing =>
  standingOf({ saved: copyOf(saved, i.own.side), stated: stated(i, now), mine: i.mine, side: i.own.side, over })

/** The record kept last as storage holds it now, with the page as it is now, or null where nothing may be signed, sent or
 * kept: the copy, the reading, the agents' numbers or the person changed since the click (RT-6.52 step 1b). Asked at
 * the click, after the pop-up and again after the gesture. */
function sameNow(at: Acting): { last: SavedForeign | null; known: boolean; input: ForeignIn } | null {
  const page = at.latest(), last = loadForeign(at.anchor)
  const stands = standsAt(page, at.over, last)
  if (at.left() || locked(stands) || basisOf(page.me, stands, last) !== at.basis) return null
  // the click's own `me` may be newer, by the fresh login of the pop-up
  return { last, known: stands === "known", input: { ...page, me: at.input.me } }
}

const CHANGED: Note = { text: CHANGED_TEXT, login: null }
const mustHold = (holds: boolean): void => { if (!holds) throw new Error(CHANGED_TEXT) }

/** What is asked after the gesture: the dialog's own questions first, then the page's. */
const askedOf = (at: Acting, asked: Asked | undefined): Asked => ({
  check: () => { asked?.check(); mustHold(sameNow(at) !== null) },
  person: () => { asked?.person(); mustHold(!at.left() && !otherPerson(at.input.me, at.latest().me)) },
})

/** One gesture: the last record with `picks` applied, signed and sent. After "Start over", where a record
 * signed elsewhere stands, `picks` apply to nothing. Nothing is awaited before it. A note says why it cannot
 * start; null: another one runs. */
function nextRecord(at: Acting, picks: ForeignPicks, asked?: Asked): Promise<Sent<SavedForeign>> | Note | null {
  const { anchor, signing } = at
  if (signing.busy) return null
  const now = sameNow(at)
  if (now === null) { at.setSaved(loadForeign(anchor)); return CHANGED }
  const { last, known, input } = now, { side } = input.own
  const signer = signerOr(input)
  if (!("key" in signer)) return signer
  return signForeign({
    api: input.api, anchor, signerKey: signer.key, rp: signer.rp, now: nowSec(), targets: targets(input),
    setting: foreignBox(known || at.restores ? last : null, picks).draft, last,
    stated: Math.max(statedForeign(input.mine, nowSec(), side.above, side.refused ?? 0), side.ended ?? 0), waiting: signing.waiting(input.me), asked: askedOf(at, asked),
  })
}

function signNext(at: Acting, picks: ForeignPicks, settled: () => void): Promise<boolean> {
  const { input, signing } = at
  if (!signing.busy) signing.setAgain(false)
  if (!signing.busy && loginOld(input.me)) {
    // the fresh login in a pop-up first, then the same picks (RT-6.52 step 1b)
    return thenFresh(input, signing, (me) => signNext({ ...at, input: { ...input, me } }, picks, settled))
  }
  const job = nextRecord(at, picks)
  if (job instanceof Promise) return signing.run(job, settled)
  if (job !== null) signing.setNote(job)
  return Promise.resolve(false)
}

/** One gesture over the setting this browser sent last without a signature, whole and as it is (RT-6.64 step 8).
 * What is picked and not signed yet stays picked. */
async function signLast(at: Acting, asked?: Asked): Promise<Sent<SavedForeign>> {
  // the word of an earlier click goes, and this round's wait is none of "Send again"; a click's own round keeps both
  if (!at.signing.busy) { at.signing.setAgain(false); at.signing.setNote(null) }
  const last = keptNow(at)
  // the dialog itself compares the record with the row's, so the one kept now is the one it showed
  const job = last && nextRecord({ ...at, over: null, basis: basisOf(at.latest().me, "known", last), restores: false }, NO_FOREIGN_PICKS, asked)
  if (!(job instanceof Promise)) return { saved: null, problem: job?.text ?? NEWER, login: job?.login ?? null }
  const got = await job
  if (got.saved) at.setSaved(loadForeign(at.anchor) ?? got.saved) // another tab may have kept a newer one
  return got
}

/** The record in storage, where the page knows it as the newest. */
function keptNow({ anchor, latest }: Pick<Acting, "anchor" | "latest">): SavedForeign | null {
  const last = loadForeign(anchor)
  return standsAt(latest(), null, last) === "known" ? last : null
}

const NEWER = "A newer setting is known here."

/** Sends the record sent last, as it is, to the homes that lack it; one without a signature only while the person
 * still never had a passkey. */
function sendMissing(at: Acting): void {
  const { anchor, signing } = at
  signing.setAgain(true)
  const now = sameNow(at)
  if (now === null) { at.setSaved(loadForeign(anchor)); signing.setNote(CHANGED); return }
  const { last, input } = now
  if (!now.known || last === null || nowSec() >= last.exp) {
    at.setSaved(last)
    signing.setNote({ text: now.known && last !== null ? TOO_OLD : NONE_KEPT, login: null })
    return
  }
  const asked = askedOf(at, undefined)
  const still = async (): Promise<void> => { await mayGo(input.api, anchor, last.unsigned); asked.person() }
  const send = async (): Promise<Sent<SavedForeign>> => {
    // a home that holds this very record already is skipped (#1902); asked first, so nothing waits after the checks
    const record = settled(last, await holdersOf(input.api, last.envelope))
    await still()
    asked.check()
    const { required, gone, unchecked } = targets(input)
    const now = nowSec(), homes = stillLacking(record, now, gone)
    return answered(await sendRecord({
      api: input.api, record, homes, required, keep: keep(anchor),
      patient: patient(anchor, signing.waiting(input.me), still),
    }), homes, now, unchecked)
  }
  void signing.run(send(), () => {})
}

/** The record kept here against what the agents state and what was read back: nothing of it where a newer one exists
 * or is not ruled out yet, and no "Renew" or "Send again" before the agents' list was read. `dropped`: a newer one
 * exists and the person started over, so what they pick replaces it. */
function shownFrom(
  last: SavedForeign | null, picks: ForeignPicks, input: ForeignIn & { over: number | null; restore: boolean }, now: number,
) {
  const { data, mine, me, own, over } = input
  const standing = standsAt(input, over, last, now)
  const closed = locked(standing)
  const saved = standing === "known" ? last : null
  const restores = input.restore && standing === "started"
  const box = foreignBox(restores ? last : saved, closed ? NO_FOREIGN_PICKS : picks, foreignOver(saved, now))
  const state = { ...box, pending: box.pending || restores }
  const offered = offers(mine === undefined ? null : saved, state.pending, { now, gone: goneHomes(data, me.anchor ?? "") })
  return {
    ...state, saved, standing, restores, removed: keyRemoved(standing, { stated: stated(input, now), side: own.side }, last), locked: closed, basis: basisOf(me, standing, last), ended: endedForeign(saved, now),
    dropped: standing === "started" && newestKnown({ stated: stated(input, now), side: own.side }) > (last?.iat ?? 0), ...offered,
    pressed: pressedOf({ standing, closed, over: foreignOver(saved, now) }, state),
  }
}

/** The level drawn as chosen: none while nothing is known or was ever set, and after the setting's end or "Start over",
 * until one is picked. */
function pressedOf(s: { standing: Standing; closed: boolean; over: boolean }, { draft, pending }: ReturnType<typeof foreignBox>): ForeignLevel | null {
  if (s.closed || undecided({ standing: s.standing, pending })) return null
  return pending || !(s.over || s.standing === "unset") ? draft.def : null
}

/** What may be done with the record without a new pick. */
function offers(sure: SavedForeign | null, pending: boolean, { now, gone }: { now: number; gone: Gone }): { renewable: boolean; missing: string[] } {
  if (sure === null) return { renewable: false, missing: [] }
  // an expired record is renewed too: picking what it says would be no change
  return { renewable: !pending, missing: now < sure.exp ? stillLacking(sure, now, gone) : [] }
}

/** The page's foreign requests (ADR-045): the record kept here (signed here or read back), what is picked and not yet
 * signed, and what the buttons do. Where a newer record exists that the page cannot show, nothing is shown as known
 * and nothing is signed, so it is never replaced unsaid. */
export function useForeign(input: ForeignIn) {
  const anchor = input.me.anchor ?? ""
  const [saved, setSaved] = useSaved(anchor, input.own.turn)
  const [picks, setPicks] = useState<ForeignPicks>(NO_FOREIGN_PICKS)
  const [over, setOver] = useState<number | null>(null)
  const [restore, setRestore] = useState(false)
  const now = Math.floor((input.now ?? Date.now()) / 1000)
  /** Takes the copy as storage holds it now; answers the basis of what the page shows then. */
  const reload = (): string => {
    const last = loadForeign(anchor)
    setSaved(last)
    return basisOf(input.me, standsAt(input, over, last, now), last)
  }
  const signing = useRun(setSaved, reload, input.onView)
  const left = useLeft()
  const page = useRef(input)
  page.current = input
  const view = shownFrom(saved, picks, { ...input, over, restore }, now)
  const pick = (next: (was: ForeignPicks) => ForeignPicks): void => { setPicks(next); signing.setNote(null) }

  const keys = keyState(input.view, storedKey(anchor))
  const mark = unsignedMark(view.saved?.unsigned, keys)
  // a record without a signature goes nowhere any more once there was a passkey
  const stopped = mark !== null && keys !== "never"

  const at: Acting = { input, anchor, signing, setSaved, over, restores: view.restores, basis: view.basis, latest: () => page.current, left }
  const reset = (): void => { setPicks(NO_FOREIGN_PICKS); setOver(null); setRestore(false) }
  const startOver = (from: boolean): void => {
    setOver(newestKnown({ stated: stated(input, now), side: input.own.side }))
    setRestore(from)
    pick(() => NO_FOREIGN_PICKS)
  }
  /** Signs `draft`, or with "renew" what was signed last. Read from storage at the click. */
  const sign = (wanted: "picked" | "renew"): Promise<boolean> =>
    signNext(at, wanted === "renew" ? NO_FOREIGN_PICKS : picks, reset)
  return {
    ...view, anchor, now, own: input.own, busy: signing.busy, note: signing.note, againNote: signing.againNote, sign, mark,
    missing: stopped ? [] : view.missing,
    /** Whether the next record goes out without a signature. */
    unsigned: keys === "never",
    signLast: (asked?: Asked) => signLast(at, asked),
    /** What `signLast` would sign: read from storage now; null where the page does not know it as the newest. */
    kept: () => keptNow(at),
    pick: (def: ForeignLevel) => { pick((was) => ({ ...was, def })) },
    pickHome: (home: string, level: ForeignLevel | "") => { pick((was) => ({ ...was, homes: { ...was.homes, [home]: level } })) },
    take: (home: string, person: string) => {
      pick((was) => ({ ...was, removed: { ...was.removed, [home]: [...(was.removed[home] ?? []), person] } }))
    },
    discard: () => { reset(); signing.setNote(null) },
    startOver: () => { startOver(false) },
    /** Takes what the removed passkey had signed, its people too, to be signed anew (#1768). */
    signRemoved: () => { if (view.removed?.signs) startOver(true) },
    again: () => { sendMissing(at) },
    reload,
  }
}

export type Foreign = ReturnType<typeof useForeign>
