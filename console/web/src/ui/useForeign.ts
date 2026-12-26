import { useCallback, useEffect, useState } from "react"
import type { ConsoleApi, HomesAnswer, KeysView, MyAgent, Operator } from "../api/types"
import { lacking, APPROVALS_TERM } from "../trust/approvalsStore"
import { foreignRequestsEnvelope } from "../trust/build"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { LIFE, type ForeignLevel } from "../trust/signedobj"
import { approvalHomes, held, sendRecord, targetsOf, type Sent, type Targets } from "./approvalsSign"
import {
  entriesOf, foreignBox, foreignElsewhere, highestStated, NO_FOREIGN_PICKS, statedForeign, type ForeignPicks,
  type ForeignSetting,
} from "./foreignState"
import { useWaiting, type Waiting } from "./rateWait"
import { failureText } from "./TrustParts"
import { signerNow, type Note } from "./useApprovals"
import { loginOld, thenFresh } from "./freshLogin"

export interface ForeignIn {
  api: ConsoleApi; me: Operator; data: HomesAnswer | null
  mine?: readonly MyAgent[] | null
  view: KeysView | null
  now?: number
  onMe?: (me: Operator) => void
}

const nowSec = (): number => Math.floor(Date.now() / 1000)
const keep = (anchor: string) => (r: SavedForeign): void => { saveForeign(anchor, r) }

const patient = (anchor: string, waiting: Waiting | undefined) =>
  waiting && { waiting, latest: () => loadForeign(anchor) }

/** Signs one record with one gesture, sends it to every target and keeps it in this browser. */
export async function signForeign(i: {
  api: ConsoleApi; anchor: string; signerKey: string; rp: string; now: number; targets: Targets
  setting: ForeignSetting; last: SavedForeign | null
  /** The highest number the agents state (`statedForeign`): a record signed elsewhere. */
  stated?: number
  waiting?: Waiting
}): Promise<Sent<SavedForeign>> {
  // a running number: a host takes only a newer one, so it never repeats or goes back in this browser
  const iat = Math.max(i.now, (i.last?.iat ?? 0) + 1, (i.stated ?? 0) + 1)
  const until = iat + APPROVALS_TERM
  const homes = entriesOf(i.setting)
  // no await before this call: the browser asks for the passkey only right after a click
  const raw = await foreignRequestsEnvelope({
    signer: i.anchor, signerKey: i.signerKey, default: i.setting.def, homes, now: iat, until, rp: i.rp,
  })
  const record: SavedForeign = {
    default: i.setting.def, homes, own: Object.keys(i.setting.own), until, iat, envelope: new TextDecoder().decode(raw),
    exp: iat + LIFE["foreign-requests"], took: [], old: held(i.last, i.now), failed: [],
  }
  const to = [...new Set([...i.targets.required, ...i.targets.other, ...Object.keys(record.old)])]
  return sendRecord({
    api: i.api, record, homes: to, required: i.targets.required, keep: keep(i.anchor), patient: patient(i.anchor, i.waiting),
  })
}

const targets = ({ data, mine }: ForeignIn): Targets => targetsOf(data === null ? [] : approvalHomes(data), mine ?? null)


function useSaved(anchor: string): [SavedForeign | null, (s: SavedForeign | null) => void] {
  const [saved, setSaved] = useState<SavedForeign | null>(() => loadForeign(anchor))
  useEffect(() => {
    const read = (): void => { setSaved(loadForeign(anchor)) }
    read()
    window.addEventListener("storage", read)
    return () => { window.removeEventListener("storage", read) }
  }, [anchor])
  return [saved, setSaved]
}

/** One signing or sending at a time; true once a record is kept. */
function useRun(setSaved: (s: SavedForeign) => void) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const run = async (job: Promise<Sent<SavedForeign>>, settled: () => void): Promise<boolean> => {
    setBusy(true)
    setNote(null)
    try {
      const got = await job
      if (got.saved) { setSaved(got.saved); settled() }
      setNote(got.problem === null ? null : { text: got.problem, login: got.login })
      return got.saved !== null
    } catch (e: unknown) { setNote({ text: failureText(e), login: null }); return false }
    finally { setBusy(false) }
  }
  return { busy, note, setNote, setBusy, run, waiting: useWaiting(setNote) }
}

interface Acting {
  input: ForeignIn; anchor: string; signing: ReturnType<typeof useRun>; setSaved: (s: SavedForeign | null) => void
  /** The highest number the person chose to start over from (0: they did not). */
  over: number
}

/** The record signed last as storage holds it now, or false where one was signed elsewhere since. */
function lastHere({ input, anchor, setSaved }: Acting, over = 0): SavedForeign | null | false {
  const last = loadForeign(anchor)
  if (!foreignElsewhere(last, input.mine, over)) return last
  setSaved(last)
  return false
}

