import { useCallback, useEffect, useRef, useState, type ReactNode } from "react"
import { TrustRefused } from "../api/types"
import { FRESH_NOTES, otherPerson } from "./freshLogin"
import type { AgentCard, AgentsBy, ChatGapWhy, ChatPeopleRow, ConsoleApi, HomeAct, HomeAgents, HomeRecord, HomesAnswer, JoinEntry, MemberHome, MyAgent, Operator } from "../api/types"
import { SignedOutError } from "../api/http"
import { TrustSection } from "./Trust"
import { useHomeSettings } from "./homeSettings"
import { OtherHomes, followSignerOf } from "./TrustFollow"
import { NotSigned } from "./NotSigned"
import { NoAgentHere } from "./NoAgentHere"
import { gestureCancelled, MandateChoice, MandateBy, MANDATE_END_PENDING, mandateBothFailedText, mandateEndFailedText, mandateEndPending, mandateHalfText, mandateKept, mandateProblem, mandateRemoved, mandateSay, mandateSentText, mandateUnsignedMark, signMandate } from "./MandateSign"
import type { OwnRead } from "./ownRead"
import { patternKept, patternNow, PatternSwitch, type PatternBy } from "./PatternSwitch"
import { onPatterns } from "../trust/patternStore"
import { noteEnd, onMandates, type SavedMandate } from "../trust/mandateStore"
import { keyState, type KeyState } from "../trust/unsigned"
import { failureText, loadKey, nowSec, useNow } from "./TrustParts"
import { useHomeClose } from "./homeClose"
import { useMyAgents, agentIn, gated, maySave, NO_RIGHT_TIP, type Mine } from "./useMyAgents"
import { freshFirst, popsUp } from "./freshLogin"
import { gestureText } from "./signRun"
import { useLeft } from "./useLeft"
import { BotIcon, CrossIcon, Crown, HourglassIcon, PencilIcon, TrashIcon, ClockIcon } from "./icons"
import { endsSoon, shortDay } from "./term"
import "./Homes.css"

/** A home's name: `[a-z0-9][a-z0-9_-]{0,63}` (the login service's rule). */
export const HOME_NAME = /^[a-z0-9][a-z0-9_-]{0,63}$/

export const OFF_TEXT = "The Manage page is off on this console: its operator has not set the login service's address."
export const RETIRE_TEXT = "Retire this home? This cannot be undone."

/** A person by name; a missing name falls back to the sub's first 8 characters and "…". */
export function personName(names: Record<string, string>, sub: string): string {
  return names[sub] ?? (sub.length > 8 ? sub.slice(0, 8) + "…" : sub)
}

/** Usernames from a field: comma or space separated, empty parts dropped. */
export function namesOf(text: string): string[] {
  return text.split(/[\s,]+/).filter((n) => n !== "")
}

/** A home's state word: active, halted or retired. */
export function stateOf(home: HomeRecord): "active" | "halted" | "retired" {
  return home.retired ? "retired" : home.halt ? "halted" : "active"
}

/** What the owner typed behind a home's Edit; `purpose` left out shows the current one. */
export interface Draft { members: string; why: string; to: string; purpose?: string }
const EMPTY: Draft = { members: "", why: "", to: "" }

/** One act on a home: fire-and-forget, or a promise of why it failed (null it went through), for
 * the mandate's second step to await (#1383): the caller that does not look at it loses nothing. */
export type Act = (body: HomeAct) => void | Promise<string | null>

export const DEBUG_CATEGORIES = ["wake", "identity", "sig", "asks", "calls", "props", "crown"] as const
export const DEBUG_DURATIONS: readonly { sec: number; label: string }[] = [
  { sec: 900, label: "15 min" }, { sec: 3600, label: "1 h" }, { sec: 14400, label: "4 h" }, { sec: 86400, label: "24 h" },
]
/** What the owner has typed in the Coordination Settings and Debug; a field left out shows the current setting. */
export interface AgentsDraft {
  mHome?: string
  until?: string
  note?: string
  cats?: string[]
  forSec?: number
}
const AGENTS_EMPTY: AgentsDraft = {}

/** "set by <name>" for a setting's record, as a tooltip's text. */
function setBy(who: AgentsBy): string {
  // `by` is the setter's username as the login service wrote it, no sub to look up
  return `set by ${who.by}`
}

/** " (set by <name>)" with the record's full time as its tooltip; nothing while nobody has set it (#1800). */
function SetBy({ who }: { who: AgentsBy | undefined }) {
  // `by` is the setter's username as the login service wrote it, no sub to look up
  return who ? <> (<span title={who.at}>set by {who.by}</span>)</> : null
}

/** The categories of a debug setting that has not run out at `now` (ms). */
export function debugNow(agents: HomeAgents | undefined, now: number): string[] {
  const d = agents?.debug
  return d && Date.parse(d.until) > now ? d.categories : []
}

/** Whether something is typed or picked in an open home that no Save has sent yet. */
export function homeDirty(home: HomeRecord, draft: Draft = EMPTY, agents: AgentsDraft = AGENTS_EMPTY, now = Date.now()): boolean {
  if ([draft.members, draft.why, draft.to].some((t) => t.trim() !== "")) return true
  if (draft.purpose !== undefined && draft.purpose.trim() !== (home.purpose ?? "")) return true
  return agentsDirty(home.agents, agents, now)
}

/** Each picked setting beside what stands: unsaved where the two differ. */
function agentsDirty(a: HomeAgents | undefined, d: AgentsDraft, now: number): boolean {
  const m: Partial<NonNullable<HomeAgents["mandate"]>> = a?.mandate ?? {}
  const list = (cats: string[]) => [...cats].sort().join()
  const pairs: [string | number | undefined, string | number][] = [
    [d.mHome?.trim(), m.home ?? ""], [d.until, m.until ?? ""],
    [d.note?.trim(), m.note ?? ""], [d.forSec, 3600], [d.cats && list(d.cats), list(debugNow(a, now))],
  ]
  return pairs.some(([picked, stands]) => picked !== undefined && picked !== stands)
}

interface SettingProps {
  h: string
  a: HomeAgents | undefined
  d: AgentsDraft
  set: (patch: Partial<AgentsDraft>) => void
  onAct: Act
}

/** "home until day, note" of a mandate. */
function mandateText(m: NonNullable<HomeAgents["mandate"]>): string {
  return `${m.home}${m.until ? ` until ${m.until}` : ""}${m.note ? `, ${m.note}` : ""}`
}

const DAY_MS = 86_400_000

/** When a mandate ends as the hosts count it (RT-6.26 step 3, `mandate.until_ms`): 7 days after it
 * was set, or at the start of `until` (UTC), never later than 30 days after it was set; null when
 * its time cannot be read. */
export function mandateEnd(m: NonNullable<HomeAgents["mandate"]>): number | null {
  const at = Date.parse(m.at)
  if (Number.isNaN(at)) return null
  if (!m.until) return at + 7 * DAY_MS
  const day = Date.parse(`${m.until}T00:00:00Z`)
  return Number.isNaN(day) ? null : Math.min(day, at + 30 * DAY_MS)
}

/** An ended or ending mandate (#1264): `expired <date>` once it ended, `expires in …` within 24 h,
 * null while it holds longer. The record stays: it is the person's signed decision, never removed
 * by a timer, and the hosts ignore it after its end themselves (RT-6.26). */
export function mandateLook(m: NonNullable<HomeAgents["mandate"]>, now: number): { text: string; tone: "expired" | "soon" } | null {
  const end = mandateEnd(m)
  if (end === null) return null
  const left = end - now
  if (left <= 0) return { text: `expired ${new Date(end).toISOString().slice(0, 10)}`, tone: "expired" }
  if (left >= DAY_MS) return null
  const hours = Math.floor(left / 3_600_000)
  return { text: `expires in ${hours > 0 ? `${hours} h` : `${Math.max(1, Math.ceil(left / 60_000))} min`}`, tone: "soon" }
}

/** The mark beside a mandate (#1264), inline so its line keeps one line's height: `expired <date>` in red once
 * it ended, a yellow hourglass with `expires in …` as its label and tooltip within its last 24 h. `now` is the
 * page's clock, renewed each minute (`useNow` in HomesPage), so an open page turns it by itself. */
function MandateMark({ m, now }: { m?: HomeAgents["mandate"]; now: number }) {
  const look = m ? mandateLook(m, now) : null
  if (look === null) return null
  if (look.tone === "expired") return <span className="homes-mandate homes-mandate--expired" role="status">{look.text}</span>
  return (
    <span className="homes-mandate homes-mandate--soon" role="img" aria-label={look.text} title={look.text}>
      <HourglassIcon />
    </span>
  )
}

