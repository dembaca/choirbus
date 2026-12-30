// The question before a passkey is removed (#1768, RT-6.55 step 5): what ends with it, home by home, and the way to
// sign those settings with another passkey first. Removal is final, so it comes last and only once all are signed.
import { Fragment, useEffect, useRef, useState } from "react"
import type { ConsoleApi, PersonKey } from "../api/types"
import { grouped, type Part } from "./removal"
import { itemsOf, otherKey, readRemoval, targetsOfReading, type Reading } from "./removalSign"
import { signRows, startOf, type SignRow, type SignRun } from "./signRun"
import { CHANGED_TEXT } from "./standing"
import { NoteLine } from "./TrustParts"
import type { Note } from "./useApprovals"
import { useLeft } from "./useLeft"

const READING_MS = 2_000, EVERY_MS = 30_000

/** Runs `then` with a fresh login: at once where the login is fresh, else after the pop-up. */
export type Gate = (then: () => void, force?: boolean) => void

export interface RemoveKeyProps {
  api: ConsoleApi; anchor: string; k: PersonKey
  gate: Gate
  /** Takes the key off the list; false where that failed, which `note` says. */
  remove: (k: PersonKey) => Promise<boolean>
  note: Note | null
  onClose: () => void
  /** Closes the dialog and asks for a further passkey. */
  onAdd: () => void
}

/** What the key signed, read anew until something is signed: `again` starts over with a new reading. */
function useReading({ api, anchor, k, onClose }: RemoveKeyProps, started: () => boolean): [Reading, () => void] {
  const [reading, setReading] = useState<Reading>({ state: "reading" })
  const [turn, setTurn] = useState(0)
  useEffect(() => {
    let gone = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const look = async (): Promise<void> => {
      const got = await readRemoval(api, anchor, k)
      if (gone || started()) return
      setReading(got)
      if (got.state === "gone") onClose() // removed in another tab
      else timer = setTimeout(() => { void look() }, got.state === "reading" ? READING_MS : EVERY_MS)
    }
    void look()
    return () => { gone = true; clearTimeout(timer) }
  }, [api, anchor, k.credential_id, turn])
  return [reading, () => { setReading({ state: "reading" }); setTurn((n) => n + 1) }]
}

/** "Try again" goes on with every row that is not signed, the dismissed ones too. */
const withoutFailures = (run: SignRun): SignRun =>
  ({ ...run, rows: run.rows.map((r) => r.state === "ok" ? r : { item: r.item, state: "open" }) })

const signedAll = (run: SignRun, count: number): boolean => run.rows.length === count && run.rows.every((r) => r.state === "ok")

/** The dialog's state and its three ways out. */
export function useRemoveKey(props: RemoveKeyProps) {
  const { api, anchor, k, gate, remove, onClose } = props
  const left = useLeft()
  const latest = useRef(anchor)
  latest.current = anchor
  const [run, setRun] = useState<SignRun | null>(null)
  const [busy, setBusy] = useState(false)
  const now = useRef<SignRun | null>(null)
  const [reading, readAgain] = useReading(props, () => now.current !== null)
  const by = reading.state === "read" ? otherKey(reading.keys, anchor, k, location.hostname) : null
  const still = (): boolean => !left() && latest.current === anchor
  const show = (next: SignRun): boolean => {
    now.current = next
    if (still()) setRun(next)
    return still()
  }
  const removeNow = async (): Promise<void> => {
    if (!still()) return
    setBusy(true)
    const did = await remove(k)
    setBusy(false)
    if (did) onClose()
  }
  const signAndRemove = async (byClick: boolean): Promise<void> => {
    if (reading.state !== "read" || by === null || !still()) return
    const { plan, keys } = reading
    const from = now.current ?? startOf(itemsOf(plan, {
      api, anchor, keys, signer: by.key, rp: by.rp, targets: targetsOfReading(reading, anchor), still,
    }))
    if (!signedAll(from, plan.signs.length)) {
      setBusy(true)
      await signRows(withoutFailures(from), show, { byClick })
      setBusy(false)
    }
    // the one way to the removal here: every setting is signed and sent
    if (now.current !== null && signedAll(now.current, plan.signs.length)) await removeNow()
  }
  return {
    reading, run, busy, other: by?.key ?? null,
    removeOnly: () => { if (!busy) gate(() => { void removeNow() }) },
    /** "Sign with … & remove", and "Try again". */
    sign: () => {
      if (busy) return
      if (run?.rows.some((r) => r.why === CHANGED_TEXT)) { now.current = null; setRun(null); readAgain(); return }
      let byClick = true
      gate(() => { void signAndRemove(byClick) }, run?.stale)
      byClick = false
    },
  }
}

type Removing = ReturnType<typeof useRemoveKey>

