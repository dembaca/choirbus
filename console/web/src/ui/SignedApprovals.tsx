import type { AgentCard, ConsoleApi, HomesAnswer, Operator } from "../api/types"
import { APPROVAL_LEVELS, type ApprovalLevel } from "../trust/signedobj"
import { ClockIcon, RenewIcon, SignIcon } from "./icons"
import { endsSoon, shortDay } from "./term"
import { SignPair } from "./ApprovalsHome"
import { approvalHomes } from "./approvalsSign"
import { DEFAULT_LABEL, LEVEL_NAMES } from "./approvalsState"
import { TrustPanel } from "./Trust"
import { NoteLine, NoteText } from "./TrustParts"
import type { Approvals, Note } from "./useApprovals"
import { FOREIGN_LABEL, ForeignDefault } from "./ForeignRequests"
import { GestureDialog } from "./GestureDialog"
import type { Foreign } from "./useForeign"
import { earliestEnd } from "./foreignState"
import type { SettingsSigning } from "./useSettingsSigning"
import { NotSigned } from "./NotSigned"
import { BothUnread, notRead, SettingState } from "./SettingState"
import { undecided } from "./standing"
import { SignAllDialog } from "./SignAllDialog"
import type { SignAll } from "./useSignAll"

// The box's title.
export const BOX_TITLE = "Default Settings"
export { DEFAULT_LABEL }

/** The three approval classes and the levels at which each needs a signature (the amendment's table). */
const CLASSES: { name: string; example: string; signed: readonly ApprovalLevel[] }[] = [
  { name: "Routine", example: "issues, CI", signed: ["all"] },
  { name: "Impact", example: "merge, release, deploy", signed: ["all", "most"] },
  { name: "Host", example: "your machine, deletions", signed: ["all", "most", "host"] },
]

export const OFF_QUESTION = "Turn signing off?"
export const OFF_WARNING = "Be aware that anyone with access to your Mattermost account can approve as you without a second authentication factor."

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

/** The end of a setting that ends (`earliestEnd`); in its last 7 days it and "Renew" turn amber (#1493). */
function Term({ until, now }: { until: number; now: number }) {
  if (!endsSoon(until, now)) return <span className="homes-note">until {shortDay(until)}</span>
  return <span className="term-soon"><ClockIcon />until {shortDay(until)}</span>
}

/** How many settings wait for a signature, and the way to sign them; not beside a pick's own "Sign".
 * `off` (#1812): no home of the person's own agents may be written, so this "Sign" stays off too, and says so. */
function Due({ all, off }: { all: SignAll | undefined; off?: string }) {
  if (all === undefined || all.due === 0) return null
  return (
    <>
      <NotSigned mark="due" count={all.due} />
      <button type="button" className="homes-primary" disabled={all.busy || off !== undefined} title={off} onClick={all.open}>Sign</button>
    </>
  )
}

/** The head while nothing is picked: when the settings end, "Renew" (not beside "Sign", which does the same) and what
 * waits for a signature. Exported for its test. */
export function Quiet({ a, f, s, all }: { a: Approvals; f: Foreign; s: SettingsSigning; all: SignAll | undefined }) {
  const ends = earliestEnd(a.held, f.saved, a.now)
  const soon = endsSoon(ends, a.now) || a.ended !== null || f.ended !== null
  const due = (all?.due ?? 0) > 0
  return (
    <>
      {ends !== null && <Term until={ends} now={a.now} />}
      {s.renewable && !due && (
        <button type="button" className={`homes-icon approvals-renew${soon ? " approvals-renew--soon" : ""}`} title={s.boxOff ?? "Renew"} aria-label="Renew"
          disabled={s.busy || s.boxOff !== undefined} onClick={s.renew}><RenewIcon /></button>
      )}
      <Due all={all} off={s.boxOff} />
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

function Setting({ a, told }: { a: Approvals; told: boolean }) {
  return (
    <div className="approvals-body">
      <div className="approvals-row">
        <span className="home-row__label">{DEFAULT_LABEL}</span>
        <fieldset className="approvals-levels" aria-label={DEFAULT_LABEL} disabled={a.busy || a.locked}>
          {APPROVAL_LEVELS.map((l) => (
            <button key={l} type="button" aria-pressed={a.pressed === l} onClick={() => { a.pick(l) }}>{LEVEL_NAMES[l]}</button>
          ))}
        </fieldset>
        {a.pending && (a.standing === "started" || a.draft.def !== a.base.def) && <span className="approvals-moves">{a.standing === "started" ? "—" : LEVEL_NAMES[a.base.def]} → {LEVEL_NAMES[a.draft.def]}</span>}
        <SettingState s={a} label={DEFAULT_LABEL} told={told} />
      </div>
      {!a.locked && !undecided(a) && <Classes level={a.draft.def} />}
    </div>
  )
}

/** Which approvals need a signature at `level`; after a setting's end that is "All". */
function Classes({ level }: { level: ApprovalLevel }) {
  return (
    <div className="approvals-row">
      <span className="home-row__label">Approval classes</span>
      <ul className="approvals-classes" aria-live="polite">
        {CLASSES.map((c) => {
          const signed = c.signed.includes(level)
          return (
            <li key={c.name} aria-label={`${c.name}: ${signed ? "signature needed" : "no signature"}`} data-signed={signed}>
              <span className="approvals-mark" aria-hidden="true"><SignIcon signed={signed} /></span>
              <span><span className="approvals-class">{c.name}:</span> <span className="approvals-example">e.g. {c.example}</span></span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/** The homes that lack a record, with "Send again" and beside it what came of the last click, which stays once no
 * home lacks the record any more, and then is no warning (RT-6.52 step 1b). */
function Missing({ what, homes, busy, again, note }: { what: string; homes: string[]; busy: boolean; again: () => void; note: Note | null }) {
  if (homes.length === 0 && note === null) return null
  return (
    <div className={homes.length > 0 ? "approvals-missing" : "approvals-answer"} role="status">
      {homes.length > 0 && <span>{what}: {homes.join(", ")}</span>}
      {note && <span className="homes-note"><NoteText note={note} /></span>}
      {homes.length > 0 && <button type="button" disabled={busy} onClick={again}>Send again</button>}
    </div>
  )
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
  const told = notRead(a) && notRead(f)
  return (
    <section className="homes-card approvals" aria-label={BOX_TITLE}>
      <Head a={a} f={f} s={s} all={all} inRow={inRow} />
      {a.anchor !== "" && <><BothUnread of={[a, f]} label={BOX_TITLE} /><Setting a={a} told={told} /><ForeignDefault f={f} told={told} /></>}
      <Missing what="Not updated" homes={a.missing} busy={a.busy} again={a.again} note={a.againNote} />
      <Missing what={`${FOREIGN_LABEL}, not updated`} homes={f.missing} busy={f.busy} again={f.again} note={f.againNote} />
      {!notesInRow && <><NoteLine note={a.note} /><NoteLine note={f.note} /></>}
      <div className="homes-card__body">
        <TrustPanel api={api} me={me} cards={cards} homes={homes} onKeys={a.setView} onMe={onMe} />
      </div>
      {a.asking && <OffDialog onCancel={a.cancelOff} onConfirm={a.confirmOff} />}
      {s.asksOff && <OffDialog onCancel={s.cancel} onConfirm={s.confirmOff} />}
      <GestureDialog a={a} f={f} s={s} data={data} />
      {all && <SignAllDialog run={all.run} act={all.act} busy={all.busy} note={all.note} />}
    </section>
  )
}