/** The end date beside "Tasks from": in the mandate's last 7 days the amber marker of a setting's end (#1493),
 * until its last 24 h: there the hourglass of MandateMark stands, never both. */
function MandateUntil({ m, now = Date.now() }: { m: NonNullable<HomeAgents["mandate"]>; now?: number }) {
  const end = mandateEnd(m)
  if (end === null || !endsSoon(end / 1000, now / 1000) || mandateLook(m, now) !== null) return <span className="home-row__note">until {m.until}</span>
  return <span className="term-soon"><ClockIcon />until {shortDay(Date.parse(`${m.until}T00:00:00Z`) / 1000, "UTC")}</span>
}

/** The homes whose coordinator the selector offers beside the home's own: the person's and those they belong to. */
export interface TaskHomes { own: string[]; member: string[] }
const NO_TASK_HOMES: TaskHomes = { own: [], member: [] }

export function taskHomes(data: HomesAnswer, home: string): TaskHomes {
  const own = data.owned.filter((o) => stateOf(o) !== "retired" && o.name !== home).map((o) => o.name)
  const member = (data.member ?? []).filter((m) => m.state !== "retired" && m.name !== home && !own.includes(m.name)).map((m) => m.name)
  return { own, member }
}

function HomeOptions({ label, homes }: { label: string; homes: string[] }) {
  if (homes.length === 0) return null
  return <optgroup label={label}>{homes.map((o) => <option key={o} value={o}>Coordinator of {o}</option>)}</optgroup>
}

/** "Accept tasks from": empty is the home's own coordinator, saving it ends the mandate. A home the record
 * names that neither list holds keeps an option of its own, so the selector shows what stands. */
function TasksSelect({ h, value, homes, onPick, locked }: { h: string; value: string; homes: TaskHomes; onPick: (home: string) => void; locked?: boolean }) {
  const unlisted = value !== "" && !homes.own.includes(value) && !homes.member.includes(value)
  return (
    <select aria-label={`Whose coordinator gives tasks in ${h}`} disabled={locked} value={value} onChange={(e) => { onPick(e.target.value) }}>
      <option value="">{"This home's coordinator"}</option>
      {unlisted && <option value={value}>Coordinator of {value}</option>}
      <HomeOptions label="Your homes" homes={homes.own} />
      <HomeOptions label="Homes you belong to" homes={homes.member} />
    </select>
  )
}

/** The mandate's fields as typed, a field left out showing the current one. */
function mandateTyped(a: HomeAgents | undefined, d: AgentsDraft) {
  return { mHome: d.mHome ?? a?.mandate?.home ?? "", until: d.until ?? a?.mandate?.until ?? "", note: d.note ?? a?.mandate?.note ?? "" }
}

/** Whether a picked end is something to save (`null`) or there is nothing to save (`undefined`): where a mandate
 * stands, where one was picked with a passkey ready, or where this browser noted an end still to sign. */
function mandateEndToSave(a: HomeAgents | undefined, d: AgentsDraft, ready: boolean, signedEnd: boolean): null | undefined {
  return a?.mandate || (d.mHome !== undefined && ready) || signedEnd ? null : undefined
}

/** What "Save" sends: the mandate of the home picked; null, which ends the one that stands, for the home's own
 * coordinator; undefined where there is nothing to save. With a passkey the end is always something to save
 * once it is picked (#1383): a signed mandate ends without the bridge's record too; the buttons without a
 * signature keep waiting for a mandate that stands. `signedEnd` (#1383): this browser keeps an unexpired
 * signed mandate for the home — on a fresh page without a bridge record the select already shows "This home's
 * coordinator", so picking it again fires no change; the saved record is what says there is something to end.
 * So does an end this browser noted as still to sign (`mandateEndPending`): its record did not arrive. */
function mandateToSave(a: HomeAgents | undefined, d: AgentsDraft, ready = false, signedEnd = false) {
  const typed = mandateTyped(a, d), home = typed.mHome.trim(), note = typed.note.trim()
  if (home === "") return mandateEndToSave(a, d, ready, signedEnd)
  if (!HOME_NAME.test(home) || typed.note.length > 200) return undefined
  return { home, ...(typed.until ? { until: typed.until } : {}), ...(note ? { note } : {}) }
}

/** The confirm dialog before the passkey (#1383): everything the record says, the end named as the selector
 * names it. */
function MandateAsk({ h, coordinator, day, note, busy, onSign, onCancel }: {
  h: string; coordinator: string; day: string; note: string; busy: boolean; onSign: () => void; onCancel: () => void
}) {
  return (
    <div className="approvals-scrim" onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel() } }}>
      <section className="approvals-ask" role="dialog" aria-modal="true" aria-label="After signing">
        <h3>After signing</h3>
        <p>
          <span className="foreign-after__home">{h}:</span>{" "}
          {coordinator === "" ? "This home's coordinator" : <><Crown /> of {coordinator} until {day}{note !== "" ? `, ${note}` : ""}</>}
        </p>
        <div className="approvals-buttons">
          <button type="button" autoFocus onClick={onCancel}>Cancel</button>
          <button type="button" className="homes-primary" disabled={busy} onClick={onSign}>Sign</button>
        </div>
      </section>
    </div>
  )
}

/** The line after both steps of a save, with the refusal's own login link where it has one. `signed` is the
 * record's failure as `gestureText` names it, null where the record went; `second` is the login service's
 * answer, null where it went through. */
function mandateAnswer(signed: string | null, refused: unknown, second: string | null | void, end: boolean,
  setLine: (line: { text: string; login: string | null } | null) => void): void {
  if (signed !== null && typeof second === "string") {
    // both steps failed (#1383): the entry was not ended either, whatever its step alone would say
    setLine({ text: mandateBothFailedText(signed, second), login: refused instanceof TrustRefused ? refused.login : null })
  } else if (signed !== null) {
    setLine({ text: mandateEndFailedText(signed), login: refused instanceof TrustRefused ? refused.login : null })
  } else if (typeof second === "string") setLine({ text: mandateHalfText(end, second), login: null })
  else setLine({ text: mandateSentText(end), login: null })
}

/** The line after a save: what each step did, with the refusal's own login link where it has one. */
function MandateLine({ line }: { line: { text: string; login: string | null } | null }) {
  if (line === null) return null
  return (
    <p className="homes-note homes-follow__line" role="status">
      {line.text}{line.login !== null && <> <a href={line.login}>Sign in again</a></>}
    </p>
  )
}

/** "Save with passkey": off where there is nothing to save, the record's rules refuse the choice, a save runs,
 * or the home may not be saved now. */
function MandateSaveButton({ h, mandate, problem, busy, off, onClick }: {
  h: string; mandate: { home: string; until?: string; note?: string } | null | undefined
  problem: string | null; busy: boolean; off: boolean; onClick: () => void
}) {
  return (
    <button type="button" className="homes-primary" disabled={mandate === undefined || problem !== null || busy || off}
      title={off ? NO_RIGHT_TIP : undefined}
      aria-label={`Save the mandate of ${h} with the passkey`}
      onClick={onClick}>Save with passkey</button>
  )
}

/** "Save with passkey" and what follows it (#1383): the confirm dialog, then the two steps — the signed
 * record to the home's trust subject first, then the same choice over the login service, as hosts without the
 * key, older hosts and the mandate holder's side read that entry. Both steps are awaited and the line says
 * what each did: a first step that fails sends nothing on for a setting; an end is still sent over the login
 * service, with the failure named (the hosts that pin the key end it only once the record reaches them) — but
 * where both steps fail the entry was not ended either (#1383); a second that fails leaves the signature
 * counting, with the page's notice saying so — another click tries both again. A cancelled gesture changes
 * nothing (#1383): neither step goes on. A login too old to send gets its fresh one in the pop-up before the
 * passkey is asked for (#1812, `freshFirst`); where none comes, the line says why, and a page left meanwhile
 * sends nothing. `noRight` keeps a mandate from being set; its end is not disabled — without an agent of hers
 * in the home the bus refuses the signed record, the line names that, and the entry is ended over the login
 * service all the same. An end whose record did not arrive is noted in this browser (`noteEnd`), whatever
 * the second step did: the hosts that pin the key still count the mandate, so the end stays to be signed. */