/** One gesture: the last record with `picks` applied, signed and sent. After "Start over", where a record
 * signed elsewhere stands, `picks` apply to nothing. Nothing is awaited before it. */
function signNext(at: Acting, picks: ForeignPicks, settled: () => void): Promise<boolean> {
  const { input, anchor, signing } = at
  if (!signing.busy && loginOld(input.me)) {
    // the fresh login in a pop-up first, then the same picks (RT-6.52 step 1b)
    return thenFresh(input, signing, (me) => signNext({ ...at, input: { ...input, me } }, picks, settled))
  }
  const last = signing.busy ? false : lastHere(at, at.over)
  if (last === false) return Promise.resolve(false)
  const signer = signerNow(input.me, input.view)
  if (!("key" in signer)) { signing.setNote(signer); return Promise.resolve(false) }
  const job = signForeign({
    api: input.api, anchor, signerKey: signer.key, rp: signer.rp, now: nowSec(), targets: targets(input),
    setting: foreignBox(foreignElsewhere(last, input.mine) ? null : last, picks).draft, last,
    stated: statedForeign(input.mine, nowSec()), waiting: signing.waiting(input.me),
  })
  return signing.run(job, settled)
}

/** Sends the record signed last, as it is, to the homes that lack it. */
function sendMissing(at: Acting): void {
  const last = lastHere(at)
  if (!last || nowSec() >= last.exp) return
  const { input, anchor, signing } = at
  void signing.run(sendRecord({
    api: input.api, record: last, homes: lacking(last, nowSec()), required: targets(input).required, keep: keep(anchor),
    patient: patient(anchor, signing.waiting(input.me)),
  }), () => {})
}

/** What this browser signed against what the agents state: nothing of it where a newer record exists, and no
 * "Renew" or "Send again" before the agents' list was read, which alone tells that. `dropped`: such a record
 * exists and the person started over, so what they pick replaces it. */
function shownFrom(
  last: SavedForeign | null, picks: ForeignPicks, { mine, over }: { mine: ForeignIn["mine"]; over: number }, now: number,
) {
  const elsewhere = foreignElsewhere(last, mine)
  const newer = foreignElsewhere(last, mine, over)
  const saved = elsewhere ? null : last
  const state = foreignBox(saved, newer ? NO_FOREIGN_PICKS : picks)
  const offered = offers(mine === undefined ? null : saved, state.pending, now)
  return { ...state, saved, newer, dropped: elsewhere && !newer, ...offered }
}

/** What may be done with the record without a new pick. */
function offers(sure: SavedForeign | null, pending: boolean, now: number): { renewable: boolean; missing: string[] } {
  if (sure === null) return { renewable: false, missing: [] }
  // an expired record is renewed too: picking what it says would be no change
  return { renewable: !pending, missing: now < sure.exp ? lacking(sure, now) : [] }
}

/** The page's foreign requests (ADR-045): what this browser signed, what is picked and not yet signed, and what
 * the buttons do. Where an agent states a newer record, nothing is shown as known and nothing is signed: the page
 * cannot show that record, so it never replaces it. */
export function useForeign(input: ForeignIn) {
  const anchor = input.me.anchor ?? ""
  const [saved, setSaved] = useSaved(anchor)
  const [picks, setPicks] = useState<ForeignPicks>(NO_FOREIGN_PICKS)
  const signing = useRun(setSaved)
  const [over, setOver] = useState(0)
  const now = Math.floor((input.now ?? Date.now()) / 1000)
  const view = shownFrom(saved, picks, { mine: input.mine, over }, now)
  const pick = (next: (was: ForeignPicks) => ForeignPicks): void => { setPicks(next); signing.setNote(null) }

  const at: Acting = { input, anchor, signing, setSaved, over }
  const reset = (): void => { setPicks(NO_FOREIGN_PICKS); setOver(0) }
  /** Signs `draft`, or with "renew" what was signed last. Read from storage at the click. */
  const sign = (wanted: "picked" | "renew"): Promise<boolean> =>
    signNext(at, wanted === "renew" ? NO_FOREIGN_PICKS : picks, reset)
  return {
    ...view, anchor, now, busy: signing.busy, note: signing.note, sign,
    pick: (def: ForeignLevel) => { pick((was) => ({ ...was, def })) },
    pickHome: (home: string, level: ForeignLevel | "") => { pick((was) => ({ ...was, homes: { ...was.homes, [home]: level } })) },
    take: (home: string, person: string) => {
      pick((was) => ({ ...was, removed: { ...was.removed, [home]: [...(was.removed[home] ?? []), person] } }))
    },
    discard: () => { reset(); signing.setNote(null) },
    startOver: () => { setOver(highestStated(input.mine)); pick(() => NO_FOREIGN_PICKS) },
    again: () => { sendMissing(at) },
    reload: () => { setSaved(loadForeign(anchor)) },
  }
}

export type Foreign = ReturnType<typeof useForeign>
