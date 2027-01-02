import { alone } from "../trust/alone"
import { useState, type ReactNode } from "react"
import { loginHref, SignedOutError } from "../api/http"
import { TrustRefused, type AgentCard, type ConsoleApi, type KeysView } from "../api/types"
import { patternEnvelope } from "../trust/build"
import { loadPattern, savePattern, type SavedPattern } from "../trust/patternStore"
import { patternOf, type OwnPatterns } from "../trust/ownSettings"
import { readOwnPatterns } from "./ownRead"
import { TERM_MAX, type Pattern } from "../trust/signedobj"
import type { LostHomes } from "./ownRead"
import { followSignerOf } from "./TrustFollow"
import { gated } from "./useMyAgents"
import { loadKey, NoteLine, nowSec, sender } from "./TrustParts"
import { RenewIcon, WarnIcon } from "./icons"
import type { Note } from "./useApprovals"
import { loginWindow, type Fresh } from "./freshLogin"
import { gestureText } from "./signRun"
import { listedIn, listNow } from "./stillListed"
import { useLeft } from "./useLeft"

/** The first release whose hosts count a home's pattern. */
const PATTERN_SINCE = [0, 134, 0] as const

/** Whether a release an agent states is before PATTERN_SINCE; none stated is older still. */
export function tooOld(version: string): boolean {
  const parts = version.replace(/^v/, "").split(".").map((p) => Number.parseInt(p, 10))
  const i = PATTERN_SINCE.findIndex((want, at) => (parts[at] || 0) !== want)
  return i >= 0 && (parts[i] || 0) < (PATTERN_SINCE[i] ?? 0)
}

const bare = (home: string): string => home.replace(/^~/, "")

/** The home's live agents whose host is too old to leave the coordinator out. */
export const olderHosts = (cards: AgentCard[] | undefined, home: string): AgentCard[] =>
  (cards ?? []).filter((c) => bare(c.home) === bare(home) && c.state !== "offline" && tooOld(c.version))

/** How long after signing this browser's own record counts before the agents' word: they need that long to
 * read it and state it. */
const SETTLE_SEC = 300

/** This browser's own copy counts before the read: newer than what was read back, still in term, and within the
 * settle. */
function ownCopyCounts(saved: SavedPattern | null, own: OwnPatterns, home: string, now: number): boolean {
  return saved !== null && saved.iat > readNumber(own, home) && now < saved.until && now - saved.iat < SETTLE_SEC
}

/** What the person's own record read back from the bus says (RT-6.52 step 10a): the record that counts, this
 * browser's own for SETTLE_SEC where that is newer than what was read; null where there is none or it ran out
 * (Coordinator Yes, Reviewers No); undefined where the read cannot tell (not yet, unreadable, in doubt). */
export function readPattern(saved: SavedPattern | null, own: OwnPatterns | undefined, home: string,
  now: number): SavedPattern | null | undefined {
  if (!own) return undefined
  const found = patternOf(own, bare(home))
  if (found.state === "doubt" || found.state === "unknown") return undefined
  const read = found.state === "in-force" && found.record.until > now ? found.record : null
  if (ownCopyCounts(saved, own, home, now)) return saved
  if (!read) return null
  return { pattern: read.pattern, iat: read.iat, until: read.until, ...(read.reviewers ? { reviewers: true } : {}) }
}

/** The number of the newest record read back, which the next one must be above: never of a record dated ahead whose
 * signature did not check (`patternsOf`). */
function readNumber(own: OwnPatterns | undefined, home: string): number {
  const found = own && patternOf(own, bare(home))
  if (found && "record" in found) return found.record.iat
  return found && "iat" in found ? found.iat : 0
}

/** What stands for a home: the record this browser signed, for SETTLE_SEC; then what its live agents on hosts
 * that know patterns state, those whose statement counts (`patternCounts`: the home owner's own; another owner's
 * never states `ad-hoc`); with none of them running, the signed record while its term runs. */
