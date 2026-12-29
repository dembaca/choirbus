import { useState, type ReactNode } from "react"
import { TrustRefused, type AgentCard, type ConsoleApi, type KeysView } from "../api/types"
import { patternEnvelope } from "../trust/build"
import { loadPattern, savePattern, type SavedPattern } from "../trust/patternStore"
import { TERM_MAX, type Pattern } from "../trust/signedobj"
import { followSignerOf } from "./TrustFollow"
import { failureText, loadKey, NoteLine, nowSec, sender } from "./TrustParts"
import { Crown, WarnIcon } from "./icons"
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

/** What stands for a home: the record this browser signed while it runs, else what the agents state. */
export function patternNow(saved: SavedPattern | null, cards: AgentCard[] | undefined, home: string, now: number): Pattern {
  if (saved && now < saved.until) return saved.pattern
  return (cards ?? []).some((c) => bare(c.home) === bare(home) && c.state !== "offline" && c.pattern === "ad-hoc")
    ? "ad-hoc" : "coordinator"
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
const dayText = (sec: number): string => {
  const d = new Date(sec * 1000)
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()] ?? ""} ${d.getUTCFullYear()}`
}

/** What the switch signs with. */
export interface PatternBy { api: ConsoleApi; anchor: string; view: KeysView | null; cards?: AgentCard[] }

/** Has the passkey sign the record, sends it and only then keeps it in this browser. */
export async function signPattern(by: PatternBy, home: string, pattern: Pattern, now: number): Promise<SavedPattern> {
  const signer = followSignerOf(by.view, loadKey(by.anchor)?.cred ?? null, location.hostname)
  // a pattern has no form without a signature
  if (signer.key === null || signer.unsigned || by.anchor === "") throw new Error(signer.why ?? "This needs your passkey.")
  const iat = Math.max(now, (loadPattern(by.anchor, home)?.iat ?? 0) + 1), until = iat + TERM_MAX
  // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
  const raw = await patternEnvelope({ signer: by.anchor, signerKey: signer.key, home, pattern, now: iat, until, rp: signer.rp })
  await sender(by.api)(home, raw)
  const saved = { pattern, iat, until }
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

/** "👑 Coordinator / No coordinator" of an own home; `tasks` ("Accept tasks from") stands on its line only with a
 * coordinator. "Save with passkey" appears once the switch differs from what stands. */
export function PatternSwitch({ home, by, tasks }: { home: string; by: PatternBy; tasks: ReactNode }) {
  const [saved, setSaved] = useState(() => loadPattern(by.anchor, home))
  const [picked, setPicked] = useState<Pattern | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const stands = patternNow(saved, by.cards, home, nowSec())
  const shown = picked ?? stands
  const none = shown === "ad-hoc"
  const save = async (): Promise<void> => {
    if (busy) return
    setBusy(true)
    setNote(null)
    try {
      setSaved(await signPattern(by, home, shown, nowSec()))
      setPicked(null)
    } catch (e: unknown) {
      setNote({ text: failureText(e), login: e instanceof TrustRefused ? e.login : null })
    }
    setBusy(false)
  }
  const option = (value: Pattern, label: ReactNode) => (
    <button type="button" aria-pressed={shown === value} onClick={() => { setPicked(value); setNote(null) }}>{label}</button>
  )
  return (
    <div className="homes-setting homes-pattern">
      <div className="homes-pattern__line">
        <fieldset className="approvals-levels" aria-label={`Coordinator of ${home}`}>
          {option("coordinator", <><Crown /> Coordinator</>)}
          {option("ad-hoc", "No coordinator")}
        </fieldset>
        {!none && tasks}
      </div>
      {none && <OlderHosts hosts={olderHosts(by.cards, home)} />}
      {shown !== stands && (
        <div className="homes-pattern__save">
          {none && <span className="homes-note">until {dayText(nowSec() + TERM_MAX)}</span>}
          <button type="button" className="homes-primary" disabled={busy} onClick={() => { void save() }}>Save with passkey</button>
        </div>
      )}
      <NoteLine note={note} />
    </div>
  )
}
