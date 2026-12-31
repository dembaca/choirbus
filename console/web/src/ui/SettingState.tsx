// What stands beside a setting's levels where they do not say it themselves (#1595, RT-6.52 step 1f).
import { ClockIcon } from "./icons"
import { LATER_TEXT, type Own } from "./ownRead"
import { undecided, type Standing } from "./standing"
import { shortDay } from "./term"

export const ELSEWHERE_TEXT = "Changed elsewhere"
export const UNREAD_TEXT = "Could not be read"
export const NOT_SET = "not set"

interface Stated {
  standing: Standing; ended: { until: number } | null; pending: boolean; busy: boolean; own: Own; startOver: () => void
  /** Nothing holds, since the passkey that signed it was removed; `signs`: this browser has it, to be signed anew. */
  removed: { signs: boolean } | null; signRemoved: () => void
}

export const REMOVED_TEXT = "Passkey removed"

/** Whether the setting could not be read now. A copy kept here is still shown and used then. */
export const notRead = (s: Pick<Stated, "standing" | "own">): boolean =>
  s.standing === "unread" || (s.standing === "known" && s.own.side.state === "unread")

/** The state of a setting: being read, not to be read, changed elsewhere, never set or ended. `label`: the setting's
 * name, for whoever does not see which row a button stands in. */
export function SettingState({ s, label, without, unset = false, told = false }: {
  s: Stated; label: string
  /** What the hosts do while nothing holds, where no level says it. */
  without?: string
  /** Whether "not set" is said: where the page draws a level that nobody chose. */
  unset?: boolean
  /** Said once for both settings already (`BothUnread`). */
  told?: boolean
}) {
  if (s.standing === "reading") return <span className="homes-note" role="status" aria-label={`${label}: reading`}>…</span>
  return (
    <>
      {notRead(s) && !told && <Unread of={[s]} label={label} />}
      {s.standing === "elsewhere" && (s.removed ? <KeyRemoved s={s} label={label} without={without} /> : <Elsewhere s={s} label={label} />)}
      <Rest s={s} unset={unset} />
    </>
  )
}

/** "not set", the end of a setting that ended, or after "Start over" why no level shows, while nothing is picked. */
function Rest({ s, unset }: { s: Stated; unset: boolean }) {
  if (s.pending) return null
  if (undecided(s)) return <span className="approvals-ends" role="status">{s.own.side.state === "unread" ? UNREAD_TEXT : ELSEWHERE_TEXT}</span>
  if (s.standing === "unset" && unset) return <span className="homes-note">{NOT_SET}</span>
  return s.ended === null ? null : <span className="term-soon"><ClockIcon />ended {shortDay(s.ended.until)}</span>
}

const StartOver = ({ label, busy, go }: { label: string; busy: boolean; go: () => void }) =>
  <button type="button" aria-label={`Start over: ${label}`} disabled={busy} onClick={go}>Start over</button>

const TryAgain = ({ label, busy, own }: { label: string; busy: boolean; own: Own }) =>
  <button type="button" className="homes-primary" aria-label={`Try again: ${label}`} disabled={busy} onClick={own.again}>Try again</button>

const Later = ({ own }: { own: Own }) =>
  own.later && own.side.state === "unread" ? <span className="homes-note" role="status">{LATER_TEXT}</span> : null

/** The setting ended with the passkey that signed it (#1768): what holds instead, and "Sign" for what it said. */
function KeyRemoved({ s, label, without }: { s: Stated; label: string; without?: string }) {
  return (
    <div className="approvals-buttons">
      {without !== undefined && <strong>{without}</strong>}
      <span className="approvals-ends" role="status">{REMOVED_TEXT}</span>
      {s.removed?.signs
        ? <button type="button" className="homes-primary" aria-label={`Sign: ${label}`} disabled={s.busy} onClick={s.signRemoved}>Sign</button>
        : <StartOver label={label} busy={s.busy} go={s.startOver} />}
    </div>
  )
}

function Elsewhere({ s, label }: { s: Stated; label: string }) {
  return (
    <div className="approvals-buttons">
      <span className="approvals-ends" role="status">{ELSEWHERE_TEXT}</span>
      {s.own.side.state === "unread" && <span className="homes-note">{UNREAD_TEXT}</span>}
      {s.own.side.state === "unread" && <TryAgain label={label} busy={s.busy} own={s.own} />}
      <StartOver label={label} busy={s.busy} go={s.startOver} />
      <Later own={s.own} />
    </div>
  )
}

/** "Start over" stands here only where a setting has no copy in this browser. */
function Unread({ of, label }: { of: readonly Stated[]; label: string }) {
  const { own } = of[0], busy = of.some((s) => s.busy), closed = of.filter((s) => s.standing === "unread")
  return (
    <div className="approvals-buttons">
      <span className="approvals-ends" role="status">{UNREAD_TEXT}</span>
      <TryAgain label={label} busy={busy} own={own} />
      {closed.length > 0 && <StartOver label={label} busy={busy} go={() => { for (const s of closed) s.startOver() }} />}
      <Later own={own} />
    </div>
  )
}

/** One line for the two settings where neither could be read. */
export function BothUnread({ of, label }: { of: readonly Stated[]; label: string }) {
  if (!of.every(notRead)) return null
  return <div className="approvals-body"><div className="approvals-row"><Unread of={of} label={label} /></div></div>
}
