import type { AgentCard, ConsoleApi, HomesAnswer, Operator } from "../api/types"
import { APPROVAL_LEVELS, type ApprovalLevel } from "../trust/signedobj"
import { RenewIcon, SignIcon } from "./icons"
import { SignPair } from "./ApprovalsHome"
import { approvalHomes } from "./approvalsSign"
import { LEVEL_NAMES } from "./approvalsState"
import { TrustPanel } from "./Trust"
import type { Approvals, Note } from "./useApprovals"
import { FOREIGN_LABEL, ForeignDefault, GestureDialog } from "./ForeignRequests"
import type { Foreign } from "./useForeign"
import { earliestEnd } from "./foreignState"
import type { SettingsSigning } from "./useSettingsSigning"
import { NotSigned } from "./NotSigned"
import { SignAllDialog } from "./SignAllDialog"
import type { SignAll } from "./useSignAll"

// The box's title and the selector's label, each here alone.
export const BOX_TITLE = "Default Settings"
export const DEFAULT_LABEL = "Require Signed Approvals"

/** The three approval classes and the levels at which each needs a signature (the amendment's table). */
const CLASSES: { name: string; example: string; signed: readonly ApprovalLevel[] }[] = [
  { name: "Routine", example: "issues, CI", signed: ["all"] },
  { name: "Impact", example: "merge, release, deploy", signed: ["all", "most"] },
  { name: "Host", example: "your machine, deletions", signed: ["all", "most", "host"] },
]

export const OFF_QUESTION = "Turn signing off?"
export const OFF_WARNING = "Be aware that anyone with access to your Mattermost account can approve as you without a second authentication factor."

