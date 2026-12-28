// What stands beside a setting's levels where they do not say it themselves (#1595, RT-6.52 step 1f).
import { ClockIcon } from "./icons"
import { LATER_TEXT, type Own } from "./ownRead"
import type { Standing } from "./standing"
import { shortDay } from "./term"

export const ELSEWHERE_TEXT = "Changed elsewhere"
export const UNREAD_TEXT = "Could not be read"
export const NOT_SET = "not set"

/** The state of a setting: being read, not to be read, changed elsewhere, never set or ended. `label`: the setting's
 * name, for whoever does not see which row a button stands in. */
export function SettingState({ s, label, unset = false }: {
  s: { standing: Standing; ended: { until: number } | null; pending: boolean; busy: boolean; own: Own; startOver: () => void }
  label: string
  /** Whether "not set" is said: where the page draws a level that nobody chose. */
  unset?: boolean
}) {
  if (s.standing === "reading") return <span className="homes-note" role="status" aria-label={`${label}: reading`}>…</span>
  if (s.standing === "unread" || s.standing === "elsewhere") return <Closed s={s} label={label} />
  if (s.pending) return null
  if (s.standing === "unset" && unset) return <span className="homes-note">{NOT_SET}</span>
  return s.ended === null ? null : <span className="term-soon"><ClockIcon />ended {shortDay(s.ended.until)}</span>
}

function Closed({ s: { standing, busy, own, startOver }, label }: Pick<Parameters<typeof SettingState>[0], "s" | "label">) {
  const unread = standing === "unread"
  return (
    <div className="approvals-buttons">
      <span className="approvals-ends" role="status">{unread ? UNREAD_TEXT : ELSEWHERE_TEXT}</span>
      {unread && <button type="button" className="homes-primary" aria-label={`Try again: ${label}`} disabled={busy} onClick={own.again}>Try again</button>}
      <button type="button" aria-label={`Start over: ${label}`} disabled={busy} onClick={startOver}>Start over</button>
      {unread && own.later && <span className="homes-note" role="status">{LATER_TEXT}</span>}
    </div>
  )
}
