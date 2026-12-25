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
import { signerNow } from "./useApprovals"
import { loginOld } from "./freshLogin"
import type { Foreign } from "./useForeign"

export interface SignAllIn {
  api: ConsoleApi; me: Operator; data: HomesAnswer | null; view: KeysView | null; keys: KeyState
  follows: Record<string, SavedFollow>; foreign: Foreign
}

/** Throws where the login is too old for the console's route: asked before the gesture, so none is spent. */
function refuseOldLogin(me: Operator): void {
  if (loginOld(me)) throw new StaleLogin(me.freshLogin ?? "/login?fresh=1")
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

function followItems(i: SignAllIn, now: number): SignItem[] {
  return (i.data?.member ?? []).flatMap((home) => {
    const s = i.follows[home.name]
    if (!s?.unsigned || !wouldHold(home, s, now)) return []
    return [{
      id: `follow ${home.name}`, what: FOLLOW_LABEL, lines: [{ home: home.name, text: "Coordinator" }],
      on: false, until: null, sign: () => signOne(i, home, s),
    }]
  })
}

/** The foreign requests' record: signed whole. A home that did not take it stays named in the box, with "Send
 * again"; only one that no home took counts as refused. */
async function signRequests({ me, foreign }: SignAllIn): Promise<number> {
  refuseOldLogin(me)
  const { saved, problem, login } = await foreign.signLast()
  if (login !== null) throw new StaleLogin(login)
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

function foreignItems(i: SignAllIn, now: number): SignItem[] {
  const { saved } = i.foreign
  if (i.data === null || !saved?.unsigned || now >= saved.until) return []
  return [{
    id: "foreign", what: FOREIGN_LABEL, lines: foreignLines(i.foreign, i.data),
    on: saved.took.length > 0, until: saved.until, sign: () => signRequests(i),
  }]
}

/** What this browser sent without a signature and a passkey can sign now: nothing before the first one. */
export function dueItems(i: SignAllIn, now: number): SignItem[] {
  return i.keys === "key" ? [...followItems(i, now), ...foreignItems(i, now)] : []
}

/** The dialog over the settings without a signature: it opens right after the first passkey was added and at the
 * box's "Sign", never by itself on a later visit. */
export function useSignAll(i: SignAllIn) {
  const [run, setRun] = useState<SignRun | null>(null)
  const [busy, setBusy] = useState(false)
  const items = dueItems(i, i.foreign.now)
  const opened = useRef(0) // counts the openings: a gesture that ends after "Later" shows nothing
  const open = (): void => {
    if (items.length === 0) return
    opened.current += 1
    setRun(startOf(items))
  }
  const was = useRef(i.keys)
  useEffect(() => {
    if (firstKeyCame(was.current, i.keys)) open()
    was.current = i.keys
  }, [i.keys])
  const later = (): void => { opened.current += 1; setRun(null) }
  const sign = (): void => {
    if (run === null || busy) return
    const mine = opened.current
    const show = (next: SignRun): boolean => {
      const shown = opened.current === mine
      if (shown) setRun(next)
      return shown
    }
    setBusy(true)
    void signRows(run, show).finally(() => { setBusy(false) })
  }
  return { due: items.length, run, busy, open, act: { sign, later } }
}

export type SignAll = ReturnType<typeof useSignAll>
