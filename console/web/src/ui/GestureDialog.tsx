// The question before one gesture of the box "Default Settings": what that gesture signs (#1801), in the look of
// the dialog that signs the settings without a signature (SignAllDialog).
import type { HomesAnswer } from "../api/types"
import type { ForeignLevel } from "../trust/signedobj"
import { approvalHomes } from "./approvalsSign"
import { SAVE } from "./ApprovalsHome"
import { LEVEL_NAMES, newerElsewhere } from "./approvalsState"
import { loadApprovals } from "../trust/approvalsStore"
import { FOREIGN_LABEL, homeOf, linesOf, lostText, MarkedPeople, signedNow } from "./ForeignRequests"
import { anchorNames, FOREIGN_NAMES, publicHome, readLevel } from "./foreignState"
import { signedLines, type SignedLine } from "./gestureRows"
import { RowFrame } from "./SignAllDialog"
import type { Approvals } from "./useApprovals"
import type { Foreign } from "./useForeign"
import type { Flow, SettingsSigning } from "./useSettingsSigning"

interface Gesture { a: Approvals; f: Foreign; wanted: Flow["wanted"]; data: HomesAnswer }

/** Whether this browser knows what holds before the signature: the agents' list was read, and no agent states a
 * record newer than the one kept here, or any where none is kept. */
function approvalsKnown({ anchor, mine }: Approvals): boolean {
  if (mine === undefined) return false
  const saved = loadApprovals(anchor)
  if (saved !== null) return !newerElsewhere(saved, mine)
  return !(mine ?? []).some((agent) => (agent.approvals?.iat ?? 0) > 0)
}

/** The signed approvals' record: what is picked, or for "Renew" what was signed. */
function approvalsLines({ a, wanted, data }: Gesture): SignedLine[] {
  const after = wanted === "renew" ? a.base : a.draft
  return signedLines({
    before: { def: a.base.def, own: a.base.homes }, after: { def: after.def, own: after.homes },
    homes: approvalHomes(data), name: (level) => LEVEL_NAMES[level],
    known: approvalsKnown(a),
  })
}

/** The foreign requests' record, with everyone approved in a home after it or lost (#1594). */
function foreignLines({ f, wanted, data }: Gesture): SignedLine[] {
  const people = linesOf(f, wanted, data).flatMap((l) => l.home === null || l.people.length === 0 ? [] : [[l.home, l.people] as const])
  return signedLines<ForeignLevel>({
    before: f.base, after: signedNow(f, wanted), homes: approvalHomes(data),
    name: (level, home) => FOREIGN_NAMES[readLevel(level, home !== null && publicHome(data, home))],
    known: lostText(f) === null, people: new Map(people),
  })
}

function Says({ line: { was, value, people }, name }: { line: SignedLine; name: (who: string) => string }) {
  return (
    <div className="sign__says">
      <div>{was === null ? value : <strong>{was} → {value}</strong>}</div>
      {people.length > 0 && <div><MarkedPeople line={{ members: null, people }} name={name} /></div>}
    </div>
  )
}

/** The row of the gesture's setting: its lines, and what the next foreign requests' record drops or cannot keep. */
function GestureRow({ gesture, foreign, busy }: { gesture: Gesture; foreign: boolean; busy: boolean }) {
  const name = anchorNames(gesture.data)
  const lost = foreign ? lostText(gesture.f) : null
  return (
    <RowFrame state={busy ? "now" : "open"} what={foreign ? FOREIGN_LABEL : "Signed approvals"}>
      <ul className="foreign-after">
        {(foreign ? foreignLines(gesture) : approvalsLines(gesture)).map((l) => (
          <li key={homeOf(l)}>
            <span className="foreign-after__home">{homeOf(l)}</span>
            <Says line={l} name={name} />
          </li>
        ))}
        {lost && <li><span className="approvals-ends">{lost}</span></li>}
      </ul>
    </RowFrame>
  )
}

/** Which of how many gestures this is, and its buttons. */
function Foot({ flow, s, go }: { flow: Flow; s: SettingsSigning; go: string }) {
  return (
    <div className="sign__foot">
      {flow.steps.length > 1 && <span className="sign__count">{flow.at + 1} of {flow.steps.length}</span>}
      <button type="button" autoFocus onClick={s.cancel}>Cancel</button>
      <button type="button" className="homes-primary" disabled={s.busy} onClick={s.gesture}>{go}</button>
    </div>
  )
}

/** Before a gesture, or before a setting goes out without one: the setting it signs, home by home. */
export function GestureDialog({ a, f, s, data }: { a: Approvals; f: Foreign; s: SettingsSigning; data: HomesAnswer }) {
  const flow = s.flow
  if (flow === null) return null
  const foreign = flow.steps[flow.at] === "foreign"
  const go = foreign && f.unsigned ? SAVE : "Sign"
  const title = `${go} 1 setting`
  return (
    <div className="approvals-scrim" onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); s.cancel() } }}>
      <section className="approvals-ask sign" role="alertdialog" aria-modal="true" aria-label={title}>
        <h3>{title}</h3>
        <ul className="sign__list sign__list--cols">
          <GestureRow gesture={{ a, f, wanted: flow.wanted, data }} foreign={foreign} busy={s.busy} />
        </ul>
        <Foot flow={flow} s={s} go={go} />
      </section>
    </div>
  )
}
