import { useEffect, useState } from "react"
import type { AgentCard, ConsoleApi, HomesAnswer, KeysView, MyAgent, Operator } from "../api/types"
import { loadApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { APPROVAL_LEVELS, type ApprovalLevel } from "../trust/signedobj"
import { approvalHomes, signApprovals, targetsOf } from "./approvalsSign"
import { TrustPanel } from "./Trust"
import { followSignerOf } from "./TrustFollow"
import { failureText, loadKey } from "./TrustParts"

// The box's title and the selector's label, each here alone.
export const BOX_TITLE = "Signed Approvals"
export const DEFAULT_LABEL = "Default setting"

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

/** The passkey to sign with, or why the click asks for none: an old login, or no passkey. */
function signerNow(me: Operator, view: KeysView | null): { key: string; rp: string } | Note {
  if (me.loginFreshUntil !== undefined && Date.now() >= me.loginFreshUntil) {
    return { text: "Your login is older than 10 minutes: sign in again, then sign.", login: me.freshLogin ?? null }
  }
  const signer = followSignerOf(view, loadKey(me.anchor ?? "")?.cred ?? null, location.hostname)
  return signer.key === null ? { text: signer.why ?? "", login: null } : { key: signer.key, rp: signer.rp }
}

type Signing = BoxProps & { view: KeysView | null }

/** Signs `level` and says what came of it: the record as kept, and the line to show where a home was not reached. */
async function signed({ api, me, data, mine = null }: Signing, level: ApprovalLevel, last: SavedApprovals | null,
  signer: { key: string; rp: string }): Promise<{ saved: SavedApprovals | null; note: Note | null }> {
  try {
    const got = await signApprovals({
      api, anchor: me.anchor ?? "", signerKey: signer.key, rp: signer.rp, now: nowSec(), last,
      level, homes: holding(last, nowSec())?.homes ?? [], targets: targetsOf(approvalHomes(data), mine),
    })
    return { saved: got.saved, note: got.problem === null ? null : { text: got.problem, login: got.login } }
  } catch (e: unknown) { return { saved: null, note: { text: failureText(e), login: null } } }
}

/** One signing: of `level`, or, to renew, of what this browser signed last. Read from storage at the click,
 * so a tab that was left open never signs what another has replaced. */
function useSigning(props: Signing, setSaved: (s: SavedApprovals | null) => void, done: () => void) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<Note | null>(null)

  const sign = async (wanted: ApprovalLevel | "renew"): Promise<void> => {
    if (busy) return
    const last = loadApprovals(props.me.anchor ?? "")
    const level = wanted === "renew" ? holding(last, nowSec())?.default : wanted
    if (level === undefined) { setSaved(last); return } // nothing left to renew
    const signer = signerNow(props.me, props.view)
    if (!("key" in signer)) { setNote(signer); return }
    setBusy(true) // one gesture at a time
    setNote({ text: "Waiting for your passkey…", login: null })
    const got = await signed(props, level, last, signer)
    if (got.saved) setSaved(got.saved)
    // a home that was not reached keeps the change pending, so it can be signed again
    if (got.note === null) done()
    setNote(got.note)
    setBusy(false)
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
  const state = boxState(saved, picked, Math.floor((props.now ?? Date.now()) / 1000))
  return {
    ...state, anchor, asking, busy: signing.busy, note: signing.note,
    pick: (l: ApprovalLevel) => { setPicked(l); signing.clear() },
    discard: () => { setPicked(null); signing.clear() },
    sign: () => { if (state.asks) setAsking(true); else void signing.sign(state.level) },
    confirmOff: () => { setAsking(false); void signing.sign("none") },
    cancelOff: () => { setAsking(false) },
    renew: () => { void signing.sign("renew") },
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

/** "Signed Approvals" on the Manage page (ADR-025's amendment of 2026-12-23, point 11; #1379, RT-6.52 step 1b):
 * the default setting for all homes, signed with a passkey, and the person's passkeys. For a person who owns a
 * home or belongs to one. Keyed by the anchor, which arrives after the first paint. */
export function SignedApprovals(props: BoxProps) {
  if (approvalHomes(props.data).length === 0) return null // nothing of theirs to send for
  return <Box key={props.me.anchor ?? ""} {...props} />
}
