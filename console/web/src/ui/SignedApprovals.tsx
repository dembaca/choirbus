import { useEffect, useState } from "react"
import type { AgentCard, ConsoleApi, HomesAnswer, KeysView, MyAgent, Operator } from "../api/types"
import { lacking, loadApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { APPROVAL_LEVELS, type ApprovalLevel } from "../trust/signedobj"
import { approvalHomes, sendAgain, signApprovals, targetsOf, type SignResult } from "./approvalsSign"
import { TrustPanel } from "./Trust"
import { followSignerOf } from "./TrustFollow"
import { failureText, loadKey } from "./TrustParts"

// The box's title and the selector's label, each here alone.
export const BOX_TITLE = "Default Settings"
export const DEFAULT_LABEL = "Require Signed Approvals"

export const LEVEL_NAMES: Record<ApprovalLevel, string> = { all: "All", most: "All but routine", host: "Host only", none: "Off" }

/** The three approval classes and the levels at which each needs a signature (the amendment's table). */
const CLASSES: { name: string; example: string; signed: readonly ApprovalLevel[] }[] = [
  { name: "Routine", example: "issues, CI", signed: ["all"] },
  { name: "Impact", example: "merge, release, deploy", signed: ["all", "most"] },
  { name: "Host", example: "your machine, deletions", signed: ["all", "most", "host"] },
]

export const OFF_QUESTION = "Turn signing off?"
export const OFF_WARNING = "Be aware that anyone with access to your Mattermost account can approve as you without a second authentication factor."

/** What holds by this browser's knowledge at `now` (seconds): its last record while it runs, else nothing ("All"). */
export function holding(saved: SavedApprovals | null, now: number): SavedApprovals | null {
  return saved !== null && now < saved.until ? saved : null
}

const nowSec = (): number => Math.floor(Date.now() / 1000)
const day = (sec: number): string => new Date(sec * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" })

function useSaved(anchor: string): [SavedApprovals | null, (s: SavedApprovals | null) => void] {
  const [saved, setSaved] = useState<SavedApprovals | null>(() => loadApprovals(anchor))
  // another tab of this browser signed: what this one shows and renews follows
  useEffect(() => {
    const read = (): void => { setSaved(loadApprovals(anchor)) }
    window.addEventListener("storage", read)
    return () => { window.removeEventListener("storage", read) }
  }, [anchor])
  return [saved, setSaved]
}

export function OffDialog({ onCancel, onConfirm }: { onCancel: () => void; onConfirm: () => void }) {
  return (
    <div className="approvals-scrim" onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel() } }}>
      <section className="approvals-ask" role="alertdialog" aria-modal="true" aria-labelledby="approvals-off" aria-describedby="approvals-off-text">
        <h3 id="approvals-off">{OFF_QUESTION}</h3>
        <p id="approvals-off-text">{OFF_WARNING}</p>
        <div className="approvals-buttons">
          <button type="button" autoFocus onClick={onCancel}>Cancel</button>
          <button type="button" className="homes-primary" onClick={onConfirm}>Turn off</button>
        </div>
      </section>
    </div>
  )
}

interface BoxProps {
  api: ConsoleApi; me: Operator; data: HomesAnswer; cards?: AgentCard[]
  /** The person's own agents signed in now (`GET /v1/my-agents`): their homes must take the record. */
  mine?: readonly MyAgent[] | null
  now?: number
}

interface Note { text: string; login: string | null }

const oldLogin = (me: Operator): Note | null => me.loginFreshUntil !== undefined && Date.now() >= me.loginFreshUntil
  ? { text: "Your login is older than 10 minutes: sign in again, then sign.", login: me.freshLogin ?? null } : null

/** The passkey to sign with, or why none can. */
function signerNow(me: Operator, view: KeysView | null): { key: string; rp: string } | Note {
  const signer = followSignerOf(view, loadKey(me.anchor ?? "")?.cred ?? null, location.hostname)
  return signer.key === null ? { text: signer.why ?? "", login: null } : { key: signer.key, rp: signer.rp }
}

type Signing = BoxProps & { view: KeysView | null }

const targets = ({ data, mine = null }: Signing) => targetsOf(approvalHomes(data), mine)