export const patternNow = (saved: SavedPattern | null, cards: AgentCard[] | undefined, home: string, now: number,
  own?: OwnPatterns): Pattern => patternStated(saved, cards, home, now, own) ?? "coordinator"

/** The home's live agents on hosts that know patterns, whose statement counts (`patternCounts`): the home
 * owner's own; another owner's never states `ad-hoc`. */
function tellingHosts(cards: AgentCard[] | undefined, home: string): AgentCard[] {
  return (cards ?? []).filter((c) => bare(c.home) === bare(home) && c.state !== "offline" && !tooOld(c.version)
    && c.patternCounts)
}

/** What the counting hosts say, with the signed record while its term runs where none of them runs. */
function hostsWord(telling: AgentCard[], kept: SavedPattern | null): Pattern | null {
  if (telling.length === 0) return kept?.pattern ?? null
  return telling.some((c) => c.pattern === "ad-hoc") ? "ad-hoc" : "coordinator"
}

/** `patternNow` without its default: null where neither this browser nor a counting host says. */
export function patternStated(saved: SavedPattern | null, cards: AgentCard[] | undefined, home: string,
  now: number, own?: OwnPatterns): Pattern | null {
  const read = readPattern(saved, own, home, now)
  if (read !== undefined) return read?.pattern ?? "coordinator"
  const kept = saved && now < saved.until ? saved : null
  if (kept && now - kept.iat < SETTLE_SEC) return kept.pattern
  return hostsWord(tellingHosts(cards, home), kept)
}

/** The home's live agents on hosts that know patterns whose statement counts and states the reviewers switch at
 * all: unlike `tellingHosts`, a host that says nothing of reviewers states nothing here. */
function statingReviewers(cards: AgentCard[] | undefined, home: string): AgentCard[] {
  return (cards ?? []).filter((c) => bare(c.home) === bare(home) && c.state !== "offline" && !tooOld(c.version)
    && c.patternCounts && typeof c.reviewers === "boolean")
}

/** This browser's own copy within the settle says the reviewers switch; null where it does not count. */
function ownReviewersNow(saved: SavedPattern | null, now: number): boolean | null {
  return saved !== null && now < saved.until && now - saved.iat < SETTLE_SEC ? saved.reviewers === true : null
}

/** What stands for "Designated Reviewers", by the rule of `patternNow`: this browser's own record for
 * SETTLE_SEC; then what the home's live agents state, those whose statement counts: one that says Yes wins, as
 * one `ad-hoc` does. null while none states it (none running, or all older): unknown, never No. */
export function reviewersNow(saved: SavedPattern | null, cards: AgentCard[] | undefined, home: string,
  now: number, own?: OwnPatterns): boolean | null {
  const read = readPattern(saved, own, home, now)
  if (read !== undefined) return read?.reviewers === true
  const copied = ownReviewersNow(saved, now)
  if (copied !== null) return copied
  const stated = statingReviewers(cards, home)
  return stated.length === 0 ? null : stated.some((c) => c.reviewers === true)
}

