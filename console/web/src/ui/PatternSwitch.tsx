import { useState, type ReactNode } from "react"
import { loginHref, SignedOutError } from "../api/http"
import { TrustRefused, type AgentCard, type ConsoleApi, type KeysView } from "../api/types"
import { patternEnvelope } from "../trust/build"
import { loadPattern, savePattern, type SavedPattern } from "../trust/patternStore"
import { patternOf, type OwnPatterns } from "../trust/ownSettings"
import { readOwnPatterns } from "./ownRead"
import { TERM_MAX, type Pattern } from "../trust/signedobj"
import { followSignerOf } from "./TrustFollow"
import { failureText, loadKey, NoteLine, nowSec, sender } from "./TrustParts"
import { RenewIcon, WarnIcon } from "./icons"
import type { Note } from "./useApprovals"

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

/** What the person's own record read back from the bus says (RT-6.52 step 10a): the record that counts, this
 * browser's own for SETTLE_SEC where that is newer than what was read; null where there is none or it ran out
 * (Coordinator Yes, Reviewers No); undefined where the read cannot tell (not yet, unreadable, in doubt). */
export function readPattern(saved: SavedPattern | null, own: OwnPatterns | undefined, home: string,
  now: number): SavedPattern | null | undefined {
  if (!own) return undefined
  const found = patternOf(own, bare(home))
  if (found.state === "doubt" || found.state === "unknown") return undefined
  const read = found.state === "in-force" && found.record.until > now ? found.record : null
  if (saved && saved.iat > readNumber(own, home) && now < saved.until && now - saved.iat < SETTLE_SEC) return saved
  if (!read) return null
  return { pattern: read.pattern, iat: read.iat, until: read.until, ...(read.reviewers ? { reviewers: true } : {}) }
}

/** The number of the newest record read back, which the next one must be above. */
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

/** `patternNow` without its default: null where neither this browser nor a counting host says. */
export function patternStated(saved: SavedPattern | null, cards: AgentCard[] | undefined, home: string,
  now: number, own?: OwnPatterns): Pattern | null {
  const read = readPattern(saved, own, home, now)
  if (read !== undefined) return read?.pattern ?? "coordinator"
  const kept = saved && now < saved.until ? saved : null
  if (kept && now - kept.iat < SETTLE_SEC) return kept.pattern
  const telling = (cards ?? []).filter((c) => bare(c.home) === bare(home) && c.state !== "offline" && !tooOld(c.version)
    && c.patternCounts)
  if (telling.length === 0) return kept?.pattern ?? null
  return telling.some((c) => c.pattern === "ad-hoc") ? "ad-hoc" : "coordinator"
}

/** What stands for "Designated Reviewers", by the rule of `patternNow`: this browser's own record for
 * SETTLE_SEC; then what the home's live agents state, those whose statement counts: one that says Yes wins, as
 * one `ad-hoc` does. null while none states it (none running, or all older): unknown, never No. */