/** A record of `level`, signed now, keeping the homes' own levels this browser signed last. */
function signNew(props: Signing, level: ApprovalLevel, last: SavedApprovals | null): Promise<SignResult> | Note {
  const signer = signerNow(props.me, props.view)
  if (!("key" in signer)) return signer
  return signApprovals({
    api: props.api, anchor: props.me.anchor ?? "", signerKey: signer.key, rp: signer.rp, now: nowSec(), last,
    level, homes: holding(last, nowSec())?.homes ?? [], targets: targets(props),
  })
}

/** What a click starts: a level, "renew" (what this browser signed last, signed anew) or "again" (the last
 * record to the homes that lack it: as it is while it may be sent, after that signed anew). */
type Wanted = ApprovalLevel | "renew" | "again"

/** Whether a kept record settles the level picked on the page: not after "Send again", which sends what was
 * signed before and leaves a pick that is not signed yet. */
export const settlesPick = (wanted: Wanted): boolean => wanted !== "again"

function start(props: Signing, wanted: Wanted, last: SavedApprovals | null): Promise<SignResult> | Note | null {
  if (wanted === "again") return startAgain(props, last)
  if (wanted !== "renew") return signNew(props, wanted, last)
  const level = holding(last, nowSec())?.default
  return level === undefined ? null : signNew(props, level, last) // null: nothing left to renew
}

/** "Send again": the last record to the homes that lack it, as it is while it may be sent, after that signed anew. */
function startAgain(props: Signing, last: SavedApprovals | null): Promise<SignResult> | Note {
  if (last === null || nowSec() >= last.exp) return signNew(props, holding(last, nowSec())?.default ?? "all", last)
  return sendAgain({ api: props.api, anchor: props.me.anchor ?? "", last, now: nowSec(), targets: targets(props) })
}

/** One signing or sending at a time. Read from storage at the click, so a tab that was left open never signs
 * what another has replaced. */
function useSigning(props: Signing, setSaved: (s: SavedApprovals | null) => void, done: () => void) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)

  const run = async (job: Promise<SignResult>, settled: () => void): Promise<void> => {
    setBusy(true)
    setNote(null)
    try {
      const got = await job
      // once kept, the record counts as signed; the homes that lack it stay listed with "Send again"
      if (got.saved) { setSaved(got.saved); settled() }
      setNote(got.problem === null ? null : { text: got.problem, login: got.login })
    } catch (e: unknown) { setNote({ text: failureText(e), login: null }) }
    setBusy(false)
  }
  const sign = (wanted: Wanted): void => {
    if (busy) return
    const stale = oldLogin(props.me)
    if (stale) { setNote(stale); return }
    const last = loadApprovals(props.me.anchor ?? "")
    const job = start(props, wanted, last)
    if (job === null) setSaved(last)
    else if (job instanceof Promise) void run(job, settlesPick(wanted) ? done : () => {})
    else setNote(job)
  }
  return { busy, note, sign, clear: () => { setNote(null) } }
}

/** What the box shows: what holds, the level selected, whether it waits for a signature and whether signing it
 * asks first. Where nothing holds here, picking "All" is a change too: it withdraws what another browser signed. */
export function boxState(saved: SavedApprovals | null, picked: ApprovalLevel | null, now: number) {
  const held = holding(saved, now)
  const base = held?.default ?? "all"
  const level = picked ?? base
  const pending = picked !== null && (picked !== base || held === null)
  return { held, base, level, pending, asks: pending && level === "none" && base !== "none" }
}

/** The box's state and what its buttons do. */
function useApprovals(props: BoxProps & { view: KeysView | null }) {
  const anchor = props.me.anchor ?? ""
  const [saved, setSaved] = useSaved(anchor)
  const [picked, setPicked] = useState<ApprovalLevel | null>(null)
  const [asking, setAsking] = useState(false)
  const signing = useSigning(props, setSaved, () => { setPicked(null) })
  const now = Math.floor((props.now ?? Date.now()) / 1000)
  const state = boxState(saved, picked, now)
  return {
    ...state, anchor, asking, missing: saved === null ? [] : lacking(saved, now), busy: signing.busy, note: signing.note,
    pick: (l: ApprovalLevel) => { setPicked(l); signing.clear() },
    discard: () => { setPicked(null); signing.clear() },
    sign: () => { if (state.asks) setAsking(true); else signing.sign(state.level) },
    confirmOff: () => { setAsking(false); signing.sign("none") },
    cancelOff: () => { setAsking(false) },
    renew: () => { signing.sign("renew") },
    again: () => { signing.sign("again") },
  }
}