function Section({ part }: { part: Part }) {
  return (
    <>
      <tr><th colSpan={3} scope="rowgroup" className="removal__part">{part.label}</th></tr>
      {grouped(part.rows).map((r) => (
        <tr key={r.homes.join()}>
          <td className="removal__homes">{r.homes.join(", ")}</td>
          <td>{r.now}</td>
          <td className={r.lost ? "removal__lost" : r.now === r.without ? undefined : "removal__less"}>{r.without}</td>
        </tr>
      ))}
      {part.ended && <tr><td colSpan={3} className="homes-note">Ended: not signed again.</td></tr>}
      {part.unsure && <tr><td colSpan={3} className="approvals-ends">Changed elsewhere: not signed again.</td></tr>}
    </>
  )
}

/** What ends with the key; that it could not be read is said, never shown as "nothing ends". */
function Ends({ reading, name }: { reading: Reading; name: string }) {
  if (reading.state === "unread") return <p className="removal__note approvals-ends" role="status">Your settings could not be read: some may end with this passkey.</p>
  if (reading.state !== "read") return <p className="removal__note homes-note" role="status">Reading your settings…</p>
  if (reading.plan.parts.length === 0) return <p className="removal__note homes-note">No setting ends with it.</p>
  return (
    <div className="removal__scroll">
      <table className="removal__table">
        <thead><tr><td /><th scope="col">Now</th><th scope="col">Without “{name}”</th></tr></thead>
        <tbody>{reading.plan.parts.map((p) => <Fragment key={p.label}><Section part={p} /></Fragment>)}</tbody>
      </table>
    </div>
  )
}

const OUTCOME: Record<SignRow["state"], string> = {
  open: "not signed", now: "waiting for your passkey", ok: "signed", cancelled: "not signed: cancelled", refused: "not signed",
}

/** What is signed and what is not, once a gesture was made. */
function Outcomes({ run }: { run: SignRun | null }) {
  if (run === null) return null
  return (
    <ul className="removal__outcomes" role="status" aria-label="Signatures">
      {run.rows.map((r) => <li key={r.item.id} data-state={r.state}>{r.item.what}: {OUTCOME[r.state]}{r.why ? ` (${r.why})` : ""}</li>)}
    </ul>
  )
}

const signatures = (n: number): string => `${n} ${n === 1 ? "signature" : "signatures"}`

/** The count on the left: what is to be signed, then how far it came. */
function Count({ run, count }: { run: SignRun | null; count: number }) {
  if (run === null) return <span className="sign__count">{signatures(count)}</span>
  return <span className="sign__count">{run.rows.filter((r) => r.state === "ok").length} of {count} signed</span>
}

/** The way on from what was signed so far. */
function goOn(run: SignRun | null, start: string): string {
  if (run === null) return start
  if (run.rows.some((r) => r.state === "now")) return "Waiting for your passkey…"
  if (run.stale) return "Sign in again"
  return run.rows.some((r) => r.state === "cancelled" || r.state === "refused") || run.rows.every((r) => r.state === "ok") ? "Try again" : "Continue"
}

function Foot({ s, last, onClose, onAdd }: { s: Removing; last: boolean; onClose: () => void; onAdd: () => void }) {
  const count = s.reading.state === "read" ? s.reading.plan.signs.length : 0
  const signs = !last && s.other !== null && count > 0
  const plain = last ? "Remove anyway" : signs ? "Remove only" : "Remove"
  return (
    <div className="sign__foot">
      {signs && <Count run={s.run} count={count} />}
      <button type="button" autoFocus onClick={onClose}>Cancel</button>
      <button type="button" className="homes-danger" title="A removed passkey never comes back" disabled={s.busy} onClick={s.removeOnly}>{plain}</button>
      {last && <button type="button" className="homes-primary" disabled={s.busy} onClick={onAdd}>Add a passkey first</button>}
      {signs && <button type="button" className="homes-primary" disabled={s.busy} onClick={s.sign}>{goOn(s.run, `Sign with “${s.other?.label ?? ""}” & remove`)}</button>}
    </div>
  )
}

/** `last`: no other passkey is on the list the page shows. */
export function RemoveKeyDialog({ last, ...props }: RemoveKeyProps & { last: boolean }) {
  const s = useRemoveKey(props)
  const { k, note, onClose, onAdd } = props
  // what was read is newer than the page's own list
  const only = s.reading.state === "read" ? s.reading.plan.last : last
  return (
    <div className="approvals-scrim" onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onClose() } }}>
      <section className="approvals-ask sign removal" role="alertdialog" aria-modal="true" aria-labelledby="remove-key">
        <h3 id="remove-key">Remove “{k.label}”?{only && <span className="chip chip--danger removal__last">Last passkey</span>}</h3>
        <Ends reading={s.reading} name={k.label} />
        <Outcomes run={s.run} />
        <NoteLine note={note} />
        <Foot s={s} last={only} onClose={onClose} onAdd={onAdd} />
      </section>
    </div>
  )
}