function MandatePasskey({ h, by, choice, mandate, quiet, onAct, noRight, fields }: {
  h: string; by: MandateBy; choice: MandateChoice
  /** The mandate's fields, before the button: locked while the save runs, the fresh login's pop-up included
   * (#1812) — the choice was taken at the click, and what is signed is what stands there. */
  fields: (locked: boolean) => ReactNode
  mandate: { home: string; until?: string; note?: string } | null | undefined
  /** Whether the fields were never touched: the record's own rules are not said yet (#1383). */
  quiet: boolean
  onAct: Act
  /** The home's settings may not be saved now (#1812): the passkey's button stays off until they may —
   * for a mandate that is set; its end is not disabled. */
  noRight?: boolean
}) {
  const [ask, setAsk] = useState(false)
  const [busy, setBusy] = useState(false)
  const [line, setLine] = useState<{ text: string; login: string | null } | null>(null)
  const end = choice.coordinator === ""
  const off = noRight === true && !end // an end is not disabled (#1812)
  const left = useLeft()
  const problem = mandateProblem(choice, nowSec())
  const say = (text: string, e?: unknown): void => {
    setLine({ text, login: e instanceof TrustRefused ? e.login : null })
  }
  const save = async (): Promise<void> => {
    if (busy || mandate === undefined) return
    setAsk(false)
    // before the passkey: the login would refuse the send anyway
    const byClick = !popsUp(by.fresh)
    if (!await freshFirst(by.api, by.fresh, { setBusy, setNote: setLine }) || left()) return
    setBusy(true) // one gesture at a time: a second click starts no second passkey request
    const began = Date.now()
    setLine({ text: "Waiting for your passkey…", login: null })
    let signed: string | null = null
    let refused: unknown = null
    try {
      await signMandate(by, h, choice, nowSec())
    } catch (e: unknown) {
      signed = gestureText(e, { byClick, ms: Date.now() - began }) // the record did not reach the trust subject
      refused = e
      if (gestureCancelled(e)) { // a cancelled gesture changes nothing (#1383): neither step goes on
        say(signed, refused); setBusy(false); return
      }
      if (!end) { say(signed, refused); setBusy(false); return } // nothing was sent on
      noteEnd(by.anchor, h, nowSec()) // the end is still to sign, after a reload too
    }
    const second = await onAct({ act: "agents", home: h, mandate }) // the login service, as today
    mandateAnswer(signed, refused, second, end, setLine)
    setBusy(false)
  }
  return (
    <>
      {fields(busy)}
      <MandateSaveButton h={h} mandate={mandate} problem={problem} busy={busy} off={off}
        onClick={() => { setLine(null); setAsk(true) }} />
      {!quiet && problem !== null && <p className="homes-note homes-follow__line" role="alert">{problem}</p>}
      <MandateLine line={line} />
      {ask && <MandateAsk h={h} {...mandateSay(choice, nowSec())} busy={busy} onSign={() => { void save() }} onCancel={() => { setAsk(false) }} />}
    </>
  )
}

/** "Accept tasks from", on the line of the home's coordinator switch: its label with the mandate's mark, the
 * fields and Save. Who set the mandate is the label's tooltip. With the person's passkey (#1383) "Save with
 * passkey" signs the record first (MandatePasskey), and with a key list that is not read (keyState) no button
 * works until it is: only where no key ever was do the buttons without a signature show. No hooks: the drafts
 * live in the page. */
function MandateSetting({ h, a, d, set, onAct, now, homes, by, noRight }: SettingProps & { now: number; homes: TaskHomes; by?: MandateBy; noRight?: boolean }) {
  const { mHome, until, note } = mandateTyped(a, d)
  const { ready, keys, unsigned } = mandateKeys(by)
  const { saved, savedLive, mark, pending } = mandateStands(a, by, h, ready, now)
  const mandate = mandateToSave(a, d, ready, savedLive || pending)
  const choice: MandateChoice = { coordinator: mHome.trim(), untilDay: until, note }
  const fields = (locked: boolean) => <MandateFields h={h} typed={{ mHome, until, note }} homes={homes} set={set} locked={locked} />
  return (
    <div className="homes-field homes-mandate-setting">
      <MandateLabel a={a} now={now} mark={mark} saved={savedLive ? saved : null} pending={pending} />
      {a?.mandate === undefined && d.mHome === undefined && <MandateRemoved h={h} by={by} set={set} ready={ready} noRight={noRight} />}
      {ready && by !== undefined ? (
        <MandatePasskey h={h} by={by} choice={choice} mandate={mandate} fields={fields}
          quiet={d.mHome === undefined && d.until === undefined} onAct={onAct} noRight={noRight} />
      ) : <>{fields(false)}{unsigned ? (
        <MandateUnsigned h={h} a={a} mandate={mandate} onAct={onAct} />
      ) : (
        <MandateLocked h={h} a={a} keys={keys} />
      )}</>}
    </div>
  )
}

/** The mandate's three fields: whose coordinator, until when, the note. `locked` while its save with the
 * passkey runs (#1812): nothing is changed under a gesture. */
function MandateFields({ h, typed, homes, set, locked }: {
  h: string; typed: ReturnType<typeof mandateTyped>; homes: TaskHomes; set: (patch: Partial<AgentsDraft>) => void; locked: boolean
}) {
  return (
    <>
      <TasksSelect h={h} value={typed.mHome.trim()} homes={homes} onPick={(v) => { set({ mHome: v }) }} locked={locked} />
      <input type="date" aria-label={`Mandate of ${h} until (optional)`} disabled={locked} value={typed.until}
        onChange={(e) => { set({ until: e.target.value }) }} />
      <input type="text" maxLength={200} aria-label={`Note of the mandate of ${h} (optional)`} placeholder="note (optional)"
        disabled={locked} value={typed.note} onChange={(e) => { set({ note: e.target.value }) }} />
    </>
  )
}

/** Whether a passkey of the person's can sign a mandate here: an anchor, a signer with its key, nothing unsigned. */
function mandateReady(by: MandateBy | undefined, signer: ReturnType<typeof followSignerOf> | null): boolean {
  return (by?.anchor ?? "") !== "" && signer !== null && signer.key !== null && !signer.unsigned
}

/** Whether a passkey of the person's can sign a mandate here (`ready`), what the key list says (`keys`), and
 * whether the old buttons without a signature show (`unsigned`): only where no key ever was. */
function mandateKeys(by: MandateBy | undefined) {
  const signer = by !== undefined ? followSignerOf(by.view, loadKey(by.anchor)?.cred ?? null, location.hostname) : null
  const ready = mandateReady(by, signer)
  const keys = by !== undefined ? keyState(by.view, loadKey(by.anchor)?.cred ?? null) : null
  const unsigned = !ready && (keys === null || keys === "never") // the old buttons only where no key ever was
  return { ready, keys, unsigned }
}

/** What stands for the home: the mandate this browser signed, whether it still runs, the mark beside the
 * label, and whether an end is noted here as still to sign (`pending`). */
function mandateStands(a: HomeAgents | undefined, by: MandateBy | undefined, h: string, ready: boolean, now: number) {
  const saved = mandateKept(by, h) // what this browser signed, kept per anchor and home
  const savedLive = saved !== null && saved.coordinator !== "" && nowSec() < saved.until
  const look = a?.mandate !== undefined ? mandateLook(a.mandate, now) : null
  // no "not signed" beside "expired" (#1383): what stands is over, not unsiged
  const mark = look !== null && look.tone === "expired"
    ? null : mandateUnsignedMark(saved, a?.mandate, ready, nowSec())
  return { saved, savedLive, mark, pending: mandateEndPending(by, h, ready, nowSec()) }
}

/** The label of "Accept tasks from" with the mandate's mark; `saved`: the mandate this browser signed, while it
 * runs; `pending`: an end whose signed record did not arrive is still to sign. */
function MandateLabel({ a, now, mark, saved, pending }: { a: HomeAgents | undefined; now: number; mark: "due" | null; saved: SavedMandate | null; pending: boolean }) {
  return (
    <>
      <span className="homes-setting__now" title={a?.mandate ? setBy(a.mandate) : undefined}>
        Accept tasks from{a?.mandate && <> <MandateMark m={a.mandate} now={now} /></>}
      </span>
      <NotSigned mark={mark} />
      {/* the saved mandate this browser signed, shown where no entry of the bridge stands (#1383):
          it is what the hosts that pin the key count, and what a fresh page can end */}
      {a?.mandate === undefined && saved !== null && (
        <span className="home-row__note" title={`signed here at ${new Date(saved.iat * 1000).toISOString().slice(0, 10)}`}>
          signed: <Crown /> of {saved.coordinator} until {new Date(saved.until * 1000).toISOString().slice(0, 10)}
        </span>
      )}
      {pending && <span className="home-row__note">{MANDATE_END_PENDING}</span>}
    </>
  )
}

/** Where none stands since the passkey that signed it was removed (#1768). "Sign" puts it back into the fields, for
 * "Save with passkey": to the same end date, never a later one. */