export function reviewersNow(saved: SavedPattern | null, cards: AgentCard[] | undefined, home: string,
  now: number, own?: OwnPatterns): boolean | null {
  const read = readPattern(saved, own, home, now)
  if (read !== undefined) return read?.reviewers === true
  if (saved && now < saved.until && now - saved.iat < SETTLE_SEC) return saved.reviewers === true
  const stated = (cards ?? []).filter((c) => bare(c.home) === bare(home) && c.state !== "offline" && !tooOld(c.version)
    && c.patternCounts && typeof c.reviewers === "boolean")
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

/** What the switch signs with; `reread`: reads the own records anew (tests), else `readOwnPatterns`. */
export interface PatternBy {
  api: ConsoleApi; anchor: string; view: KeysView | null; cards?: AgentCard[]; own?: OwnPatterns
  reread?: () => Promise<OwnPatterns | undefined>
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
const failed = (e: unknown): Note => e instanceof SignedOutError ? { text: SESSION_ENDED, login: loginHref() }
  : { text: failureText(e), login: e instanceof TrustRefused ? e.login : null }

/** How long the second read may take before nothing is sent. */
const REREAD_MS = 10_000

async function reread(by: PatternBy): Promise<OwnPatterns | undefined> {
  const read = by.reread ?? (async () => await readOwnPatterns(by.api, by.anchor)) // this call's complete answer only
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<never>((_ok, no) => { timer = setTimeout(() => { no(new PatternUnread()) }, REREAD_MS) })
  try {
    return await Promise.race([read(), late])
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

/** Reads the own record again, after the gesture: what the page co-signed must still stand, and the number, also
 * where both switches were picked (RT-6.70 step 8).
 * The number in force at the click is compared only with what the second read brings from the bus, never with
 * this browser's copy: a larger one changed meanwhile; a smaller one, or a read that fails, times out or cannot
 * tell, sends nothing either. */
async function stillStands(by: PatternBy, home: string, was: Unpicked): Promise<void> {
  // both picked where the page had read nothing: nothing co-signed, no number to compare
  if (was.pattern === undefined && was.reviewers === undefined && was.iat === null) return
  const own = await reread(by)
  const now = own && readPattern(null, own, home, nowSec())
  if (was.iat === null || unreadAgain(own, now, home, was, was.iat)) throw new PatternUnread()
  if (readNumber(own, home) > was.iat) throw new PatternMoved()
  if (was.pattern !== undefined && (now?.pattern ?? "coordinator") !== was.pattern) throw new PatternMoved()
  if (was.reviewers !== undefined && (now?.reviewers === true) !== was.reviewers) throw new PatternMoved()
}

/** Has the passkey sign the record, sends it and only then keeps it in this browser. `unpicked`: what of it the
 * person did not pick, checked against a fresh read between the gesture and the send. */
export async function signPattern(by: PatternBy, home: string, pattern: Pattern, now: number,
  reviewers: boolean, unpicked?: Unpicked): Promise<SavedPattern> {
  const signer = followSignerOf(by.view, loadKey(by.anchor)?.cred ?? null, location.hostname)
  // a pattern has no form without a signature
  if (signer.key === null || signer.unsigned || by.anchor === "") throw new Error(signer.why ?? "This needs your passkey.")
  const iat = Math.max(now, (loadPattern(by.anchor, home)?.iat ?? 0) + 1, readNumber(by.own, home) + 1), until = iat + TERM_MAX
  // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
  const raw = await patternEnvelope({ signer: by.anchor, signerKey: signer.key, home, pattern, now: iat, until, rp: signer.rp, reviewers })
  // after the gesture, never between the click and it
  if (unpicked) await stillStands(by, home, unpicked)
  await sender(by.api)(home, raw)
  const saved = { pattern, iat, until, ...(reviewers ? { reviewers } : {}) }
  savePattern(by.anchor, home, saved)
  return saved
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
 * outlined, not pressed, and must be picked to be signed. */
function YesNo({ label, group, yes, hint, onPick }: {
  label: string; group: string; yes: boolean | null; hint: boolean; onPick: (yes: boolean) => void
}) {
  const look = (on: boolean) => hint && yes === on ? "approvals-level--unset" : undefined
  return (
    <>
      <span className="homes-pattern__label">{label}</span>
      <fieldset className="approvals-levels" aria-label={group}>
        <button type="button" aria-pressed={!hint && yes === true} className={look(true)} onClick={() => { onPick(true) }}>Yes</button>
        <button type="button" aria-pressed={!hint && yes === false} className={look(false)} onClick={() => { onPick(false) }}>No</button>
      </fieldset>
    </>
  )
}

/** Signs what stands anew, for another 90 days. */
function Renew({ saved: own, read, busy, onRenew }: {
  saved: SavedPattern | null; read: SavedPattern | null | undefined; busy: boolean; onRenew: () => void
}) {
  const saved = read === undefined ? own : read
  const ends = (saved?.pattern === "ad-hoc" || saved?.reviewers) && nowSec() < saved.until ? saved.until : null
  return (
    <button type="button" className="homes-icon" aria-label="Renew" title={ends === null ? "Renew" : `until ${dayText(ends)}`}
      disabled={busy} onClick={onRenew}><RenewIcon /></button>
  )
}

/** The signature that is due, with its end where the record has one. */
function SaveRow({ term, disabled, onSave }: { term: boolean; disabled: boolean; onSave: () => void }) {
  return (
    <div className="homes-pattern__save">
      {term && <span className="homes-note">until {dayText(nowSec() + TERM_MAX)}</span>}
      <button type="button" className="homes-primary" disabled={disabled} onClick={onSave}>Save with passkey</button>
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

/** What a save signs: the person's pick, else the value read back (`readPattern`); null where it must be picked.
 * `unpicked`: what of it the person did not pick, checked again after the gesture. */
function toSign(picked: Pattern | null, pickedReviewers: boolean | null, stands: SavedPattern | null | undefined,
  iat: number | null): Signs {
  const known = stands !== undefined
  const pattern = picked ?? (known ? stands?.pattern ?? "coordinator" : null)
  const reviewers = pickedReviewers ?? (known ? stands?.reviewers === true : null)
  const unpicked: Unpicked = { iat, ...(picked === null && pattern !== null ? { pattern } : {}),
    ...(pickedReviewers === null && reviewers !== null ? { reviewers } : {}) }
  return { pattern, reviewers, unpicked, hint: { pattern: picked === null && !known, reviewers: pickedReviewers === null && !known } }
}

/** "Designated Coordinator" and "Designated Reviewers" of an own home, one signed record (RT-6.70 step 8);
 * `tasks` ("Accept tasks from") stands on the first line only with a coordinator. "Save with passkey" appears
 * once a switch differs from what stands and signs only once both have a value: a switch nobody picked is signed
 * only with the value read back from the bus (`readPattern`); the hosts' word or this browser's older copy is a
 * hint, never signed. Between the gesture and the send the record is read again: changed, nothing is sent. */
export function PatternSwitch({ home, by, tasks }: { home: string; by: PatternBy; tasks: ReactNode }) {
  const [picked, setPicked] = useState<Pattern | null>(null)
  const [pickedReviewers, setPickedReviewers] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const saved = loadPattern(by.anchor, home)
  const now = nowSec() // one moment for all of them: at the 5-minute mark they agree
  const stated = patternStated(saved, by.cards, home, now, by.own)
  const reviewersStand = reviewersNow(saved, by.cards, home, now, by.own)
  const stands = readPattern(saved, by.own, home, now)
  const shown = picked ?? stated
  const reviewers = pickedReviewers ?? reviewersStand
  const { pattern: signs, reviewers: signsReviewers, unpicked, hint } = toSign(picked, pickedReviewers, stands,
    numberAt(saved, by.own, home, now))
  const none = shown === "ad-hoc"
  const term = none || reviewers === true // the record ends what it says after its term
  const switched = shown !== stated || reviewers !== reviewersStand
  const chosen = signs !== null && signsReviewers !== null
  const save = async (): Promise<void> => {
    if (busy || signs === null || signsReviewers === null) return
    setBusy(true)
    setNote(null)
    try {
      await signPattern(by, home, signs, nowSec(), signsReviewers, unpicked)
      setPicked(null)
      setPickedReviewers(null)
    } catch (e: unknown) {
      setNote(failed(e))
    }
    setBusy(false)
  }
  return (
    <div className="homes-setting homes-pattern">
      <div className="homes-pattern__line">
        <YesNo label="Designated Coordinator" group={`Coordinator of ${home}`} yes={shown === null ? null : !none}
          hint={hint.pattern} onPick={(yes) => { setPicked(yes ? "coordinator" : "ad-hoc"); setNote(null) }} />
        {!switched && chosen && term && <Renew saved={saved} read={stands} busy={busy} onRenew={() => { void save() }} />}
        {!none && tasks}
      </div>
      <div className="homes-pattern__line">
        <YesNo label="Designated Reviewers" group={`Reviewers of ${home}`} yes={reviewers}
          hint={hint.reviewers} onPick={(yes) => { setPickedReviewers(yes); setNote(null) }} />
        {reviewers === true && <ReviewerNames cards={by.cards} home={home} />}
      </div>
      {none && <OlderHosts hosts={olderHosts(by.cards, home)} />}
      {switched && <SaveRow term={term} disabled={busy || !chosen} onSave={() => { void save() }} />}
      <NoteLine note={note} />
    </div>
  )
}
