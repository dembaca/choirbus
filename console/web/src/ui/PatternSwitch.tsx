import { useState, type ReactNode } from "react"
import { TrustRefused, type AgentCard, type ConsoleApi, type KeysView } from "../api/types"
import { patternEnvelope } from "../trust/build"
import { loadPattern, savePattern, type SavedPattern } from "../trust/patternStore"
import { patternOf, type OwnPatterns } from "../trust/ownSettings"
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

/** What the switch signs with. */
export interface PatternBy { api: ConsoleApi; anchor: string; view: KeysView | null; cards?: AgentCard[]; own?: OwnPatterns }

/** Has the passkey sign the record, sends it and only then keeps it in this browser. */
export async function signPattern(by: PatternBy, home: string, pattern: Pattern, now: number,
  reviewers: boolean): Promise<SavedPattern> {
  const signer = followSignerOf(by.view, loadKey(by.anchor)?.cred ?? null, location.hostname)
  // a pattern has no form without a signature
  if (signer.key === null || signer.unsigned || by.anchor === "") throw new Error(signer.why ?? "This needs your passkey.")
  const iat = Math.max(now, (loadPattern(by.anchor, home)?.iat ?? 0) + 1, readNumber(by.own, home) + 1), until = iat + TERM_MAX
  // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
  const raw = await patternEnvelope({ signer: by.anchor, signerKey: signer.key, home, pattern, now: iat, until, rp: signer.rp, reviewers })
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

/** A line "label  Yes | No" of the two switches. */
function YesNo({ label, group, yes, onPick }: {
  label: string; group: string; yes: boolean | null; onPick: (yes: boolean) => void
}) {
  return (
    <>
      <span className="homes-pattern__label">{label}</span>
      <fieldset className="approvals-levels" aria-label={group}>
        <button type="button" aria-pressed={yes === true} onClick={() => { onPick(true) }}>Yes</button>
        <button type="button" aria-pressed={yes === false} onClick={() => { onPick(false) }}>No</button>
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

/** "Designated Coordinator" and "Designated Reviewers" of an own home, one signed record (RT-6.70 step 8);
 * `tasks` ("Accept tasks from") stands on the first line only with a coordinator. "Save with passkey" appears
 * once a switch differs from what stands and signs only once both have a value: an unknown "Designated
 * Coordinator" or "Designated Reviewers" is never signed as a guess. */
export function PatternSwitch({ home, by, tasks }: { home: string; by: PatternBy; tasks: ReactNode }) {
  const [picked, setPicked] = useState<Pattern | null>(null)
  const [pickedReviewers, setPickedReviewers] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const saved = loadPattern(by.anchor, home)
  const stated = patternStated(saved, by.cards, home, nowSec(), by.own)
  const reviewersStand = reviewersNow(saved, by.cards, home, nowSec(), by.own)
  const stands = readPattern(saved, by.own, home, nowSec())
  const shown = picked ?? stated
  const reviewers = pickedReviewers ?? reviewersStand
  const none = shown === "ad-hoc"
  const term = none || reviewers === true // the record ends what it says after its term
  const switched = shown !== stated || reviewers !== reviewersStand
  const chosen = shown !== null && reviewers !== null
  const save = async (): Promise<void> => {
    if (busy || shown === null || reviewers === null) return
    setBusy(true)
    setNote(null)
    try {
      await signPattern(by, home, shown, nowSec(), reviewers)
      setPicked(null)
      setPickedReviewers(null)
    } catch (e: unknown) {
      setNote({ text: failureText(e), login: e instanceof TrustRefused ? e.login : null })
    }
    setBusy(false)
  }
  return (
    <div className="homes-setting homes-pattern">
      <div className="homes-pattern__line">
        <YesNo label="Designated Coordinator" group={`Coordinator of ${home}`} yes={shown === null ? null : !none}
          onPick={(yes) => { setPicked(yes ? "coordinator" : "ad-hoc"); setNote(null) }} />
        {!switched && chosen && term && <Renew saved={saved} read={stands} busy={busy} onRenew={() => { void save() }} />}
        {!none && tasks}
      </div>
      <div className="homes-pattern__line">
        <YesNo label="Designated Reviewers" group={`Reviewers of ${home}`} yes={reviewers}
          onPick={(yes) => { setPickedReviewers(yes); setNote(null) }} />
        {reviewers === true && <ReviewerNames cards={by.cards} home={home} />}
      </div>
      {none && <OlderHosts hosts={olderHosts(by.cards, home)} />}
      {switched && <SaveRow term={term} disabled={busy || !chosen} onSave={() => { void save() }} />}
      <NoteLine note={note} />
    </div>
  )
}
