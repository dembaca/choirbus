import { useEffect, useRef, useState } from "react"
import type { ConsoleApi, HomesAnswer, KeysView, MemberHome, Operator } from "../api/types"
import type { SavedFollow } from "../trust/followStore"
import type { ForeignLevel } from "../trust/signedobj"
import { firstKeyCame, type KeyState } from "../trust/unsigned"
import { approvalHomes } from "./approvalsSign"
import { anchorNames, approvedAfter, FOREIGN_NAMES } from "./foreignState"
import { FOREIGN_LABEL } from "./ForeignRequests"
import { signRows, StaleLogin, startOf, type SignItem, type SignRun } from "./signRun"
import { FOLLOW_LABEL, followLook, signFollow } from "./TrustFollow"
import { nowSec } from "./TrustParts"
import { signerNow, type Note } from "./useApprovals"
import { FRESH_NOTES, loginOld, otherPerson, said, thenFresh } from "./freshLogin"
import type { Foreign } from "./useForeign"

export interface SignAllIn {
  api: ConsoleApi; me: Operator; data: HomesAnswer | null; view: KeysView | null; keys: KeyState
  follows: Record<string, SavedFollow>; foreign: Foreign
  /** Told the person as `/v1/me` answered after a fresh login in the pop-up (freshLogin.ts). */
  onMe: ((me: Operator) => void) | undefined
}

/** The page as it is at a row's gesture: the login may be a newer one than when the rows were listed. */
type Read = () => SignAllIn

/** Throws where the login is too old for the console's route: asked before the gesture, so none is spent. */
function refuseOldLogin(me: Operator): void {
  if (loginOld(me)) throw new StaleLogin()
}

/** One "Accept tasks from": the follow as this browser sent it, signed anew for the full term. */
async function signOne({ api, me, view }: SignAllIn, home: MemberHome, s: SavedFollow): Promise<number> {
  refuseOldLogin(me)
  const signer = signerNow(me, view)
  if (!("key" in signer)) throw new Error(signer.text)
  const got = await signFollow({ api, anchor: me.anchor ?? "", signerKey: signer.key, rp: signer.rp, home, choice: s, now: nowSec() })
  return got.until
}

/** Whether a follow would hold for the home if it were signed. */
const wouldHold = (home: MemberHome, s: SavedFollow, now: number): boolean =>
  home.state !== "retired" && followLook(s, home.owner_anchor, now).value === "Coordinator"

function followItems(i: SignAllIn, now: number, read: Read): SignItem[] {
  return (i.data?.member ?? []).flatMap((home) => {
    const s = i.follows[home.name]
    if (!s?.unsigned || !wouldHold(home, s, now)) return []
    return [{
      id: `follow ${home.name}`, what: FOLLOW_LABEL, lines: [{ home: home.name, text: "Coordinator" }],
      on: false, until: null, sign: () => signOne(read(), home, s),
    }]
  })
}

/** The foreign requests' record: signed whole. A home that did not take it stays named in the box, with "Send
 * again"; only one that no home took counts as refused. */
async function signRequests({ me, foreign }: SignAllIn): Promise<number> {
  refuseOldLogin(me)
  const { saved, problem, login } = await foreign.signLast()
  if (login !== null) throw new StaleLogin()
  if (saved === null || saved.took.length === 0) throw new Error(problem ?? "Nothing was sent.")
  return saved.until
}

/** "People I approve: Bob Smith" */
function levelText(level: ForeignLevel, names: string[]): string {
  const text = FOREIGN_NAMES[level]
  return level === "nobody" || names.length === 0 ? text : `${text}: ${names.join(", ")}`
}

/** A home's line: its level and the persons approved there. */
function foreignLines(foreign: Foreign, data: HomesAnswer): SignItem["lines"] {
  const name = anchorNames(data)
  const open = (home: string): boolean => data.owned.some((h) => h.name === home && h.public)
  return approvedAfter(foreign.base, approvalHomes(data), open)
    .map(({ home, level, people }) => ({ home, text: levelText(level, people.map(name)) }))
}

function foreignItems(i: SignAllIn, now: number, read: Read): SignItem[] {
  const { saved } = i.foreign
  if (i.data === null || !saved?.unsigned || now >= saved.until) return []
  return [{
    id: "foreign", what: FOREIGN_LABEL, lines: foreignLines(i.foreign, i.data),
    on: saved.took.length > 0, until: saved.until, sign: () => signRequests(read()),
  }]
}

/** What this browser sent without a signature and a passkey can sign now: nothing before the first one. */
export function dueItems(i: SignAllIn, now: number, read: Read = () => i): SignItem[] {
  return i.keys === "key" ? [...followItems(i, now, read), ...foreignItems(i, now, read)] : []
}

/** What a row's gesture works with: the page as rendered last, with `by`, the person the dialog signs as and their
 * newest login. A gesture never goes on for another person than the dialog was opened by. */
function useReading(i: SignAllIn) {
  const latest = useRef(i)
  latest.current = i
  const by = useRef(i.me)
  const read: Read = () => {
    if (otherPerson(by.current, latest.current.me)) throw new Error(FRESH_NOTES.other)
    return { ...latest.current, me: by.current }
  }
  return { by, read }
}

/** The dialog over the settings without a signature: it opens right after the first passkey was added and at the
 * box's "Sign", never by itself on a later visit. */
export function useSignAll(i: SignAllIn) {
  const [run, setRun] = useState<SignRun | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const { by, read } = useReading(i)
  const items = dueItems(i, i.foreign.now, read)
  const opened = useRef(0) // counts the openings: a gesture or a pop-up that ends after "Later" shows nothing
  const working = useRef(false) // `busy` before the page is drawn again: a second click starts nothing
  const begin = (next: SignRun | null): void => { opened.current += 1; setNote(null); setRun(next) }
  const open = (): void => {
    if (items.length === 0) return
    by.current = i.me
    begin(startOf(items))
  }
  const was = useRef(i.keys)
  useEffect(() => {
    if (firstKeyCame(was.current, i.keys)) open()
    was.current = i.keys
  }, [i.keys])
  const later = (): void => { begin(null) }

  /** The click: the open rows, after a fresh login in a pop-up where the login is too old (RT-6.52 step 1b). */
  const go = (from: SignRun): Promise<boolean> => {
    const mine = opened.current
    const isOpen = (): boolean => opened.current === mine
    const rows = async (me: Operator, byClick: boolean): Promise<boolean> => {
      if (!isOpen()) return false // "Later" while the pop-up was open
      by.current = me
      setBusy(true)
      await signRows(from, (next) => { if (isOpen()) setRun(next); return isOpen() }, { byClick })
      return true
    }
    const old = loginOld(i.me)
    if (!old && !from.stale) return rows(i.me, true)
    const say = (n: Note | null): void => { if (isOpen()) setNote(n) }
    // `force`: the server refused a login that the page held fresh
    return thenFresh({ ...i, force: !old }, { setBusy, setNote: say }, (me) => rows(me, false))
  }
  const sign = (): void => {
    if (run === null || working.current) return
    if (otherPerson(by.current, i.me)) { setNote(said("other")); return }
    working.current = true
    setNote(null)
    void go(run).finally(() => { working.current = false; setBusy(false) })
  }
  return { due: items.length, run, busy, note, open, act: { sign, later } }
}

export type SignAll = ReturnType<typeof useSignAll>
