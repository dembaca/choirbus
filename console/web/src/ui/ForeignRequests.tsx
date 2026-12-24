import type { HomesAnswer } from "../api/types"
import type { ForeignLevel } from "../trust/signedobj"
import { approvalHomes } from "./approvalsSign"
import { SAVE, SignPair, type Pair } from "./ApprovalsHome"
import { NotSigned } from "./NotSigned"
import {
  anchorNames, approvedAfter, cellOf, foreignLevelIn, FOREIGN_NAMES, offeredLevels, readLevel, type ForeignSetting,
} from "./foreignState"
import { CrossIcon } from "./icons"
import type { Foreign } from "./useForeign"
import type { Flow, SettingsSigning } from "./useSettingsSigning"

const COLUMN = "Foreign requests"
export const FOREIGN_LABEL = "Accept foreign requests from"
export const ELSEWHERE_TEXT = "Foreign requests were set in another browser."
export const DROPPED_TEXT = "Approvals set in the other browser are dropped."
export const UNKNOWN_EARLIER = "Approvals set in another browser are not kept."

export const day = (sec: number): string => new Date(sec * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" })

/** A home row's "Foreign requests": the level in force, grey where it is the default and bold where the home has
 * its own, "—" where this browser does not know it; the old value above the new one while a pick is unsigned. */
export function ForeignCell({ f, home, open = false }: { f: Foreign; home: string; open?: boolean }) {
  const { was, look, to, known } = cellOf(f, home, open)
  return (
    <div className="home-row__cell">
      <span className="home-row__label">{COLUMN}</span>
      {to === null ? <span className={`home-row__value${look}`}>{was}</span> : <Moves was={was} to={to} />}
      {known && <NotSigned mark={f.mark} />}
    </div>
  )
}

/** The old value above the new one. */
function Moves({ was, to }: { was: string; to: string }) {
  return (
    <>
      <span className="home-row__value home-row__value--default">{was}</span>
      <span className="home-row__value home-row__value--own"><span className="foreign-arrow">→</span>{to}</span>
    </>
  )
}

/** The persons approved in a home, each with a ×; nothing where the level there asks nobody. */
function Approved({ f, home, level, name }: { f: Foreign; home: string; level: ForeignLevel; name: (a: string) => string }) {
  const people = f.draft.people[home] ?? []
  if (level === "nobody" || people.length === 0) return null
  return (
    <ul className="homes-people foreign-people" aria-label={`People with your yes in ${home}`}>
      {people.map((p) => (
        <li key={p} className="homes-person">
          <span>{name(p)}</span>
          {f.saved && <span className="foreign-until">until {day(f.saved.until)}</span>}
          <button type="button" className="homes-person__x" aria-label={`Take back your yes for ${name(p)}`} disabled={f.busy}
            onClick={() => { f.take(home, p) }}><CrossIcon /></button>
        </li>
      ))}
    </ul>
  )
}

/** The home's own level in its "Coordination Settings" and the persons approved there. */
export function ForeignSelect({ f, home, open = false, data, pair }: {
  f: Foreign; home: string; open?: boolean; data: HomesAnswer | null
  /** "Sign" and "Discard", where this home's forms hold them. */
  pair: Pair | null
}) {
  if (f.anchor === "") return null
  const own = f.draft.own[home]
  return (
    <div className="homes-setting approvals-home">
      <span className="homes-setting__now">{FOREIGN_LABEL}</span>
      <div className="approvals-buttons">
        <select aria-label={`${FOREIGN_LABEL} in ${home}`} value={own === undefined ? "" : readLevel(own, open)}
          disabled={f.busy || f.newer}
          onChange={(e) => { f.pickHome(home, offeredLevels(open).find((l) => l === e.target.value) ?? "") }}>
          <option value="">Default</option>
          {offeredLevels(open).map((l) => <option key={l} value={l}>{FOREIGN_NAMES[l]}</option>)}
        </select>
        {pair && <SignPair a={pair} />}
      </div>
      {data && <Approved f={f} home={home} level={foreignLevelIn(f.draft, home)} name={anchorNames(data)} />}
    </div>
  )
}

/** The line where someone signed elsewhere, and the way on for a browser that cannot have that record. */
function Elsewhere({ f }: { f: Foreign }) {
  return (
    <div className="approvals-buttons">
      <span className="approvals-ends" role="status">{ELSEWHERE_TEXT}</span>
      <button type="button" disabled={f.busy} onClick={f.startOver}>Start over</button>
    </div>
  )
}

/** The default for all homes, in "Default Settings". */
export function ForeignDefault({ f }: { f: Foreign }) {
  return (
    <div className="approvals-body">
      <div className="approvals-row">
        <span className="home-row__label home-row__label--mark">{FOREIGN_LABEL}<NotSigned mark={f.mark} /></span>
        <fieldset className="approvals-levels" aria-label={FOREIGN_LABEL} disabled={f.busy || f.newer}>
          {offeredLevels(false).map((l) => (
            <button key={l} type="button" aria-pressed={!f.newer && f.draft.def === l} onClick={() => { f.pick(l) }}>{FOREIGN_NAMES[l]}</button>
          ))}
        </fieldset>
        {f.pending && f.draft.def !== f.base.def && <span className="approvals-moves">{FOREIGN_NAMES[f.base.def]} → {FOREIGN_NAMES[f.draft.def]}</span>}
        {f.newer && <Elsewhere f={f} />}
      </div>
    </div>
  )
}

/** A home's line: its level where that says who gets through, and the approved persons. */
function approvedText(level: ForeignLevel, names: string[]): string {
  if (level === "nobody") return FOREIGN_NAMES.nobody
  if (level === "members") return [FOREIGN_NAMES.members, ...names].join(", ")
  return names.join(", ") || "—"
}

/** What the next record drops or cannot keep, for the question before its gesture. */
function lostText({ dropped, saved }: Foreign): string | null {
  if (dropped) return DROPPED_TEXT
  return saved === null ? UNKNOWN_EARLIER : null
}

/** Who is approved once `setting` is signed, one line per home. */
function After({ setting, data }: { setting: ForeignSetting; data: HomesAnswer }) {
  const name = anchorNames(data)
  const open = (home: string): boolean => data.owned.some((h) => h.name === home && h.public)
  return (
    <ul className="foreign-after">
      {approvedAfter(setting, approvalHomes(data), open).map((h) => (
        <li key={h.home}>
          <span className="foreign-after__home">{h.home}</span>
          <span>{approvedText(h.level, h.people.map(name))}</span>
        </li>
      ))}
    </ul>
  )
}

/** Which record a gesture signs, and which of how many it is. */
function stepText({ steps, at }: Flow): string {
  const what = steps[at] === "foreign" ? "Foreign requests" : "Signed approvals"
  return steps.length > 1 ? `${what} · ${at + 1} of ${steps.length}` : what
}

/** Before a gesture, or before a setting goes out without one: who will be approved after it, home by home. */
export function GestureDialog({ f, s, data }: { f: Foreign; s: SettingsSigning; data: HomesAnswer }) {
  const flow = s.flow
  if (flow === null) return null
  return (
    <div className="approvals-scrim" onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); s.cancel() } }}>
      <section className="approvals-ask" role="alertdialog" aria-modal="true" aria-labelledby="foreign-ask">
        <h3 id="foreign-ask">Approved after {f.unsigned ? "saving" : "signing"}</h3>
        <After setting={flow.wanted === "renew" ? f.base : f.draft} data={data} />
        {lostText(f) && <p className="approvals-ends">{lostText(f)}</p>}
        <div className="approvals-buttons">
          <span className="homes-note">{stepText(flow)}</span>
          <button type="button" autoFocus onClick={s.cancel}>Cancel</button>
          <button type="button" className="homes-primary" disabled={s.busy} onClick={s.gesture}>{f.unsigned ? SAVE : "Sign"}</button>
        </div>
      </section>
    </div>
  )
}
