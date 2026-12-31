// The rows of the dialog that signs the settings without a signature (RT-6.64 step 8): which settings wait, what each
// row says, and its one gesture.
import type { ConsoleApi, HomesAnswer, KeysView, MemberHome, Operator } from "../api/types"
import { loadFollows, type SavedFollow } from "../trust/followStore"
import type { SavedForeign } from "../trust/foreignStore"
import type { ForeignLevel } from "../trust/signedobj"
import type { KeyState } from "../trust/unsigned"
import { approvalHomes } from "./approvalsSign"
import { anchorNames, approvedAfter, FOREIGN_NAMES, settingOfRecord } from "./foreignState"
import { FOREIGN_LABEL } from "./ForeignRequests"
import { loginOld } from "./freshLogin"
import { NO_ANSWER_TEXT } from "../trust/limit"
import { SentStopping, StaleLogin, UnsureStopping, type SignItem } from "./signRun"
import { FOLLOW_LABEL, followLook, followSays, signFollow } from "./TrustFollow"
import { nowSec } from "./TrustParts"
import { signerNow } from "./useApprovals"
import type { Foreign } from "./useForeign"

export interface SignAllIn {
  api: ConsoleApi; me: Operator; data: HomesAnswer | null; view: KeysView | null; keys: KeyState
  follows: Record<string, SavedFollow>; foreign: Foreign
  /** The person's own records are being read: a newer follow than the kept one may still come. */
  reads?: boolean
  /** Told the person as `/v1/me` answered after a fresh login in the pop-up (freshLogin.ts). */
  onMe: ((me: Operator) => void) | undefined
}

/** The page as it is at a row's gesture: the login may be a newer one than when the rows were listed. `tried`: the
 * foreign requests' records this dialog signed itself, by number, each with the number of the one its row shows: where
 * the homes did not take it, the row still stands for it. */
export interface Page extends SignAllIn { tried: Map<number, number> }
type Read = () => Page

/** What is asked between a row's gesture and the sending: `read` throws where the page is another person's by then,
 * whose login would send it; `check` where the setting is not the row's any more. */
const beforeSending = (read: Read, check: () => void) => (): void => { read(); check() }

/** Throws where the login is too old for the console's route: asked before the gesture, so none is spent. */
function refuseOldLogin(me: Operator): void {
  if (loginOld(me)) throw new StaleLogin()
}

interface FollowRow { home: MemberHome; choice: SavedFollow; check: () => void }

/** One "Accept tasks from": the follow as this browser sent it, signed anew for the full term. */
async function signOne({ api, me, view }: SignAllIn, row: FollowRow): Promise<number> {
  refuseOldLogin(me)
  const signer = signerNow(me, view)
  if (!("key" in signer)) throw new Error(signer.text)
  const got = await signFollow({ ...row, api, anchor: me.anchor ?? "", signerKey: signer.key, rp: signer.rp, now: nowSec() })
  return got.until
}

/** Whether a follow would hold for the home if it were signed. */
const wouldHold = (home: MemberHome, s: SavedFollow, now: number): boolean =>
  home.state !== "retired" && followLook(s, home.owner_anchor, now).value === "Coordinator"

/** A follow's line: all that is signed with it. */
function followLine(home: MemberHome, s: SavedFollow, names: Record<string, string>): SignItem["lines"][number] {
  const [text, ...more] = followSays(s, names[home.owner] ?? s.owner)
  return { home: home.name, text, more }
}

function followItems(i: SignAllIn, now: number, read: Read): SignItem[] {
  return (i.reads ? [] : i.data?.member ?? []).flatMap((home) => {
    const s = i.follows[home.name]
    if (!s?.unsigned || !wouldHold(home, s, now)) return []
    return [{
      id: `follow ${home.name}`, what: FOLLOW_LABEL, lines: [followLine(home, s, i.data?.names ?? {})],
      on: false, until: null, seen: JSON.stringify(s), sign: (check) => signOne(read(), { home, choice: s, check: beforeSending(read, check) }),
    }]
  })
}

/** The foreign requests' record: signed whole. A home that did not take it stays named in the box, with "Send
 * again"; only one that no home took counts as refused. */
async function signRequests(read: Read, check: () => void): Promise<number> {
  const { me, foreign, tried } = read()
  refuseOldLogin(me)
  const before = foreign.kept()?.iat ?? 0
  const { saved, problem, login, end } = await foreign.signLast({ check, person: () => { read() } })
  if (saved !== null) tried.set(saved.iat, tried.get(before) ?? before)
  if (login !== null || end === "login_stale") throw new StaleLogin()
  // #1910: no answer in time or the console's limit ends the run. A record some home took stays signed — its other
  // homes stand in the box with "Send again" — and no next gesture starts by itself; one no home took is asked again.
  if (end === "no-answer" || end === "rate") {
    if (saved !== null && saved.took.length > 0) throw new SentStopping(saved.until, problem ?? NO_ANSWER_TEXT)
    throw new UnsureStopping(problem ?? NO_ANSWER_TEXT)
  }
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

/** Whether the foreign requests' record still waits for a signature that the homes take. */
const waits = (saved: SavedForeign | null, now: number, tried: Page["tried"]): saved is SavedForeign =>
  saved !== null && now < saved.until && (saved.unsigned === true || tried.has(saved.iat))

function foreignItems(i: Page, now: number, read: Read): SignItem[] {
  const { saved } = i.foreign
  if (i.data === null || !waits(saved, now, i.tried)) return []
  const lines = foreignLines(i.foreign, i.data)
  return [{
    id: "foreign", what: FOREIGN_LABEL, lines, seen: JSON.stringify([i.tried.get(saved.iat) ?? saved.iat, lines]),
    on: saved.took.length > 0, until: saved.until, sign: (check) => signRequests(read, check),
  }]
}

const allItems = (i: Page, now: number, read: Read): SignItem[] => [...followItems(i, now, read), ...foreignItems(i, now, read)]

/** What this browser sent without a signature and a passkey can sign now: nothing before the first one. */
export const dueItems = (i: SignAllIn, now: number): SignItem[] => {
  const page = { ...i, tried: new Map<number, number>() }
  return i.keys === "key" ? allItems(page, now, () => page) : []
}

/** The same rows as storage holds the settings at this moment: the page's own state may lag behind another tab. A
 * passkey that went meanwhile is for the gesture to say. */
export function storedItems(read: Read): SignItem[] {
  const i = read()
  const saved = i.foreign.kept()
  const foreign = { ...i.foreign, saved, base: settingOfRecord(saved) }
  return allItems({ ...i, foreign, follows: loadFollows(i.me.anchor ?? "") }, nowSec(), read)
}