/** The home's agents that hold the reviewer role, one that ends it too. */
export const reviewersOf = (cards: AgentCard[] | undefined, home: string): AgentCard[] =>
  (cards ?? []).filter((c) => bare(c.home) === bare(home)
    && (c.roles?.reviewer?.state === "active" || c.roles?.reviewer?.state === "ending"))

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
const dayText = (sec: number): string => {
  const d = new Date(sec * 1000)
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()] ?? ""} ${d.getUTCFullYear()}`
}

/** What the switch signs with; `reread`: reads the own records anew (tests), else `readOwnPatterns` with the key
 * list read after the gesture. */
export interface PatternBy {
  api: ConsoleApi; anchor: string; view: KeysView | null; cards?: AgentCard[]; own?: OwnPatterns
  reread?: (keys: KeysView | null) => Promise<OwnPatterns | undefined>
  /** The homes whose newest pattern is by a passkey removed since (#1768). */
  lost?: LostHomes
  /** The same of "Accept tasks from", on the switch's line. */
  lostMandate?: LostHomes
  /** The login the records go under: where it is older than the 10 minutes, the fresh login's pop-up comes
   * before the passkey is asked for (#1383, #1812). */
  fresh?: Fresh
  /** Takes the key list where the passkey that signed is not on it any more. */
  onKeys?: (view: KeysView) => void
}

/** What the page showed of the own record at the click: a switch nobody picked is signed with its value read
 * back (`readPattern`), never with a guess; `iat`: the number in force at the click (`numberAt`), null where the
 * page read nothing. */
export interface Unpicked { pattern?: Pattern; reviewers?: boolean; iat: number | null }

/** The number of the record in force: this browser's own copy where `readPattern` counts it (SETTLE_SEC),
 * else the newest one read back from the bus; null where the read cannot tell. */
function numberAt(saved: SavedPattern | null, own: OwnPatterns | undefined, home: string, now: number): number | null {
  const stands = readPattern(saved, own, home, now)
  if (stands === undefined) { // in doubt the number still checks the second read (RT-6.70 step 8)
    const found = own && patternOf(own, bare(home))
    return found && found.state === "doubt" ? found.iat : null
  }
  return stands !== null && stands === saved ? saved.iat : readNumber(own, home)
}

/** Where the own record changed between the click and the send. */
export class PatternMoved extends Error {
  constructor() { super("Changed meanwhile: nothing was sent.") }
}

/** Where the own record could not be read again: nothing is sent on a record nobody read. */
export class PatternUnread extends Error {
  constructor() { super("Not sent: could not read the current setting.") }
}

/** What a save says where the console session ended (as the Asks page): the page goes to the login. */
const SESSION_ENDED = "Your console session ended: the page goes to the login. Nothing was sent."

/** The note of a failed save: a session that ended shows the way to the login. */
const failed = (e: unknown, tried: Parameters<typeof gestureText>[1]): Note => e instanceof SignedOutError
  ? { text: SESSION_ENDED, login: loginHref() }
  : { text: gestureText(e, tried), login: e instanceof TrustRefused ? e.login : null }

/** How long the second read may take before nothing is sent. */
const REREAD_MS = 10_000

async function reread(by: PatternBy, keys: KeysView | null): Promise<OwnPatterns | undefined> {
  // this call's complete answer only, judged with the key list read after the gesture
  const read = by.reread ?? (async (list: KeysView | null) => await readOwnPatterns(by.api, by.anchor, list))
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<never>((_ok, no) => { timer = setTimeout(() => { no(new PatternUnread()) }, REREAD_MS) })
  try {
    return await Promise.race([read(keys), late])
  } catch (e: unknown) {
    throw e instanceof SignedOutError ? e : new PatternUnread() // a session that ended says so, as elsewhere
  } finally {
    clearTimeout(timer)
  }
}

/** The second read cannot tell: none, a number smaller than at the click, or in doubt where the page co-signs a
 * switch nobody picked (with both picked only the number counts). */
function unreadAgain(own: OwnPatterns | undefined, now: SavedPattern | null | undefined, home: string,
  was: Unpicked, iat: number): boolean {
  const cosigned = was.pattern !== undefined || was.reviewers !== undefined
  return own === undefined || (now === undefined && cosigned) || readNumber(own, home) < iat
}

/** What the page co-signed must still stand in the second read: the pattern against the read's own default, the
 * reviewers against its own. */
function coSignedMoved(now: SavedPattern | null | undefined, was: Unpicked): boolean {
  return (was.pattern !== undefined && (now?.pattern ?? "coordinator") !== was.pattern)
    || (was.reviewers !== undefined && (now?.reviewers === true) !== was.reviewers)
}

/** Reads the own record again, after the gesture, with the key list read then (`afterGesture`): what the page
 * co-signed must still stand, and the number, also where both switches were picked (RT-6.70 step 8).
 * The number in force at the click is compared only with what the second read brings from the bus, never with
 * this browser's copy: a larger one changed meanwhile; a smaller one, or a read that fails, times out or cannot
 * tell, sends nothing either. */
async function stillStands(by: PatternBy, home: string, was: Unpicked, keys: KeysView | null): Promise<void> {
  // both picked where the page had read nothing: nothing co-signed, no number to compare
  if (was.pattern === undefined && was.reviewers === undefined && was.iat === null) return
  const own = await reread(by, keys)
  const now = own && readPattern(null, own, home, nowSec())
  if (was.iat === null || unreadAgain(own, now, home, was, was.iat)) throw new PatternUnread()
  if (readNumber(own, home) > was.iat) throw new PatternMoved()
  if (coSignedMoved(now, was)) throw new PatternMoved()
}

/** Between the gesture and the send the key list is read once, a 429 waited out (`listNow`): the passkey that
 * signed must still be on it (`listedIn`), and the same list judges the second read of the own record. */
async function afterGesture(by: PatternBy, key: string, home: string, unpicked: Unpicked | undefined): Promise<void> {
  const keys = await listNow(by.api)
  listedIn(keys, key, { onKeys: by.onKeys })
  if (unpicked) await stillStands(by, home, unpicked, keys)
}

/** What this browser signed for a home, null where the passkey that signed it was removed: that counts nowhere. */
export function patternKept(anchor: string, home: string, lost: LostHomes | undefined): SavedPattern | null {
  const saved = loadPattern(anchor, home)
  return saved !== null && saved.iat <= (lost?.get(home) ?? 0) ? null : saved
}

/** This browser's copy of the home's record that ended with the passkey that signed it, before its end, where it
 * said "No coordinator" or "Designated Reviewers": it can be signed anew. Only by a copy of that very record: an
 * older one does not say what ended. */
function endedWithKey({ anchor, lost }: PatternBy, home: string): SavedPattern | null {
  const saved = loadPattern(anchor, home)
  return saved !== null && (saved.pattern === "ad-hoc" || saved.reviewers === true) && saved.iat === lost?.get(home)
    && nowSec() < saved.until ? saved : null
}

/** Has the passkey sign the record, sends it and only then keeps it in this browser. `unpicked`: what of it the
 * person did not pick, checked against a fresh read between the gesture and the send. */
export async function signPattern(by: PatternBy, home: string, pattern: Pattern, now: number,
  reviewers: boolean, unpicked?: Unpicked): Promise<SavedPattern> {
  const signer = followSignerOf(by.view, loadKey(by.anchor)?.cred ?? null, location.hostname)
  // a pattern has no form without a signature
  if (signer.key === null || signer.unsigned || by.anchor === "") throw new Error(signer.why ?? "This needs your passkey.")
  const iat = Math.max(now, (loadPattern(by.anchor, home)?.iat ?? 0) + 1, readNumber(by.own, home) + 1,
    (by.lost?.get(home) ?? 0) + 1), until = iat + TERM_MAX
  // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
  const raw = await patternEnvelope({ signer: by.anchor, signerKey: signer.key, home, pattern, now: iat, until, rp: signer.rp, reviewers })
  const key = signer.key
  return alone(by.anchor, async () => {
    // after the gesture, never between the click and it
    await afterGesture(by, key, home, unpicked)
    await sender(by.api)(home, raw)
    const saved = { pattern, iat, until, ...(reviewers ? { reviewers } : {}) }
    savePattern(by.anchor, home, saved)
    return saved
  })
}

function OlderHosts({ hosts }: { hosts: AgentCard[] }) {
  if (hosts.length === 0) return null
  return (
    <div className="homes-older">
      <WarnIcon label="Older hosts" />
      <ul className="homes-people" aria-label="Older hosts">
        {hosts.map((c) => <li key={c.name} className="homes-person"><span>{c.displayName}</span><span>{c.version}</span></li>)}
      </ul>
    </div>
  )
}

/** A line "label  Yes | No" of the two switches; `hint`: `yes` is what was last seen, not read back, so it is
 * outlined, not pressed, and must be picked to be signed. Locked while a save runs. */
function YesNo({ label, group, yes, hint, busy, onPick }: {
  label: string; group: string; yes: boolean | null; hint: boolean; busy: boolean; onPick: (yes: boolean) => void
}) {
  const look = (on: boolean) => hint && yes === on ? "approvals-level--unset" : undefined
  return (
    <>
      <span className="homes-pattern__label">{label}</span>
      <fieldset className="approvals-levels" aria-label={group} disabled={busy}>
        <button type="button" aria-pressed={!hint && yes === true} className={look(true)} onClick={() => { onPick(true) }}>Yes</button>
        <button type="button" aria-pressed={!hint && yes === false} className={look(false)} onClick={() => { onPick(false) }}>No</button>
      </fieldset>
    </>
  )
}

/** Signs what stands anew, for another 90 days; `off` (#1812): not now. Its tooltip names the end only of a record
 * that has one in force ("No coordinator" or "Designated Reviewers"), else it says "Renew". Exported for its tests. */
export function Renew({ saved: own, read, busy, off, onRenew }: {
  saved: SavedPattern | null; read: SavedPattern | null | undefined; busy: boolean; off: boolean; onRenew: () => void
}) {
  const saved = read === undefined ? own : read
  const ends = (saved?.pattern === "ad-hoc" || saved?.reviewers) && nowSec() < saved.until ? saved.until : null
  return (
    <button type="button" className="homes-icon" aria-label="Renew"
      {...gated(off, busy, ends === null ? "Renew" : `until ${dayText(ends)}`)} onClick={onRenew}><RenewIcon /></button>
  )
}

/** The signature that is due, with its end where the record has one; `off` (#1812): not now. */
function SaveRow({ term, off, disabled, onSave }: { term: boolean; off: boolean; disabled: boolean; onSave: () => void }) {
  return (
    <div className="homes-pattern__save">
      {term && <span className="homes-note">until {dayText(nowSec() + TERM_MAX)}</span>}
      <button type="button" className="homes-primary" {...gated(off, disabled)} onClick={onSave}>Save with passkey</button>
    </div>
  )
}

function ReviewerNames({ cards, home }: { cards: AgentCard[] | undefined; home: string }) {
  return (
    <ul className="homes-people" aria-label={`Reviewers in ${home}`}>
      {reviewersOf(cards, home).map((c) => <li key={c.name} className="homes-person"><span>{c.displayName}</span></li>)}
    </ul>
  )
}

/** `hint`: a switch shows what was last seen, not read back (YesNo). */
interface Signs { pattern: Pattern | null; reviewers: boolean | null; unpicked: Unpicked; hint: { pattern: boolean; reviewers: boolean } }

/** What of the save the person did not pick, checked again after the gesture: each unpicked switch with the
 * value read back, and the number in force at the click. */
function unpickedOf(picked: Pattern | null, pickedReviewers: boolean | null, pattern: Pattern | null,
  reviewers: boolean | null, iat: number | null): Unpicked {
  return { iat, ...(picked === null && pattern !== null ? { pattern } : {}),
    ...(pickedReviewers === null && reviewers !== null ? { reviewers } : {}) }
}

/** What a save signs: the person's pick, else the value read back (`readPattern`); null where it must be picked.
 * `unpicked`: what of it the person did not pick, checked again after the gesture. */
function toSign(picked: Pattern | null, pickedReviewers: boolean | null, stands: SavedPattern | null | undefined,
  iat: number | null): Signs {
  const known = stands !== undefined
  const pattern = picked ?? (known ? stands?.pattern ?? "coordinator" : null)
  const reviewers = pickedReviewers ?? (known ? stands?.reviewers === true : null)
  const unpicked = unpickedOf(picked, pickedReviewers, pattern, reviewers, iat)
  return { pattern, reviewers, unpicked, hint: { pattern: picked === null && !known, reviewers: pickedReviewers === null && !known } }
}

/** What "Sign" signs anew after a removal (#1768): the record that ended, both its switches as this browser's copy of
 * that very record says (`endedWithKey`), so "Designated Reviewers" keeps its value; no switch is co-signed from the bus,
 * so only the key list is read again after the gesture. */
function signAgain(ended: SavedPattern): { pattern: Pattern; reviewers: boolean; unpicked?: Unpicked } {
  return { pattern: ended.pattern, reviewers: ended.reviewers === true }
}

const REMOVED_TEXT = (r: SavedPattern): string =>
  `${[r.pattern === "ad-hoc" ? "No coordinator" : "", r.reviewers ? "Designated Reviewers" : ""].filter(Boolean).join(", ")}: passkey removed`

/** Beside the first switch, where the record that said "No coordinator" or "Designated Reviewers" holds no more since
 * the passkey that signed it was removed. `picked`: another choice than what stands is to be saved. */
function SignRemoved({ home, ended, picked, off, busy, sign }: {
  home: string; ended: SavedPattern | null; picked: boolean; off: boolean; busy: boolean; sign: (ended: SavedPattern) => void
}) {
  if (picked || ended === null) return null
  return (
    <span className="approvals-buttons">
      <span className="approvals-ends">{REMOVED_TEXT(ended)}</span>
      <button type="button" className="homes-primary" aria-label={`Sign: ${REMOVED_TEXT(ended).replace(/: passkey removed$/, "")} in ${home}`}
        {...gated(off, busy)} onClick={() => { sign(ended) }}>Sign</button>
    </span>
  )
}

/** What the two switches show and what a save signs, at one moment for all of them: at the 5-minute mark they agree. */
function switchState(by: PatternBy, home: string, picked: Pattern | null, pickedReviewers: boolean | null) {
  const saved = patternKept(by.anchor, home, by.lost)
  const now = nowSec()
  const stated = patternStated(saved, by.cards, home, now, by.own)
  const reviewersStand = reviewersNow(saved, by.cards, home, now, by.own)
  const stands = readPattern(saved, by.own, home, now)
  const shown = picked ?? stated
  const reviewers = pickedReviewers ?? reviewersStand
  const { pattern: signs, reviewers: signsReviewers, unpicked, hint } = toSign(picked, pickedReviewers, stands,
    numberAt(saved, by.own, home, now))
  const none = shown === "ad-hoc"
  return {
    saved, stands, shown, reviewers, signs, signsReviewers, unpicked, hint, none,
    term: none || reviewers === true, // the record ends what it says after its term
    switched: shown !== stated || reviewers !== reviewersStand,
    chosen: signs !== null && signsReviewers !== null,
  }
}

/** The coordinator line: the switch, its renew and sign-again beside it, and the tasks. */
function CoordinatorLine({ home, shown, none, hint, busy, off, saved, stands, switched, chosen, term, tasks, by, setPicked, setNote, save }: {
  home: string; shown: Pattern | null; none: boolean; hint: { pattern: boolean; reviewers: boolean }
  busy: boolean; off: boolean; saved: SavedPattern | null; stands: SavedPattern | null | undefined
  switched: boolean; chosen: boolean; term: boolean; tasks: ReactNode; by: PatternBy
  setPicked: (p: Pattern | null) => void; setNote: (n: Note | null) => void
  save: (again?: SavedPattern) => Promise<void>
}) {
  return (
    <div className="homes-pattern__line">
      <YesNo label="Designated Coordinator" group={`Coordinator of ${home}`} yes={shown === null ? null : !none}
        hint={hint.pattern} busy={busy} onPick={(yes) => { setPicked(yes ? "coordinator" : "ad-hoc"); setNote(null) }} />
      {!switched && chosen && term && <Renew saved={saved} read={stands} busy={busy} off={off} onRenew={() => { void save() }} />}
      <SignRemoved home={home} ended={endedWithKey(by, home)} picked={switched} off={off} busy={busy} sign={(ended) => { void save(ended) }} />
      {!none && tasks}
    </div>
  )
}

/** The reviewers line: the switch and, where Yes stands, the names of the home's reviewers. */
function ReviewersLine({ home, reviewers, hint, busy, by, setPickedReviewers, setNote }: {
  home: string; reviewers: boolean | null; hint: { pattern: boolean; reviewers: boolean }; busy: boolean
  by: PatternBy; setPickedReviewers: (r: boolean | null) => void; setNote: (n: Note | null) => void
}) {
  return (
    <div className="homes-pattern__line">
      <YesNo label="Designated Reviewers" group={`Reviewers of ${home}`} yes={reviewers}
        hint={hint.reviewers} busy={busy} onPick={(yes) => { setPickedReviewers(yes); setNote(null) }} />
      {reviewers === true && <ReviewerNames cards={by.cards} home={home} />}
    </div>
  )
}

/** "Designated Coordinator" and "Designated Reviewers" of an own home, one signed record (RT-6.70 step 8);
 * `tasks` ("Accept tasks from") stands on the first line only with a coordinator. "Save with passkey" appears
 * once a switch differs from what stands and signs only once both have a value: a switch nobody picked is signed
 * only with the value read back from the bus (`readPattern`); the hosts' word or this browser's older copy is a
 * hint, never signed. Between the gesture and the send the key list and the record are read again: changed,
 * nothing is sent. `noRight` (#1812): the home's settings may not be saved now, so a record that ends after its
 * term cannot be set or renewed until they may; the way back to a coordinator without reviewers is not disabled,
 * but the bus refuses it too until an agent of hers runs there. A login older than 10 minutes gets its fresh one
 * in the pop-up before the passkey is asked for; a page left meanwhile sends nothing. While a save runs, the fresh
 * login's pop-up included, the switches are locked. */
export function PatternSwitch({ home, by, tasks, noRight }: { home: string; by: PatternBy; tasks: ReactNode; noRight?: boolean }) {
  const [picked, setPicked] = useState<Pattern | null>(null)
  const [pickedReviewers, setPickedReviewers] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const left = useLeft()
  const { saved, stands, shown, reviewers, signs, signsReviewers, unpicked, hint, none, term, switched, chosen } =
    switchState(by, home, picked, pickedReviewers)
  const off = noRight === true // a record with a term is not set or renewed; the way back is not disabled (#1812)
  const save = async (again?: SavedPattern): Promise<void> => {
    const what = again ? signAgain(again) : { pattern: signs, reviewers: signsReviewers, unpicked }
    if (busy || what.pattern === null || what.reviewers === null) return
    setNote(null)
    const win = await loginWindow(by.api, by.fresh, left, { setBusy, setNote })
    if (win === null) return
    const { byClick, began } = win
    try {
      await signPattern(by, home, what.pattern, nowSec(), what.reviewers, what.unpicked)
      setPicked(null)
      setPickedReviewers(null)
    } catch (e: unknown) {
      setNote(failed(e, { byClick, ms: Date.now() - began }))
    }
    setBusy(false)
  }
  return (
    <div className="homes-setting homes-pattern">
      <CoordinatorLine home={home} shown={shown} none={none} hint={hint} busy={busy} off={off} saved={saved}
        stands={stands} switched={switched} chosen={chosen} term={term} tasks={tasks} by={by}
        setPicked={setPicked} setNote={setNote} save={save} />
      <ReviewersLine home={home} reviewers={reviewers} hint={hint} busy={busy} by={by}
        setPickedReviewers={setPickedReviewers} setNote={setNote} />
      {none && <OlderHosts hosts={olderHosts(by.cards, home)} />}
      {switched && <SaveRow term={term} off={term && off} disabled={busy || !chosen} onSave={() => { void save() }} />}
      <NoteLine note={note} />
    </div>
  )
}
