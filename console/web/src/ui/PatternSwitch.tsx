import { alone } from "../trust/alone"
import { useState, type ReactNode } from "react"
import { TrustRefused, type AgentCard, type ConsoleApi, type KeysView } from "../api/types"
import { patternEnvelope } from "../trust/build"
import { loadPattern, savePattern, type SavedPattern } from "../trust/patternStore"
import { TERM_MAX, type Pattern } from "../trust/signedobj"
import type { LostHomes } from "./ownRead"
import { followSignerOf } from "./TrustFollow"
import { gated } from "./useMyAgents"
import { loadKey, NoteLine, nowSec, sender } from "./TrustParts"
import { Crown, RenewIcon, WarnIcon } from "./icons"
import type { Note } from "./useApprovals"
import { freshFirst, popsUp, type Fresh } from "./freshLogin"
import { gestureText } from "./signRun"
import { stillListed } from "./stillListed"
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

/** What stands for a home: the record this browser signed, for SETTLE_SEC; then what its live agents on hosts
 * that know patterns state, those whose statement counts (`patternCounts`: the home owner's own; another owner's
 * never states `ad-hoc`); with none of them running, the signed record while its term runs. */
export function patternNow(saved: SavedPattern | null, cards: AgentCard[] | undefined, home: string, now: number): Pattern {
  const kept = saved && now < saved.until ? saved : null
  if (kept && now - kept.iat < SETTLE_SEC) return kept.pattern
  const telling = (cards ?? []).filter((c) => bare(c.home) === bare(home) && c.state !== "offline" && !tooOld(c.version)
    && c.patternCounts)
  if (telling.length === 0) return kept?.pattern ?? "coordinator"
  return telling.some((c) => c.pattern === "ad-hoc") ? "ad-hoc" : "coordinator"
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
const dayText = (sec: number): string => {
  const d = new Date(sec * 1000)
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()] ?? ""} ${d.getUTCFullYear()}`
}

/** What the switch signs with. */
export interface PatternBy { api: ConsoleApi; anchor: string; view: KeysView | null; cards?: AgentCard[]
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

/** What this browser signed for a home, null where the passkey that signed it was removed: that counts nowhere. */
export function patternKept(anchor: string, home: string, lost: LostHomes | undefined): SavedPattern | null {
  const saved = loadPattern(anchor, home)
  return saved !== null && saved.iat <= (lost?.get(home) ?? 0) ? null : saved
}

/** Whether "No coordinator" ended in the home with the passkey that signed it, before its end: it can be signed anew.
 * Only by a copy of that very record: an older one does not say what ended. */
function endedWithKey({ anchor, lost }: PatternBy, home: string): boolean {
  const saved = loadPattern(anchor, home)
  return saved?.pattern === "ad-hoc" && saved.iat === lost?.get(home) && nowSec() < saved.until
}

/** Has the passkey sign the record, sends it and only then keeps it in this browser. */
export async function signPattern(by: PatternBy, home: string, pattern: Pattern, now: number): Promise<SavedPattern> {
  const signer = followSignerOf(by.view, loadKey(by.anchor)?.cred ?? null, location.hostname)
  // a pattern has no form without a signature
  if (signer.key === null || signer.unsigned || by.anchor === "") throw new Error(signer.why ?? "This needs your passkey.")
  const iat = Math.max(now, (loadPattern(by.anchor, home)?.iat ?? 0) + 1, (by.lost?.get(home) ?? 0) + 1), until = iat + TERM_MAX
  // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
  const raw = await patternEnvelope({ signer: by.anchor, signerKey: signer.key, home, pattern, now: iat, until, rp: signer.rp })
  return alone(by.anchor, async () => {
    await stillListed(by.api, signer.key as string, { onKeys: by.onKeys })
    await sender(by.api)(home, raw)
    const saved = { pattern, iat, until }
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

/** Beside "Coordinator", which holds since the passkey that signed "No coordinator" was removed. `picked`: another
 * choice than what stands is to be saved. */
function SignRemoved({ home, by, picked, off, busy, sign }: { home: string; by: PatternBy; picked: boolean; off: boolean; busy: boolean; sign: () => void }) {
  if (picked || !endedWithKey(by, home)) return null
  return (
    <span className="approvals-buttons">
      <span className="approvals-ends">No coordinator: passkey removed</span>
      <button type="button" className="homes-primary" aria-label={`Sign: No coordinator in ${home}`} {...gated(off, busy)} onClick={sign}>Sign</button>
    </span>
  )
}

/** "👑 Coordinator / No coordinator" of an own home; `tasks` ("Accept tasks from") stands on its line only with a
 * coordinator. "Save with passkey" appears once the switch differs from what stands. `noRight` (#1812): the home's
 * settings may not be saved now, so "No coordinator" cannot be set or renewed until they may; the way back to
 * a coordinator, which ends that record, is not disabled, but the bus refuses it too until an agent of hers
 * runs there. A login older than 10 minutes gets its fresh one in the pop-up before the passkey is asked for;
 * a page left meanwhile sends nothing. While a save runs, the fresh login's pop-up included, the switch is
 * locked: what is signed is what stands there. */
export function PatternSwitch({ home, by, tasks, noRight }: { home: string; by: PatternBy; tasks: ReactNode; noRight?: boolean }) {
  const [picked, setPicked] = useState<Pattern | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const left = useLeft()
  const saved = patternKept(by.anchor, home, by.lost)
  const stands = patternNow(saved, by.cards, home, nowSec())
  const shown = picked ?? stands
  const none = shown === "ad-hoc"
  const off = noRight === true // "No coordinator" is not set or renewed; the way back is not disabled (#1812)
  const ends = saved?.pattern === "ad-hoc" && nowSec() < saved.until ? saved.until : null
  const save = async (pattern = shown): Promise<void> => {
    if (busy) return
    setNote(null)
    const byClick = !popsUp(by.fresh)
    if (!await freshFirst(by.api, by.fresh, { setBusy, setNote }) || left()) return
    setBusy(true)
    const began = Date.now()
    try {
      await signPattern(by, home, pattern, nowSec())
      setPicked(null)
    } catch (e: unknown) {
      setNote({ text: gestureText(e, { byClick, ms: Date.now() - began }), login: e instanceof TrustRefused ? e.login : null })
    }
    setBusy(false)
  }
  const option = (value: Pattern, label: ReactNode) => (
    <button type="button" aria-pressed={shown === value} onClick={() => { setPicked(value); setNote(null) }}>{label}</button>
  )
  return (
    <div className="homes-setting homes-pattern">
      <div className="homes-pattern__line">
        <fieldset className="approvals-levels" aria-label={`Coordinator of ${home}`} disabled={busy}>
          {option("coordinator", <><Crown /> Coordinator</>)}
          {option("ad-hoc", "No coordinator")}
        </fieldset>
        {none && shown === stands && (
          <button type="button" className="homes-icon" aria-label="Renew"
            {...gated(off, busy, ends === null ? "Renew" : `until ${dayText(ends)}`)} onClick={() => { void save() }}><RenewIcon /></button>
        )}
        <SignRemoved home={home} by={by} picked={shown !== stands} off={off} busy={busy} sign={() => { void save("ad-hoc") }} />
        {!none && tasks}
      </div>
      {none && <OlderHosts hosts={olderHosts(by.cards, home)} />}
      {shown !== stands && (
        <div className="homes-pattern__save">
          {none && <span className="homes-note">until {dayText(nowSec() + TERM_MAX)}</span>}
          <button type="button" className="homes-primary" {...gated(none && off, busy)}
            onClick={() => { void save() }}>Save with passkey</button>
        </div>
      )}
      <NoteLine note={note} />
    </div>
  )
}