function MandateRemoved({ h, by, set, ready, noRight }: Pick<SettingProps, "h" | "set"> & { by?: MandateBy; ready: boolean; noRight?: boolean }) {
  const was = mandateRemoved(by, h, nowSec())
  if (was === null) return null
  const again = { mHome: was.coordinator, until: new Date(was.until * 1000).toISOString().slice(0, 10), note: was.note }
  return (
    <span className="approvals-buttons">
      <span className="approvals-ends"><Crown /> of {was.coordinator}: passkey removed</span>
      {ready && <button type="button" className="homes-primary" aria-label={`Sign: the mandate of ${h}`} {...gated(noRight === true, false)}
        onClick={() => { set(again) }}>Sign</button>}
    </span>
  )
}

/** The buttons without a signature, where no key ever was: over the login service, as before #1383. */
function MandateUnsigned({ h, a, mandate, onAct }: {
  h: string; a: HomeAgents | undefined; mandate: { home: string; until?: string; note?: string } | null | undefined; onAct: Act
}) {
  return (
    <>
      <button type="button" disabled={mandate === undefined} aria-label={`Save the mandate of ${h}`}
        onClick={() => { if (mandate !== undefined) onAct({ act: "agents", home: h, mandate }) }}>Save</button>
      {a?.mandate && (
        <button type="button" aria-label={`End the mandate of ${h}`}
          onClick={() => { onAct({ act: "agents", home: h, mandate: null }) }}>End mandate</button>
      )}
    </>
  )
}

/** The buttons while no passkey can sign and the old ones do not show: off, saying why. */
function MandateLocked({ h, a, keys }: { h: string; a: HomeAgents | undefined; keys: KeyState | null }) {
  return (
    <>
      <button type="button" disabled aria-label={`Save the mandate of ${h}`}
        title={keys === "gone" ? "All your passkeys were removed: add one to sign."
          : "Your key list is not read yet"}>Save</button>
      {a?.mandate && (
        <button type="button" disabled aria-label={`End the mandate of ${h}`}
          title={keys === "gone" ? "All your passkeys were removed: add one to sign."
            : "Your key list is not read yet"}>End mandate</button>
      )}
    </>
  )
}

function DebugSetting({ h, a, d, set, onAct, now }: SettingProps & { now: number }) {
  const live = debugNow(a, now)
  const cats = d.cats ?? live
  const forSec = d.forSec ?? 3600
  const shown = live.length > 0 && a?.debug ? <>{`${live.join(", ")} until ${a.debug.until}`}<SetBy who={a.debug} /></> : "none"
  return (
    <div className="homes-setting">
      <span className="homes-setting__now">Debug: {shown}</span>
      <div className="homes-field">
        {DEBUG_CATEGORIES.map((c) => (
          <label key={c}><input type="checkbox" aria-label={`Debug ${c} in ${h}`} checked={cats.includes(c)}
            onChange={(e) => { set({ cats: e.target.checked ? [...cats, c] : cats.filter((x) => x !== c) }) }} /> {c}</label>
        ))}
        <select aria-label={`Debug duration for ${h}`} value={forSec}
          onChange={(e) => { set({ forSec: Number(e.target.value) }) }}>
          {DEBUG_DURATIONS.map((o) => <option key={o.sec} value={o.sec}>{o.label}</option>)}
        </select>
        <button type="button" disabled={cats.length === 0} aria-label={`Save the debug setting of ${h}`}
          onClick={() => { onAct({ act: "agents", home: h, debug: { categories: cats, for_sec: forSec } }) }}>Save</button>
        <button type="button" aria-label={`Switch debug off in ${h}`}
          onClick={() => { onAct({ act: "agents", home: h, debug: null }) }}>Debug off</button>
      </div>
    </div>
  )
}

interface SectionProps {
  home: HomeRecord
  draft?: AgentsDraft
  setDraft?: (patch: Partial<AgentsDraft>) => void
  onAct: Act
  now?: number
}

const settingProps = ({ home, draft, setDraft, onAct }: SectionProps): SettingProps =>
  ({ h: home.name, a: home.agents, d: draft ?? AGENTS_EMPTY, set: setDraft ?? (() => {}), onAct })

/** One home's coordinator switch with "Accept tasks from" on its line, and below them the signed settings' "Sign" and "Discard"
 * (`pair`, #1594). No hooks: the drafts live in the page. `noRight` (#1812): the home's settings may not be saved now,
 * so the switch's and the mandate's passkey buttons stay off until they may. */
export function CoordinationSettings(p: SectionProps & { signing?: ReactNode; pair?: ReactNode; homes?: TaskHomes; by?: PatternBy; noRight?: boolean }) {
  const s = settingProps(p)
  const tasks = <MandateSetting {...s} now={p.now ?? Date.now()} homes={p.homes ?? NO_TASK_HOMES} by={p.by} noRight={p.noRight} />
  return (
    <section className="homes-section" aria-label={`Coordination Settings of ${s.h}`}>
      <h3 className="homes-add__title">Coordination Settings</h3>
      <div className="homes-coord">
        {p.by ? <PatternSwitch key={s.h} home={s.h} by={p.by} tasks={tasks} noRight={p.noRight} /> : tasks}
        {p.signing}
      </div>
      {p.pair}
    </section>
  )
}

/** One home's debug setting, folded until asked for. */
export function DebugSection(p: SectionProps) {
  return (
    <details className="homes-section homes-debug" aria-label={`Debug of ${p.home.name}`}>
      <summary><h3 className="homes-add__title">Debug</h3></summary>
      <DebugSetting {...settingProps(p)} now={p.now ?? Date.now()} />
    </details>
  )
}

/** A purpose's form, the login service's rule (`directory.ValidPurpose`) and the console
 * server's: at most 200 characters (code points), no control character (Cc). */
export function purposeOk(text: string): boolean {
  return [...text].length <= 200 && !/\p{Cc}/u.test(text)
}

/** The home's purpose behind its Edit: one line, Save sets it, an empty one clears it. No hooks. */
export function PurposeSetting({ home, draft, setDraft, onAct }: {
  home: HomeRecord
  draft: Draft
  setDraft: (patch: Partial<Draft>) => void
  onAct: Act
}) {
  const h = home.name
  const text = draft.purpose ?? home.purpose ?? ""
  return (
    <div className="homes-setting">
      <span className="homes-setting__now" aria-hidden="true">Description</span>
      <div className="homes-field">
        <input type="text" className="homes-wide" maxLength={200} aria-label={`Description of ${h}`} value={text}
          onChange={(e) => { setDraft({ purpose: e.target.value }) }} />
        <button type="button" disabled={!purposeOk(text.trim()) || text.trim() === (home.purpose ?? "")}
          aria-label={`Save the description of ${h}`}
          onClick={() => { onAct({ act: "purpose", home: h, purpose: text.trim() }) }}>Save</button>
      </div>
    </div>
  )
}

/** A home's members as chips, each but the owner's with its ×, which removes by id (a member
 * without a resolved name has no username to remove by); below them the field to add by username. */
export function MembersSetting({ home, names, draft, setDraft, onAct }: {
  home: HomeRecord
  names: Record<string, string>
  draft: Draft
  setDraft: (patch: Partial<Draft>) => void
  onAct: Act
}) {
  const h = home.name
  const people = namesOf(draft.members)
  return (
    <div className="homes-section homes-members" role="group" aria-label={`Members of ${h}`}>
      <h3 className="homes-add__title">Members</h3>
      <ul className="homes-people" aria-label={`Member list of ${h}`}>
        {(home.members ?? []).map((sub) => (
          <li key={sub} className="homes-person">
            <span>{personName(names, sub)}</span>
            {sub !== home.owner && (
              <button type="button" className="homes-person__x" aria-label={`Remove ${personName(names, sub)} from ${h}`}
                onClick={() => { onAct({ act: "members", home: h, remove: [sub] }) }}><CrossIcon /></button>
            )}
          </li>
        ))}
      </ul>
      <div className="homes-field">
        <input type="text" aria-label={`Usernames to add to ${h}`} placeholder="usernames"
          value={draft.members} onChange={(e) => { setDraft({ members: e.target.value }) }} />
        <button type="button" disabled={people.length === 0} aria-label={`Add members to ${h}`}
          onClick={() => { onAct({ act: "members", home: h, add_names: people }) }}>Add</button>
      </div>
    </div>
  )
}

/** Halt (or lift) and hand over (or withdraw) of one own home that is not retired. Retiring is the
 * row's Remove. No hooks: the drafts live in the page. */
