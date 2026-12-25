import type { HomesAnswer } from "../api/types"
import type { ForeignLevel } from "../trust/signedobj"
import { approvalHomes } from "./approvalsSign"
import { SAVE } from "./ApprovalsHome"
import { NotSigned } from "./NotSigned"
import {
  anchorNames, approvalLines, cellOf, type ApprovalLine, type Mark, foreignLevelIn, FOREIGN_NAMES, offeredLevels, readLevel, type ForeignSetting,
} from "./foreignState"
import { CheckIcon, CrossIcon } from "./icons"
import type { Foreign } from "./useForeign"
import type { Flow, SettingsSigning } from "./useSettingsSigning"

const COLUMN = "Foreign requests"
export const FOREIGN_LABEL = "Accept foreign requests from"
export const ELSEWHERE_TEXT = "Foreign requests were set in another browser."
export const DROPPED_TEXT = "Approvals set in the other browser are dropped."
export const UNKNOWN_EARLIER = "Approvals set in another browser are not kept."
export const OTHERS_LABEL = "What others get"

/** Whom an agent answers at each level (ADR-045 points 1 and 6: approved persons and their agents; at "Home members"
 * also the home's agents, persons still as at "People I approve" until the bridge marks members). */
export const ANSWERS_TO: Record<ForeignLevel, string> = {
  nobody: "to you and your own agents only",
  approved: "to people you approve and their agents",
  members: "to people you approve and the home's agents",
}
/** Tasks and approvals stay with the person at every level (ADR-045 point 7). */
export const ONLY_YOU = "only from you"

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
export function ForeignSelect({ f, home, open = false, data }: {
  f: Foreign; home: string; open?: boolean; data: HomesAnswer | null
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
      {!f.newer && <OthersGet level={f.draft.def} />}
    </div>
  )
}

/** "What others get" at the level the buttons show (display only, the owner's decision of 2026-12-25): answers
 * where the level lets others in, never tasks or approvals. */
export function OthersGet({ level }: { level: ForeignLevel }) {
  const items = [
    { name: "Answers", text: ANSWERS_TO[level], allowed: level !== "nobody" },
    { name: "Tasks", text: ONLY_YOU, allowed: false },
    { name: "Approvals", text: ONLY_YOU, allowed: false },
  ]
  return (
    <div className="approvals-row">
      <span className="home-row__label">{OTHERS_LABEL}</span>
      <ul className="approvals-classes" aria-live="polite">
        {items.map((i) => (
          <li key={i.name} aria-label={`${i.name}: ${i.text}`} data-allowed={i.allowed}>
            <span className="approvals-mark" aria-hidden="true">{i.allowed ? <CheckIcon /> : <CrossIcon />}</span>
            <span><span className="approvals-class">{i.name}:</span> <span className="approvals-example">{i.text}</span></span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** One name in a line, bold with its mark where it changes. */
const Shown = ({ mark, text }: { mark: Mark; text: string }) => (mark === "" ? <>{text}</> : <strong>{mark}{text}</strong>)

/** A home's line before a signature: "Home members" where it holds or is lost, then everyone approved there; what
 * stays plainly, what is new as +…, what is lost as −…. */
export function MarkedPeople({ line, name }: { line: Pick<ApprovalLine, "members" | "people">; name: (who: string) => string }) {
  const items = [
    ...(line.members === null ? [] : [{ key: "members", mark: line.members, text: FOREIGN_NAMES.members }]),
    ...line.people.map((p) => ({ key: p.who + p.mark, mark: p.mark, text: name(p.who) })),
  ]
  return items.map((it, i) => <span key={it.key}>{i > 0 && ", "}<Shown mark={it.mark} text={it.text} /></span>)
}

/** A line's home as the question names it: the default's line is "Other homes". */
export const homeOf = (line: ApprovalLine, prefix = ""): string => (line.home === null ? "Other homes" : `${prefix}${line.home}`)

/** What the next record drops or cannot keep, for the question before its gesture. */
function lostText({ dropped, saved }: Foreign): string | null {
  if (dropped) return DROPPED_TEXT
  return saved === null ? UNKNOWN_EARLIER : null
}

const publicIn = (data: HomesAnswer) => (home: string): boolean => data.owned.some((h) => h.name === home && h.public)
/** What the record signed now holds: the draft, or for "Renew" what was signed. */
const signedNow = (f: Foreign, wanted: Flow["wanted"]): ForeignSetting => (wanted === "renew" ? f.base : f.draft)
const linesOf = (f: Foreign, wanted: Flow["wanted"], data: HomesAnswer) =>
  approvalLines({ before: f.base, after: signedNow(f, wanted) }, { homes: approvalHomes(data), open: publicIn(data) })

/** Whether the question before a gesture would show nobody and lose nothing (ADR-045 point 2): then it is left
 * out. A record signed elsewhere that the next one drops, or none known here, is something to lose. */
export function quietGesture(f: Foreign, wanted: Flow["wanted"], data: HomesAnswer): boolean {
  return lostText(f) === null && linesOf(f, wanted, data).length === 0
}

/** The homes where someone is approved after signing or lost, one line each, everyone in them (#1594). */
function After({ f, wanted, data }: { f: Foreign; wanted: Flow["wanted"]; data: HomesAnswer }) {
  const name = anchorNames(data)
  return (
    <ul className="foreign-after">
      {linesOf(f, wanted, data).map((l) => (
        <li key={homeOf(l)}>
          <span className="foreign-after__home">{homeOf(l)}:</span> <span><MarkedPeople line={l} name={name} /></span>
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
        <After f={f} wanted={flow.wanted} data={data} />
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
