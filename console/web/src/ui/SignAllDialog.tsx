import type { ReactNode } from "react"
import { day } from "./ForeignRequests"
import { CheckIcon, CrossIcon, KeyIcon, SignIcon } from "./icons"
import { footOf, titleOf, type Foot, type RowState, type SignRow, type SignRun } from "./signRun"
import { NoteLine } from "./TrustParts"
import type { Note } from "./useApprovals"

const MARKS: Record<RowState, { label: string; icon: () => JSX.Element }> = {
  open: { label: "not signed", icon: () => <SignIcon signed /> },
  now: { label: "waiting for your passkey", icon: () => <KeyIcon size={16} /> },
  ok: { label: "signed", icon: () => <CheckIcon size={16} /> },
  cancelled: { label: "cancelled", icon: () => <SignIcon signed /> },
  refused: { label: "refused", icon: CrossIcon },
}

/** What became of the row's gesture, or that the setting changed since the last click. */
function Outcome({ row: { state, why, changed } }: { row: SignRow }) {
  if (state === "cancelled") return <span className="homes-chip homes-chip--wait">Cancelled</span>
  if (state === "refused") return <span className="chip chip--danger" title={why}>Refused</span>
  // #1910: a run that stopped at this row says why, in its own words — no answer, the limit, another tab — not only
  // in a tooltip, and beside a record some home took it stands next to "signed".
  if (why) return <span className="chip chip--danger">{why}</span>
  return changed ? <span className="homes-chip homes-chip--wait">Changed</span> : null
}

/** Whether the setting holds now, and what became of its gesture. */
function State({ row }: { row: SignRow }) {
  const { item } = row
  return (
    <div className="sign__state">
      <span className={item.on ? "pill pill--online" : "pill pill--offline"}>{item.on ? "On" : "Off"}</span>
      {item.on && item.until !== null && <span className="home-row__note">until {day(item.until)}</span>}
      <Outcome row={row} />
    </div>
  )
}

/** What the setting says for one home, each text on a line of its own. */
function Line({ line: { home, text, more = [] } }: { line: SignRow["item"]["lines"][number] }) {
  return (
    <li>
      <span className="foreign-after__home">{home}</span>
      <div className="sign__says">{[text, ...more].map((t) => <div key={t}>{t}</div>)}</div>
    </li>
  )
}

/** One setting's row: its mark, its name, what stands beside it and what it says home by home. */
export function RowFrame({ state, what, side, children }: { state: RowState; what: string; side?: ReactNode; children: ReactNode }) {
  const now = state === "now"
  const { label, icon: Icon } = MARKS[state]
  return (
    <li className={now ? "sign__row sign__row--now" : "sign__row"} aria-current={now ? "step" : undefined}>
      <span className={`sign__mark sign__mark--${state}`} role="img" aria-label={label}><Icon /></span>
      <span className="sign__what">{what}</span>
      {side}
      {children}
    </li>
  )
}

function Row({ row }: { row: SignRow }) {
  const { item, state } = row
  return (
    <RowFrame state={state} what={item.what} side={<State row={row} />}>
      <ul className="foreign-after">
        {item.lines.map((l) => <Line key={l.home} line={l} />)}
      </ul>
    </RowFrame>
  )
}

const WORDS = { start: "Sign", waiting: "Waiting for your passkey…", paused: "Continue", login: "Sign in again", again: "Try again" } as const

function Count({ foot }: { foot: Exclude<Foot, { kind: "done" }> }) {
  if (foot.kind !== "start") return <span className="sign__count" role="status">{foot.count}</span>
  const label = `${foot.touches} passkey ${foot.touches === 1 ? "touch" : "touches"}`
  return <span className="sign__count" role="img" aria-label={label}>{foot.touches} × <KeyIcon /></span>
}

export interface SignAllDoing { sign: () => void; later: () => void }

function Buttons({ foot, busy, act }: { foot: Foot; busy: boolean; act: SignAllDoing }) {
  if (foot.kind === "done") return <button type="button" autoFocus className="homes-primary" onClick={act.later}>Done</button>
  return (
    <>
      <Count foot={foot} />
      <button type="button" autoFocus onClick={act.later}>Later</button>
      <button type="button" className="homes-primary" disabled={busy} onClick={act.sign}>{WORDS[foot.kind]}</button>
    </>
  )
}

/** After the first passkey: the settings that went out without a signature, one row and one gesture each (RT-6.64
 * step 8). `busy`: a gesture or the fresh login's pop-up is open. `note`: why no fresh login came. */
export function SignAllDialog({ run, act, busy, note }: { run: SignRun | null; act: SignAllDoing; busy: boolean; note: Note | null }) {
  if (run === null) return null
  const title = titleOf(run)
  return (
    <div className="approvals-scrim" onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); act.later() } }}>
      <section className="approvals-ask sign" role="dialog" aria-modal="true" aria-label={title}>
        <h3>{title}</h3>
        <ul className="sign__list sign__list--cols">{run.rows.map((r) => <Row key={r.item.id} row={r} />)}</ul>
        <NoteLine note={note} />
        <div className="sign__foot"><Buttons foot={footOf(run)} busy={busy} act={act} /></div>
      </section>
    </div>
  )
}