export function HomeActions({ home, draft, setDraft, onAct }: {
  home: HomeRecord
  draft: Draft
  setDraft: (patch: Partial<Draft>) => void
  onAct: Act
}) {
  const h = home.name
  return (
    <section className="homes-section" aria-label={`Actions of ${h}`}>
      <h3 className="homes-add__title">Actions</h3>
      <div className="homes-actions">
        {home.halt ? (!home.halt.admin && (
          <div className="homes-field">
            <button type="button" aria-label={`Lift the halt of ${h}`}
              onClick={() => { onAct({ act: "lift", home: h }) }}>Lift</button>
          </div>
        )) : (
          <div className="homes-field">
            <input type="text" maxLength={200} aria-label={`Reason to halt ${h} (optional)`} placeholder="reason (optional)"
              value={draft.why} onChange={(e) => { setDraft({ why: e.target.value }) }} />
            <button type="button" aria-label={`Halt ${h}`}
              onClick={() => {
                const why = draft.why.trim()
                onAct(why ? { act: "halt", home: h, why } : { act: "halt", home: h })
              }}>Halt</button>
          </div>
        )}
        {home.offer ? (
          <div className="homes-field">
            <button type="button" aria-label={`Withdraw the offer of ${h}`}
              onClick={() => { onAct({ act: "withdraw", home: h }) }}>Withdraw</button>
          </div>
        ) : (
          <div className="homes-field">
            <input type="text" aria-label={`Username to hand ${h} over to`} placeholder="username"
              value={draft.to} onChange={(e) => { setDraft({ to: e.target.value }) }} />
            <button type="button" disabled={draft.to.trim() === ""} aria-label={`Hand ${h} over`}
              onClick={() => { onAct({ act: "handover", home: h, to: draft.to.trim() }) }}>Hand over</button>
          </div>
        )}
      </div>
    </section>
  )
}

type ChipKind = "ok" | "wait" | "idle"

/** A state word as a chip (the canvas's chips: green, orange, grey). */
export function Chip({ kind, children }: { kind: ChipKind; children: ReactNode }) {
  return <span className={`homes-chip homes-chip--${kind}`}>{children}</span>
}

/** A home's state as a chip: active, halted (with its reason, and whether an administrator
 * halted it) or retired. */
export function StateChip({ home }: { home: HomeRecord }) {
  const state = stateOf(home)
  const kind: ChipKind = state === "active" ? "ok" : state === "halted" ? "wait" : "idle"
  return (
    <Chip kind={kind}>
      {state}
      {state === "halted" && home.halt?.why ? `: ${home.halt.why}` : ""}
      {state === "halted" && home.halt?.admin ? " (by an administrator)" : ""}
    </Chip>
  )
}

/** Why a home grants no agent a login, or null (RT-6.50 step 8, `directory.Grants`): halted or
 * retired, or not public with no member; the owner is not counted either. A missing chat
 * binding is not one (ADR-032: it only decides the Mattermost mirror). */
export function noAgentsText(home: HomeRecord): string | null {
  const state = stateOf(home)
  if (state !== "active") return "carries no agents"
  if (!home.public && (home.members ?? []).length === 0) return "no members: no agent can join, the owner's neither"
  return null
}

/** "1 member", "n members": the row shows no names. */
export function membersText(count: number): string {
  return count === 1 ? "1 member" : `${count} members`
}

/** "no agent yet", "1 agent", "n agents"; null where the console does not know (a person
 * outside the operators group reads no agents). */
export function agentsText(count: number | undefined): string | null {
  if (count === undefined) return null
  return count === 0 ? "no agent yet" : count === 1 ? "1 agent" : `${count} agents`
}

/** The chat mirror's summary: the bound chat, or none. Its live state is a later step. */
export function mirrorText(home: HomeRecord): string {
  const bound = Object.keys(home.bindings ?? {})
  return bound.length === 0 ? "no chat channel" : bound.map((b) => b === "mattermost" ? "Mattermost" : b).join(", ")
}

/** What to do about a person who is not in the home's Mattermost channel, by the bridge's reason: the
 * words for the person themselves (`you`) and for someone else, whom the owner reads about. */
const GAP_TEXT: Record<ChatGapWhy, { you: string; other: string }> = {
  no_account: {
    you: "no Mattermost account is bound to you yet: log in to Mattermost once with the same account as here (Keycloak or LDAP); the channel fills within minutes",
    other: "no Mattermost account is bound to them yet: they log in to Mattermost once with the same account as in the console (Keycloak or LDAP)",
  },
  ambiguous: {
    you: "more than one Mattermost account belongs to you: an administrator must deactivate one",
    other: "more than one Mattermost account belongs to them: an administrator must deactivate one",
  },
  not_in_team: {
    you: "your Mattermost account is not in the bridge's team: ask a Mattermost administrator to add it",
    other: "their Mattermost account is not in the bridge's team: a Mattermost administrator adds it",
  },
  deactivated: { you: "your Mattermost account is deactivated", other: "their Mattermost account is deactivated" },
  bot: { you: "the Mattermost account bound to you is a bot", other: "the Mattermost account bound to them is a bot" },
  add_failed: { you: "Mattermost refused to add you: see the bridge's log", other: "Mattermost refused to add them: see the bridge's log" },
}

/** The line under a home's chat mirror (#1192, RT-6.50 step 12), or null for a home without a Mattermost
 * binding (no row). Never silent: "unknown" says so, "in" says so, and a gap says why and what to do. */
export function chatPeopleLine(row: ChatPeopleRow | undefined, names: Record<string, string>): { text: string; warn: boolean } | null {
  if (row === undefined) return null
  if (row.state === "unknown") return { text: "Whether you are in the Mattermost channel is not known yet.", warn: false }
  const others = (row.others ?? []).map((o) => `${o.sub !== undefined ? personName(names, o.sub) : (o.label ?? "someone")}: ${GAP_TEXT[o.why].other}`)
  const own = row.state === "not_in" && row.why !== undefined ? `You are not in the Mattermost channel yet: ${GAP_TEXT[row.why].you}.` : ""
  if (own === "" && others.length === 0) return { text: "You are in the Mattermost channel.", warn: false }
  return { text: [own, ...(others.length > 0 ? [`Not in the channel: ${others.join("; ")}.`] : [])].filter((t) => t !== "").join(" "), warn: true }
}

/** The line under the chat mirror, from `chatPeopleLine`; nothing without one. */
function ChatNote({ chat, names, hide }: { chat?: ChatPeopleRow; names: Record<string, string>; hide: boolean }) {
  const line = hide ? null : chatPeopleLine(chat, names)
  if (line === null) return null
  return <span className={`home-row__note${line.warn ? " home-row__note--warn" : ""}`} role="status">{line.text}</span>
}

type CellProps = { home: HomeRecord; open: boolean; now: number; onEdit: () => void; onAct: Act; noCoordinator?: boolean }

/** The chat mirror cell: the bound chat with a dot, or "no chat channel"; who is in it stands below the row. */
function MirrorCell({ home }: { home: HomeRecord }) {
  return (
    <div className="home-row__cell">
      <span className="home-row__label">Chat mirror</span>
      <span className="home-row__value">
        <span className={`homes-dot${Object.keys(home.bindings ?? {}).length > 0 ? " homes-dot--on" : ""}`} aria-hidden="true" />
        {mirrorText(home)}
      </span>
    </div>
  )
}

/** Renew and Remove beside an ended mandate (#1264): Renew opens the row's forms (never closes
 * them), Remove ends the record. */
function MandateActs({ home, open, now, onEdit, onAct }: CellProps) {
  const m = home.agents?.mandate
  if (!m || mandateLook(m, now)?.tone !== "expired") return null
  return (
    <span className="home-row__mandate-acts">
      <button type="button" aria-label={`Renew the mandate of ${home.name}`}
        onClick={() => { if (!open) onEdit() }}>Renew</button>
      <button type="button" aria-label={`Remove the mandate of ${home.name}`}
        onClick={() => { onAct({ act: "agents", home: home.name, mandate: null }) }}>Remove</button>
    </span>
  )
}

/** "Tasks from": the home's own coordinator, or under a mandate the coordinator of the home it names, its end
 * date and mark on the same line where they fit. With no coordinator a mandate does not apply (it is only kept
 * for switching back): the cell says just that. */
function TasksCell(p: CellProps) {
  const m = p.noCoordinator ? undefined : p.home.agents?.mandate
  const dated = m?.until && mandateLook(m, p.now)?.tone !== "expired"
  return (
    <div className="home-row__cell home-row__tasks">
      <span className="home-row__label">Tasks from</span>
      <span className="home-row__value">
        {m ? <span><Crown /> of {m.home}</span> : p.noCoordinator ? "No coordinator" : "Coordinator"}
        {dated && <MandateUntil m={m} now={p.now} />}
        <MandateMark m={m} now={p.now} />
      </span>
      {!p.noCoordinator && <MandateActs {...p} />}
    </div>
  )
}

/** The summary cells of a home that is not retired, in the grid's order: chat mirror, signed
 * approvals, foreign requests, tasks from (an ended mandate marked, with Renew and Remove, #1264). */
function SummaryCells({ approvals, ...p }: CellProps & { approvals?: ReactNode }) {
  return (
    <>
      <MirrorCell home={p.home} />
      {approvals ?? <div className="home-row__cell" />}
      <TasksCell {...p} />
    </>
  )
}