type State = ReturnType<typeof useApprovals>

function Head({ a }: { a: State }) {
  const loose = a.held !== null && [a.held.default, ...a.held.homes.map((h) => h.level)].some((l) => l !== "all")
  return (
    <div className="homes-card__head">
      <div className="homes-card__title"><h2>{BOX_TITLE}</h2></div>
      {a.anchor !== "" && (
        <div className="approvals-buttons">
          {loose && !a.pending && a.held && <span className="homes-note">until {day(a.held.until)}</span>}
          {a.held !== null && !a.pending && <button type="button" disabled={a.busy} onClick={a.renew}>Renew</button>}
          {a.pending && (
            <>
              <button type="button" disabled={a.busy} onClick={a.discard}>Discard</button>
              <button type="button" className="homes-primary" disabled={a.busy} onClick={a.sign}>Sign</button>
            </>
          )}
        </div>
      )}
    </div>
  )
}

function Setting({ a }: { a: State }) {
  return (
    <div className="approvals-body">
      <div className="approvals-row">
        <span>{DEFAULT_LABEL}</span>
        <fieldset className="approvals-levels" aria-label={DEFAULT_LABEL} disabled={a.busy}>
          {APPROVAL_LEVELS.map((l) => (
            <button key={l} type="button" aria-pressed={a.level === l} onClick={() => { a.pick(l) }}>{LEVEL_NAMES[l]}</button>
          ))}
        </fieldset>
        {a.pending && a.level !== a.base && <span className="approvals-moves">{LEVEL_NAMES[a.base]} → {LEVEL_NAMES[a.level]}</span>}
      </div>
      <div className="approvals-row">
        <span>Approval classes</span>
        <ul className="approvals-classes" aria-live="polite">
          {CLASSES.map((c) => {
            const signed = c.signed.includes(a.level)
            return (
              <li key={c.name} aria-label={`${c.name}: ${signed ? "signature needed" : "no signature"}`} data-signed={signed}>
                <span aria-hidden="true">{signed ? "✔" : "–"}</span> {c.name}: <span className="homes-note">e.g. {c.example}</span>
              </li>
            )
          })}
        </ul>
      </div>
    </div>
  )
}

function Box(props: BoxProps) {
  const [view, setView] = useState<KeysView | null>(null)
  const a = useApprovals({ ...props, view })
  return (
    <section className="homes-card approvals" aria-label={BOX_TITLE}>
      <Head a={a} />
      {a.anchor !== "" && <Setting a={a} />}
      {a.missing.length > 0 && (
        <div className="approvals-missing" role="status">
          <span>Not updated: {a.missing.join(", ")}</span>
          <button type="button" disabled={a.busy} onClick={a.again}>Send again</button>
        </div>
      )}
      {a.note && (
        <p className="homes-note homes-card__note" role="status">{a.note.text}{a.note.login && <> <a href={a.note.login}>Sign in again</a></>}</p>
      )}
      <div className="homes-card__body">
        <TrustPanel api={props.api} me={props.me} cards={props.cards} homes={approvalHomes(props.data)} onKeys={setView} />
      </div>
      {a.asking && <OffDialog onCancel={a.cancelOff} onConfirm={a.confirmOff} />}
    </section>
  )
}

/** "Default Settings" on the Manage page (ADR-025's amendment of 2026-12-23, point 11; #1379, RT-6.52 step 1b):
 * the default setting for all homes, signed with a passkey, and the person's passkeys. For a person who owns a
 * home or belongs to one. Keyed by the anchor, which arrives after the first paint. */
export function SignedApprovals(props: BoxProps) {
  if (approvalHomes(props.data).length === 0) return null // nothing of theirs to send for
  return <Box key={props.me.anchor ?? ""} {...props} />
}
