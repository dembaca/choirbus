import type { ReactNode } from "react"
import { APPROVAL_LEVELS } from "../trust/signedobj"
import { LEVEL_NAMES, levelIn, rowLevel, type RowFacts, type Setting } from "./approvalsState"
import { ClockIcon } from "./icons"
import type { Approvals } from "./useApprovals"

const COLUMN = "Signed approvals"

export interface Pair {
  busy: boolean; discard: () => void; sign: () => void
  /** What is picked goes out without a signature (RT-6.64): the button says "Save". */
  unsigned?: boolean
  /** The home's settings may not be saved now (#1812): no agent of hers runs there, or the login's
   * credential does not carry the right yet. The button stays off until they may; set only then. */
  noRight?: boolean
}
export const SAVE = "Save"

/** Why a gated "Save"/"Sign" is off (#1812), as the button's tooltip. */
export const NO_RIGHT_TIP = "No agent of yours runs here, or your login's write of this home has not renewed yet."

/** "Sign" and "Discard" for what is picked and not yet signed. */
export function SignPair({ a }: { a: Pair }) {
  return (
    <>
      <button type="button" disabled={a.busy} onClick={a.discard}>Discard</button>
      <button type="button" className="homes-primary" disabled={a.busy || a.noRight === true}
        title={a.noRight === true ? NO_RIGHT_TIP : undefined}
        onClick={a.sign}>{a.unsigned ? SAVE : "Sign"}</button>
    </>
  )
}

const UNKNOWN_TIP = "Unknown here: no agent of yours there states a level"

/** Grey for the default, bold for the home's own level, neither where this browser does not know which. */
const LOOK = (own: boolean | null | undefined): string =>
  own === true ? " home-row__value--own" : own === false ? " home-row__value--default" : ""

/** A home row's "Signed approvals": the level in force, grey where it is the default and bold where the home has
 * its own, "—" where the console does not know it; old → new where the unsigned pick would change it; a clock
 * while an agent there has not taken over what was signed (RT-6.52 step 1c). */
export function ApprovalsCell({ a, home }: { a: Omit<RowFacts, "home"> & { draft: Setting; pending: boolean }; home: string }) {
  const shown = rowLevel({ ...a, home })
  const text = shown?.text ?? "—"
  const to = levelIn(a.draft, home)
  const moves = a.pending && to !== levelIn(a.base, home) && text !== LEVEL_NAMES[to]
  const late = shown?.still && <span className="home-row__late"><ClockIcon label={shown.still} /></span>
  return (
    <div className="home-row__cell">
      <span className="home-row__label">{COLUMN}</span>
      {moves
        ? <span className="home-row__value"><strong>{text} → {LEVEL_NAMES[to]}</strong>{late}</span>
        : <span className={`home-row__value${LOOK(shown?.own)}`}
            title={shown ? undefined : UNKNOWN_TIP}>{text}{late}</span>}
    </div>
  )
}

/** The home's own level in its "Coordination Settings": "Default" follows the box's setting. */
export function ApprovalsSelect({ a, home }: { a: Approvals; home: string }) {
  if (a.anchor === "") return null // as in the box: nothing can be signed yet
  return (
    <div className="homes-setting approvals-home">
      <span className="homes-setting__now">{COLUMN}</span>
      <div className="approvals-buttons">
        <select aria-label={`Signed approvals of ${home}`} value={a.draft.homes[home] ?? ""} disabled={a.busy || a.locked}
          onChange={(e) => { a.pickHome(home, APPROVAL_LEVELS.find((l) => l === e.target.value) ?? "") }}>
          <option value="">Default</option>
          {APPROVAL_LEVELS.map((l) => <option key={l} value={l}>{LEVEL_NAMES[l]}</option>)}
        </select>
      </div>
    </div>
  )
}

/** The same for a row of another person's home, which has no other settings of its own: the cell for the row
 * and the select its "Edit" shows; `edit` tells the signed approvals which row is open. */
export function memberApprovals(a: Approvals, home: string): MemberParts {
  return { cell: <ApprovalsCell a={a} home={home} />, select: <ApprovalsSelect a={a} home={home} />, edit: a.edit }
}

export interface MemberParts { cell: ReactNode; select: ReactNode; edit: (home: string | null) => void }