const day = (sec: number): string => new Date(sec * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" })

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

/** In the last 5 days of a setting that ends (`earliestEnd`) its end stands out (#1493). */
const SOON_SEC = 5 * 86400

function Term({ until, now }: { until: number; now: number }) {
  const left = until - now
  if (left > SOON_SEC) return <span className="homes-note">until {day(until)}</span>
  const days = Math.max(1, Math.ceil(left / 86400))
  return <strong className="approvals-ends">ends in {days} {days === 1 ? "day" : "days"}</strong>
}

/** How many settings wait for a signature, and the way to sign them; not beside a pick's own "Sign". */
function Due({ all }: { all: SignAll | undefined }) {
  if (all === undefined || all.due === 0) return null
  return (
    <>
      <NotSigned mark="due" count={all.due} />
      <button type="button" className="homes-primary" disabled={all.busy} onClick={all.open}>Sign</button>
    </>
  )
}

/** The head while nothing is picked: when the settings end, "Renew" (not beside "Sign", which does the same) and what
 * waits for a signature. */
function Quiet({ a, f, s, all }: { a: Approvals; f: Foreign; s: SettingsSigning; all: SignAll | undefined }) {
  const ends = earliestEnd(a.held, f.saved, a.now)
  const due = (all?.due ?? 0) > 0
  return (
    <>
      {ends !== null && <Term until={ends} now={a.now} />}
      {s.renewable && !due && (
        <button type="button" className="homes-icon approvals-renew" title="Renew" aria-label="Renew" disabled={s.busy} onClick={s.renew}><RenewIcon /></button>
      )}
      <Due all={all} />
    </>
  )
}

function Head({ a, f, s, all, inRow }: { a: Approvals; f: Foreign; s: SettingsSigning; all: SignAll | undefined; inRow: boolean }) {
  return (
    <div className="homes-card__head">
      <div className="homes-card__title"><h2>{BOX_TITLE}</h2></div>
      {a.anchor !== "" && (
        <div className="approvals-buttons">
          {!s.pending && <Quiet a={a} f={f} s={s} all={all} />}
          {s.pending && !inRow && <SignPair a={s} />}
        </div>
      )}
    </div>
  )
}

function Setting({ a }: { a: Approvals }) {
  return (
    <div className="approvals-body">
      <div className="approvals-row">
        <span className="home-row__label">{DEFAULT_LABEL}</span>
        <fieldset className="approvals-levels" aria-label={DEFAULT_LABEL} disabled={a.busy}>
          {APPROVAL_LEVELS.map((l) => (
            <button key={l} type="button" aria-pressed={a.draft.def === l} onClick={() => { a.pick(l) }}>{LEVEL_NAMES[l]}</button>
          ))}
        </fieldset>
        {a.pending && a.draft.def !== a.base.def && <span className="approvals-moves">{LEVEL_NAMES[a.base.def]} → {LEVEL_NAMES[a.draft.def]}</span>}
      </div>
      <div className="approvals-row">
        <span className="home-row__label">Approval classes</span>
        <ul className="approvals-classes" aria-live="polite">
          {CLASSES.map((c) => {
            const signed = c.signed.includes(a.draft.def)
            return (
              <li key={c.name} aria-label={`${c.name}: ${signed ? "signature needed" : "no signature"}`} data-signed={signed}>
                <span className="approvals-mark" aria-hidden="true"><SignIcon signed={signed} /></span>
                <span><span className="approvals-class">{c.name}:</span> <span className="approvals-example">e.g. {c.example}</span></span>
              </li>
            )
          })}
        </ul>
      </div>
    </div>
  )
}

/** The homes that lack a record, with "Send again"; nothing where none does. */
function Missing({ what, homes, busy, again }: { what: string; homes: string[]; busy: boolean; again: () => void }) {
  if (homes.length === 0) return null
  return (
    <div className="approvals-missing" role="status">
      <span>{what}: {homes.join(", ")}</span>
      <button type="button" disabled={busy} onClick={again}>Send again</button>
    </div>
  )
}

export function NoteLine({ note }: { note: Note | null }) {
  if (note === null) return null
  return <p className="homes-note homes-card__note" role="status">{note.text}{note.login && <> <a href={note.login}>Sign in again</a></>}</p>
}

/** "Default Settings" on the Manage page (ADR-025's amendment of 2026-12-23, point 11; #1379, RT-6.52 step 1b):
 * the default setting for all homes, signed with a passkey, and the person's passkeys. For a person who owns a
 * home or belongs to one. `inRow`: a home's open forms hold the change's "Sign"; `notesInRow`: what the signing
 * said stands there, beside the "Sign" that was clicked (#1594). `onMe`: `/v1/me` after a fresh login. */
export function SignedApprovals({ a, f, s, all, api, me, cards, data, inRow = false, notesInRow = false, onMe }: {
  a: Approvals; f: Foreign; s: SettingsSigning; all?: SignAll
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; data: HomesAnswer; inRow?: boolean; notesInRow?: boolean
  onMe?: (me: Operator) => void
}) {
  const homes = approvalHomes(data)
  if (homes.length === 0) return null // nothing of theirs to send for
  return (
    <section className="homes-card approvals" aria-label={BOX_TITLE}>
      <Head a={a} f={f} s={s} all={all} inRow={inRow} />
      {a.anchor !== "" && <Setting a={a} />}
      {a.anchor !== "" && <ForeignDefault f={f} />}
      <Missing what="Not updated" homes={a.missing} busy={a.busy} again={a.again} />
      <Missing what={`${FOREIGN_LABEL}, not updated`} homes={f.missing} busy={f.busy} again={f.again} />
      {!notesInRow && <><NoteLine note={a.note} /><NoteLine note={f.note} /></>}
      <div className="homes-card__body">
        <TrustPanel api={api} me={me} cards={cards} homes={homes} onKeys={a.setView} onMe={onMe} />
      </div>
      {a.asking && <OffDialog onCancel={a.cancelOff} onConfirm={a.confirmOff} />}
      {s.asksOff && <OffDialog onCancel={s.cancel} onConfirm={s.confirmOff} />}
      <GestureDialog f={f} s={s} data={data} />
      {all && <SignAllDialog run={all.run} act={all.act} />}
    </section>
  )
}