/** A row's buttons as icons: "Add agent" (where the page can open the drawer), "Edit" and "Remove". */
export function RowButton({ tip, label, className, onClick, children, ...rest }: {
  tip: string; label: string; className?: string; onClick: () => void; children: ReactNode
  "aria-expanded"?: boolean; "data-edit"?: string
}) {
  return (
    <button type="button" className={`homes-icon${className ? ` ${className}` : ""}`} title={tip} aria-label={label}
      onClick={onClick} {...rest}>{children}</button>
  )
}

/** A retired home's one cell instead of the summary (#1264): until when it counts against the limit
 * (`retired.at` plus the login service's term, `retired_term_sec`), else since when it is retired;
 * it has no chat mirror or mandate to show. */
export function retiredText(home: HomeRecord, termSec?: number): string {
  const at = home.retired?.at
  const ms = typeof at === "number" ? at * 1000 : typeof at === "string" ? Date.parse(at) : Number.NaN
  if (Number.isNaN(ms)) return "yes"
  if (termSec === undefined) return `since ${new Date(ms).toISOString().slice(0, 10)}`
  return `counts against your limit until ${new Date(ms + termSec * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC`
}

function RetiredCell({ home, termSec }: { home: HomeRecord; termSec?: number }) {
  return (
    <div className="home-row__cell home-row__cell--wide">
      <span className="home-row__label">Retired</span>
      <span className="home-row__value">{retiredText(home, termSec)}</span>
    </div>
  )
}

/** The name a home's row is opened by (`homeClose.ts`); a retired home has nothing to open. */
function liveName(home: HomeRecord): string | undefined {
  return stateOf(home) === "retired" ? undefined : home.name
}

/** One own home as the canvas's compact row: name, state, agents and member count, the four summary
 * cells, "Add agent", "Edit" and "Remove"; its forms open below on Edit or on a
 * click on the row (`useHomeClose`). No hooks. */
export function HomeRow({ home, names, agents, adHoc, noCoordinator, chat, open, onEdit, onAct, confirm, onAddAgent, retiredTermSec, now = Date.now(), approvals, children }: {
  home: HomeRecord
  /** The page's clock for the mandate's mark (#1264); now when left out. */
  now?: number
  /** The login service's term for a retired home (`retired_term_sec`, #1264). */
  retiredTermSec?: number
  names: Record<string, string>
  agents?: number
  /** The home's `ad-hoc` (adHocOf). */
  adHoc?: { crowned?: string } | null
  /** The home's switch stands on "No coordinator" (patternNow). */
  noCoordinator?: boolean
  /** Whether people are in the home's Mattermost channel (`chat_people`, #1192). */
  chat?: ChatPeopleRow
  open: boolean
  onEdit: () => void
  onAct: Act
  confirm: (text: string) => boolean
  /** Opens the "Add an agent" drawer with this home; none where the open home's note holds "Add agent" (#1812). */
  onAddAgent?: (home: string) => void
  /** The row's "Signed approvals" cell. */
  approvals?: ReactNode
  children?: ReactNode
}) {
  const h = home.name
  const retired = stateOf(home) === "retired"
  const count = agentsText(agents)
  const noAgents = noAgentsText(home)
  return (
    <li className={`home-row${open ? " home-row--open" : ""}`} aria-label={`Home ${h}`} data-home={liveName(home)}>
      <div className="home-row__main" data-cols="" data-row={liveName(home)}>
        <div className="home-row__id">
          <span className="home__name">{h}</span>
          {home.purpose && <span className="home-row__purpose">{home.purpose}</span>}
          <span className="home-row__sub">
            <StateChip home={home} />
            {!retired && <AdHocMarks adHoc={adHoc} />}
            {noAgents && <Chip kind="wait">{noAgents}</Chip>}
            {count && <span>{count}</span>}
            <span>{membersText((home.members ?? []).length)}</span>
            {home.offer && <span>offered to {personName(names, home.offer.to)}</span>}
          </span>
        </div>
        {retired ? <RetiredCell home={home} termSec={retiredTermSec} /> : <SummaryCells home={home} noCoordinator={noCoordinator} open={open} now={now} onEdit={onEdit} onAct={onAct} approvals={approvals} />}
        {!retired && (
          <div className="home-row__acts">
            {onAddAgent && <RowButton tip="Add agent" label={`Add agent to ${h}`} onClick={() => { onAddAgent(h) }}><BotIcon /></RowButton>}
            <RowButton tip="Edit" label={`Edit ${h}`} aria-expanded={open} data-edit="" onClick={onEdit}><PencilIcon /></RowButton>
            <RowButton tip="Remove" label={`Remove ${h}`} className="homes-danger"
              onClick={() => { if (confirm(RETIRE_TEXT)) onAct({ act: "retire", home: h }) }}><TrashIcon /></RowButton>
          </div>
        )}
        <ChatNote chat={chat} names={names} hide={retired} />
      </div>
      {open && !retired && <div className="home-row__edit">{children}</div>}
    </li>
  )
}

/** "Offered to you": each offered home, who offers it and its owner, with Accept and Decline.
 * The page shows it above Your homes only while something is offered. */
