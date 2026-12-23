import { APPROVAL_LEVELS } from "../trust/signedobj"
import { LEVEL_NAMES, levelIn, statedText } from "./approvalsState"
import type { Approvals } from "./useApprovals"

const COLUMN = "Signed approvals"

/** "Sign" and "Discard" for what is picked and not yet signed. */
export function SignPair({ a }: { a: Approvals }) {
  return (
    <>
      <button type="button" disabled={a.busy} onClick={a.discard}>Discard</button>
      <button type="button" className="homes-primary" disabled={a.busy} onClick={a.sign}>Sign</button>
    </>
  )
}

/** A home row's "Signed approvals": what the person's agents there state, and old → new where the unsigned
 * pick would change the home's level (RT-6.52 step 1c). */
export function ApprovalsCell({ a, home }: { a: Approvals; home: string }) {
  const to = levelIn(a.draft, home)
  const moves = a.pending && to !== levelIn(a.base, home)
  const stated = statedText(a.mine, home, a.now)
  return (
    <div className="home-row__cell">
      <span className="home-row__label">{COLUMN}</span>
      <span className="home-row__value">{moves ? <strong>{stated} → {LEVEL_NAMES[to]}</strong> : stated}</span>
    </div>
  )
}

/** The home's own level in its "Coordination Settings": "Default" follows the box's setting. */
export function ApprovalsSelect({ a, home, pair }: { a: Approvals; home: string; pair: boolean }) {
  if (a.anchor === "") return null // as in the box: nothing can be signed yet
  return (
    <div className="homes-setting approvals-home">
      <span className="homes-setting__now">{COLUMN}</span>
      <div className="approvals-buttons">
        <select aria-label={`Signed approvals of ${home}`} value={a.draft.homes[home] ?? ""} disabled={a.busy}
          onChange={(e) => { a.pickHome(home, APPROVAL_LEVELS.find((l) => l === e.target.value) ?? "") }}>
          <option value="">Default</option>
          {APPROVAL_LEVELS.map((l) => <option key={l} value={l}>{LEVEL_NAMES[l]}</option>)}
        </select>
        {pair && <SignPair a={a} />}
      </div>
    </div>
  )
}

/** The same in a row of another person's home, which has no other settings: the cell, its "Edit" and the select. */
export function MemberApprovals({ a, home, pair }: { a: Approvals; home: string; pair: boolean }) {
  const open = a.editing === home && a.anchor !== ""
  return (
    <div className="approvals-member">
      <ApprovalsCell a={a} home={home} />
      {a.anchor !== "" && <button type="button" aria-expanded={open} aria-label={`Edit ${home}`} onClick={() => { a.edit(open ? null : home) }}>Edit</button>}
      {open && (
        <section aria-label={`Coordination Settings of ${home}`}>
          <h3 className="homes-add__title">Coordination Settings</h3>
          <ApprovalsSelect a={a} home={home} pair={pair} />
        </section>
      )}
    </div>
  )
}