export function Inbox({ offered, names, onAct }: { offered: HomeRecord[]; names: Record<string, string>; onAct: Act }) {
  return (
    <section className="homes-card" aria-label="Offered to you">
      <div className="homes-card__head">
        <h2>Offered to you</h2>
        <span className="homes-card__sub">a home becomes yours once you accept it</span>
      </div>
      {offered.length === 0 ? <p className="homes-note homes-card__body">Nothing is offered to you.</p> : (
        <ul className="homes-list">
          {offered.map((home) => (
            <li key={home.name} className="home-row" aria-label={`Offered home ${home.name}`}>
              <div className="home-row__main">
                <div className="home-row__id">
                  <span className="home__name">{home.name}</span>
                  <span className="home-row__sub">
                    <span>Owner {personName(names, home.owner)}</span>
                    <span>Offered by {home.offer ? personName(names, home.offer.by) : "someone"}</span>
                  </span>
                </div>
                <div className="home-row__acts">
                  <button type="button" className="homes-primary" aria-label={`Accept ${home.name}`}
                    onClick={() => { onAct({ act: "accept", home: home.name }) }}>Accept</button>
                  <button type="button" aria-label={`Decline ${home.name}`}
                    onClick={() => { onAct({ act: "decline", home: home.name }) }}>Decline</button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

/** The create body: the name, a purpose only when one is typed, the Mattermost bridge only when
 * asked for. */
export function createAct(name: string, purpose: string, mattermost: boolean): HomeAct {
  const p = purpose.trim()
  return { act: "create", name, ...(p ? { purpose: p } : {}), ...(mattermost ? { bridges: ["mattermost"] } : {}) }
}

/** The create form behind "New home": a name, what it is for (optional), and, optionally, the
 * Mattermost bridge. */
export function CreateForm({ name, purpose = "", mattermost, onName, onPurpose = () => {}, onMattermost, onAct }: {
  name: string
  purpose?: string
  mattermost: boolean
  onName: (name: string) => void
  onPurpose?: (purpose: string) => void
  onMattermost: (on: boolean) => void
  onAct: Act
}) {
  const valid = HOME_NAME.test(name) && purposeOk(purpose.trim())
  return (
    <form className="homes-create" aria-label="Create a home" onSubmit={(e) => {
      e.preventDefault()
      if (valid) onAct(createAct(name, purpose, mattermost))
    }}>
      <label className="homes-create__field">
        <span>Name</span>
        <input type="text" aria-label="Name of the new home" placeholder="home name" value={name}
          aria-invalid={name !== "" && !HOME_NAME.test(name)} onChange={(e) => { onName(e.target.value) }} />
      </label>
      <label className="homes-create__field homes-create__field--wide">
        <span>Description</span>
        <input type="text" maxLength={200} aria-label="Description of the new home (optional)" value={purpose} onChange={(e) => { onPurpose(e.target.value) }} />
      </label>
      <label className="homes-create__check"><input type="checkbox" checked={mattermost}
        onChange={(e) => { onMattermost(e.target.checked) }} /> Mirror into Mattermost: the bridge sets up the channel</label>
      <button type="submit" className="homes-primary" disabled={!valid}>Create</button>
      {name !== "" && !HOME_NAME.test(name) && (
        <span className="homes-note">Lowercase letters, digits, "_" and "-"; at most 64 characters, starting with a letter or digit.</span>
      )}
    </form>
  )
}

export const ADMIN_TEXT =
  "An administrator's acts stay on the command line (authd dir) until the log and a second administrator's consent exist: " +
  "offering a home without an owner, locking a person out, cutting or reconnecting a chat mirror, and the log."

/** "3 of 5 · you are the owner"; at the limit, that a retired home counts until its term ends;
 * that creating is off at limit 0; only the owner where the login service does not say its limit
 * (one before 0.116.0). */
export function countText(held: number | undefined, limit: number | undefined): string {
  if (limit === undefined || held === undefined) return "you are the owner"
  if (limit === 0) return "creating homes is off on this bus · you are the owner"
  if (held >= limit) return `${held} of ${limit}: the limit, a retired home counts until its term ends · you are the owner`
  return `${held} of ${limit} · you are the owner`
}

/** The Administration tab: nothing to do here yet, and why. */
export function AdminLater() {
  return (
    <section className="homes-card" aria-label="Administration">
      <div className="homes-banner">
        <Chip kind="idle">later</Chip>
        <span>{ADMIN_TEXT}</span>
      </div>
    </section>
  )
}

export type Tab = "yours" | "administration"

/** The Yours / Administration toggle, top right as in the canvas. */
export function Tabs({ tab, onTab }: { tab: Tab; onTab: (tab: Tab) => void }) {
  const tabs: [Tab, string][] = [["yours", "Yours"], ["administration", "Administration"]]
  return (
    <div role="tablist" aria-label="View" className="homes-tabs">
      {tabs.map(([id, label]) => (
        <button key={id} type="button" role="tab" aria-selected={tab === id}
          className={tab === id ? "homes-tab homes-tab--on" : "homes-tab"} onClick={() => { onTab(id) }}>{label}</button>
      ))}
    </div>
  )
}

/** A channel's name without a leading "~": the cards carry the bare name (`fleet.home_of`), the
 * mock and a host's settings may write it with one. */
const bare = (name: string) => name.replace(/^~/, "")

/** Live agents per home from the console's cards, offline ones left out; undefined without cards
 * (a person outside the operators group reads none). */
export function agentCounts(cards: AgentCard[] | undefined): ((home: string) => number) | undefined {
  if (cards === undefined) return undefined
  const by = new Map<string, number>()
  for (const c of cards) if (c.state !== "offline") by.set(bare(c.home), (by.get(bare(c.home)) ?? 0) + 1)
  return (home) => by.get(bare(home)) ?? 0
}

/** A home's `ad-hoc` as its agents' cards show it (RT-6.62 step 10): null without one; `crowned` the
 * owner's agent that still wears the crown there (an older host). */
export function adHocOf(cards: AgentCard[] | undefined, home: string): { crowned?: string } | null {
  const here = (cards ?? []).filter((c) => bare(c.home) === bare(home) && c.state !== "offline")
  if (!here.some((c) => c.pattern === "ad-hoc")) return null
  const older = here.find((c) => c.crownDespiteAdHoc)
  return older ? { crowned: older.displayName } : {}
}

function AdHocMarks({ adHoc }: { adHoc?: { crowned?: string } | null }) {
  if (!adHoc) return null
  return (
    <>
      <Chip kind="idle">No coordinator</Chip>
      {adHoc.crowned && <Chip kind="wait"><Crown /> still {adHoc.crowned}</Chip>}
    </>
  )
}

/** "3 min ago" for a span in milliseconds; seconds below a minute. */
export function ago(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000))
  if (s < 60) return `${s} s ago`
  const m = Math.round(s / 60)
  return m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`
}

/** The "Your homes" card: the count line, "New home" (gone while creating is off, held back at
 * the limit), the create form behind it, and the rows. No hooks. */
export function YourHomes({ data, newOpen, onNew, form, children }: {
  data: HomesAnswer | null
  newOpen: boolean
  onNew: () => void
  form: ReactNode
  children?: ReactNode
}) {
  const limit = data?.limit
  const off = limit === 0
  const full = !off && limit !== undefined && (data?.held ?? 0) >= limit
  return (
    <section className="homes-card" aria-label="Your homes">
      <div className="homes-card__head">
        <div className="homes-card__title">
          <h2>Your homes</h2>
          <span className="homes-card__sub">{countText(data?.held, limit)}</span>
        </div>
        {!off && (
          <button type="button" className="homes-primary" aria-expanded={newOpen && !full} disabled={full}
            onClick={onNew}>New home</button>
        )}
      </div>
      {newOpen && !off && !full && <div className="homes-card__panel">{form}</div>}
      {data === null ? <p className="homes-note homes-card__body">Loading…</p> : data.owned.length === 0
        ? <p className="homes-note homes-card__body">You own no home yet.</p>
        : <ul className="homes-list">{children}</ul>}
    </section>
  )
}

/** The own homes' rows (#1264): the live ones, then the retired ones folded under "Retired" with
 * their count, so a home that only counts against the limit does not crowd the list. */
export function OwnedRows({ data, row }: {
  data: HomesAnswer | null
  row: (home: HomeRecord, data: HomesAnswer) => ReactNode
}) {
  if (data === null) return null
  const owned = data.owned
  const retired = owned.filter((home) => stateOf(home) === "retired")
  return (
    <>
      {owned.filter((home) => stateOf(home) !== "retired").map((home) => row(home, data))}
      {retired.length > 0 && (
        <li className="homes-retired" aria-label="Retired homes">
          <details>
            <summary>Retired ({retired.length})</summary>
            <ul className="homes-list">{retired.map((home) => row(home, data))}</ul>
          </details>
        </li>
      )}
    </>
  )
}

/** Which own home is open, and the one way to change it: a home with unsaved input stays open. */
function useOpenHome(data: HomesAnswer | null, drafts: Record<string, Draft>, agentsDrafts: Record<string, AgentsDraft>, now: number) {
  const [open, setOpen] = useState<string | null>(null)
  const ask = useHomeClose(open, setOpen, (h) => {
    const home = data?.owned.find((o) => o.name === h)
    return home !== undefined && liveName(home) !== undefined && homeDirty(home, drafts[h], agentsDrafts[h], now)
  })
  return { open, toggle: (h: string) => { ask(open === h ? null : h) } }
}

/** The typed fields after an act went through: its home's are cleared; a chip's × sends nothing
 * typed, so what is typed stays. */
function draftsAfter(was: Record<string, Draft>, body: HomeAct): Record<string, Draft> {
  if (!("home" in body) || (body.act === "members" && body.remove)) return was
  return { ...was, [body.home]: EMPTY }
}

export { NoAgentHere }

/** Whether the open home's note holds "Add agent" (#1812): then its row leaves its own out. */
const noteAdds = (mine: Mine, home: HomeRecord, open: string | null): boolean =>
  open === home.name && !home.halt && agentIn(mine, home.name) === false

/** The forms of one open home, in their order. No hooks: the drafts live in the page. `noAgent` and
 * `noRight` (#1812): no agent of hers runs in the home, and its settings may not be saved now. */
export function HomeForms({ home, by, names, draft = EMPTY, agentsDraft, setDraft, setAgentsDraft, onAct, now, signing, pair, homes, noAgent, noRight, onAddAgent }: {
  home: HomeRecord
  names: Record<string, string>
  draft?: Draft
  agentsDraft?: AgentsDraft
  setDraft: (patch: Partial<Draft>) => void
  setAgentsDraft: (patch: Partial<AgentsDraft>) => void
  onAct: Act
  now: number
  signing?: ReactNode
  pair?: ReactNode
  homes: TaskHomes
  by: PatternBy
  /** No agent of hers runs in the home (#1812): the note above the fields. */
  noAgent?: boolean
  /** The home's settings may not be saved now (#1812): the Save buttons that need the trust right stay off. */
  noRight?: boolean
  /** Opens the "Add an agent" drawer with this home. */
  onAddAgent?: (home: string) => void
}) {
  const typed = { home, draft, setDraft, onAct }
  const agents = { home, draft: agentsDraft, setDraft: setAgentsDraft, onAct, now }
  return (
    <>
      {noAgent === true && !home.halt && <NoAgentHere home={home.name} onAddAgent={onAddAgent} />}
      <PurposeSetting {...typed} />
      <MembersSetting {...typed} names={names} />
      <CoordinationSettings {...agents} signing={signing} pair={pair} homes={homes} by={by} noRight={noRight} />
      <HomeActions {...typed} />
      <DebugSection {...agents} />
    </>
  )
}

/** Draws the page anew after a home's pattern was signed, so its row says what its switch does. */
function usePatternsKept(): void {
  const [, setKept] = useState(0)
  useEffect(() => onPatterns(() => { setKept((n) => n + 1) }), [])
}

/** What `act` answers where the console session ended (#1383): the page goes to the login and nothing was
 * changed. The mandate's line names it; it is not the page's error. */
export const SIGNED_OUT = "Your console session ended."

/** Why an act failed, as `act` answers it. */
export const actFailure = (e: unknown): string =>
  e instanceof SignedOutError ? SIGNED_OUT : e instanceof Error ? e.message : String(e)

/** Draws the page anew after a mandate record was signed (#1383), so its "not signed" mark says what stands. */
function useMandatesKept(): void {
  const [, setKept] = useState(0)
  useEffect(() => onMandates(() => { setKept((n) => n + 1) }), [])
}

/** The Manage page once `/v1/me` answered; nothing before. `cards`: the operator's live agents,
 * for the agent count per home. */
export function Homes({ api, me, cards, onAddAgent, follow, onMe }: {
  api: ConsoleApi; me: Operator | null; cards?: AgentCard[]; onAddAgent?: (home: string) => void
  /** The home of another person whose follow form is open from the start (RT-6.54 step 9). */
  follow?: string
  /** `/v1/me` as it answered after a fresh login in the pop-up (#1594). */
  onMe?: (me: Operator) => void
}) {
  const turn = usePersonTurn(me)
  return me === null ? null
    : <HomesPage key={turn} other={turn > 0} api={api} me={me} cards={cards} onAddAgent={onAddAgent} follow={follow} onMe={onMe} />
}

/** Counts the persons: another one who signs in while the page is open (the pop-up of a fresh login) gets a page of
 * their own, with no pick, reading or open question of the one before. An anchor that arrives late is no other person. */
function usePersonTurn(me: Operator | null): number {
  const last = useRef(me), turn = useRef(0)
  if (me !== null) {
    if (last.current !== null && otherPerson(last.current, me)) turn.current += 1
    last.current = me
  }
  return turn.current
}

/** The homes whose follow or pattern went with its passkey (#1768), none while they are not read. */
const lostIn = (lost: OwnRead["lost"]): Partial<NonNullable<OwnRead["lost"]>> => lost ?? {}

/** The page's head: the title, the tabs where the person is an operator, and Add agent where the page takes it. */
function PageHead({ on, operator, tab, onTab, onAddAgent }: {
  on: boolean; operator: boolean; tab: Tab; onTab: (tab: Tab) => void; onAddAgent?: (home: string) => void
}) {
  return (
    <div className="page-head">
      <div className="page-head__title">
        <h1>Manage</h1>
      </div>
      {on && operator && <Tabs tab={tab} onTab={onTab} />}
      {on && onAddAgent && (
        <button type="button" className="homes-primary" aria-label="Add agent" onClick={() => { onAddAgent("") }}>Add agent</button>
      )}
    </div>
  )
}

/** The page's error, where one stands. */
function ErrorNote({ error }: { error: string | null }) {
  if (error === null) return null
  return <div className="notice" role="alert"><span>{error}</span></div>
}

/** The offered homes' inbox, where the answer offers any. */
function OfferedInbox({ data, onAct }: { data: HomesAnswer | null; onAct: Act }) {
  if (data === null || data.offered.length === 0) return null
  return <Inbox offered={data.offered} names={data.names} onAct={onAct} />
}

/** `other`: another person was signed in on this page before. */
function HomesPage({ other, api, me, cards, onAddAgent, follow, onMe }: {
  other: boolean; api: ConsoleApi; me: Operator; cards?: AgentCard[]; onAddAgent?: (home: string) => void; follow?: string
  onMe?: (me: Operator) => void
}) {
  const on = me.homes !== false
  // Administration has no action for anyone but the operators (#927): no tab for the others
  const operator = me.operator !== false
  const [data, setData] = useState<HomesAnswer | null>(null)
  const mine = useMyAgents(api, on)
  const [error, setError] = useState<string | null>(other ? FRESH_NOTES.other : null)
  const [drafts, setDrafts] = useState<Record<string, Draft>>({})
  const [agentsDrafts, setAgentsDrafts] = useState<Record<string, AgentsDraft>>({})
  const now = useNow(60_000) // the mandates' marks turn by themselves on an open page (#1264)
  const [name, setName] = useState("")
  const [mattermost, setMattermost] = useState(false)
  const [purpose, setPurpose] = useState("")
  const [tab, setTab] = useState<Tab>("yours")
  const [newOpen, setNewOpen] = useState(false)

  const load = useCallback(async () => {
    try {
      setData(await api.homes())
    } catch (e: unknown) {
      if (!(e instanceof SignedOutError)) setError(e instanceof Error ? e.message : String(e))
    }
  }, [api])
  useEffect(() => { if (on) void load() }, [on, load])
  const act = useCallback(async (body: HomeAct): Promise<string | null> => {
    setError(null)
    let why: string | null = null
    try {
      await api.homesAct(body)
      if (body.act === "create") { setName(""); setPurpose(""); setMattermost(false); setNewOpen(false) }
      setDrafts((was) => draftsAfter(was, body))
      if (body.act === "agents") setAgentsDrafts((was) => ({ ...was, [body.home]: AGENTS_EMPTY }))
    } catch (e: unknown) {
      why = actFailure(e)
      if (why !== SIGNED_OUT) setError(why) // a session that ended is no error of the page: it goes to the login
    }
    await load() // the page's data after a failed act too (#1383): what stands may have changed
    return why // the mandate's second step names it in its line (#1383), a session that ended too; nothing else looks
  }, [api, load])
  const confirm = useCallback((text: string) => {
    try { return window.confirm(text) } catch { return false }
  }, [])

  usePatternsKept()
  useMandatesKept()
  const openHome = useOpenHome(data, drafts, agentsDrafts, now)
  const { approvals, foreign, settings, signAll, keys, reads, lost: gone, patterns, inRow, notesInRow, cells, selects, pair, memberParts } =
    useHomeSettings({ api, me, data, mine, open: openHome.open, onMe })
  const lost = lostIn(gone)

  const count = agentCounts(cards)
  return (
    <>
      <PageHead on={on} operator={operator} tab={tab} onTab={setTab} onAddAgent={onAddAgent} />
      {!on ? <p className="homes-note">{OFF_TEXT}</p> : tab === "administration" && operator ? <div className="homes"><AdminLater /></div> : (
        <div className="homes">
          <ErrorNote error={error} />
          <OfferedInbox data={data} onAct={act} />
          <TrustSection a={approvals} f={foreign} s={settings} all={signAll} api={api} me={me} cards={cards} data={data} inRow={inRow}
            notesInRow={notesInRow} onMe={onMe} />
          <YourHomes data={data} newOpen={newOpen} onNew={() => { setNewOpen(!newOpen) }}
            form={<CreateForm name={name} purpose={purpose} mattermost={mattermost} onName={setName} onPurpose={setPurpose}
              onMattermost={setMattermost} onAct={act} />}>
            <OwnedRows data={data} row={(home, d) => (
              <HomeRow key={home.name} home={home} names={d.names} agents={count?.(home.name)} adHoc={adHocOf(cards, home.name)}
                noCoordinator={patternNow(patternKept(me.anchor ?? "", home.name, lost.pattern), cards, home.name, nowSec(), patterns) === "ad-hoc"} chat={d.chat_people?.[home.name]}
                open={openHome.open === home.name} onEdit={() => { openHome.toggle(home.name) }}
                onAct={act} confirm={confirm} onAddAgent={noteAdds(mine, home, openHome.open) ? undefined : onAddAgent} retiredTermSec={d.retired_term_sec} now={now}
                approvals={cells(home.name, home.public)}>
                <HomeForms home={home} by={{ api, anchor: me.anchor ?? "", view: approvals.view, cards, own: patterns, lost: lost.pattern, lostMandate: lost.mandate, fresh: { me, onMe }, onKeys: approvals.setView }} homes={taskHomes(d, home.name)} names={d.names} draft={drafts[home.name]} agentsDraft={agentsDrafts[home.name]} onAct={act} now={now}
                  signing={selects(home.name, home.public)} pair={pair(home.name)}
                  noAgent={agentIn(mine, home.name) === false} noRight={maySave(mine, home.name) === false} onAddAgent={onAddAgent}
                  setDraft={(patch) => { setDrafts((was) => ({ ...was, [home.name]: { ...(was[home.name] ?? EMPTY), ...patch } })) }}
                  setAgentsDraft={(patch) => { setAgentsDrafts((was) => ({ ...was, [home.name]: { ...(was[home.name] ?? AGENTS_EMPTY), ...patch } })) }} />
              </HomeRow>
            )} />
          </YourHomes>
          {data?.member && <OtherHomes member={data.member} names={data.names} api={api} me={me} agents={mine.agents} open={follow} onAddAgent={onAddAgent}
            noRight={(h) => maySave(mine, h) === false} noAgent={(h) => agentIn(mine, h) === false} onMe={onMe}
            approvals={memberParts} keys={keys} view={approvals.view} reads={reads} lost={lost.follow} onKeys={approvals.setView} />}
        </div>
      )}
    </>
  )
}
