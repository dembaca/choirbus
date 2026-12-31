// The server's ask about a foreign request (ADR-045, RT-6.63 step 7): the box open on the owner's row, with
// "Yes, and here", "Once" and "No". Everything the passkey needs is looked up before the click: the browser
// asks for the gesture only right after one.
import { useEffect, useMemo, useRef, useState } from "react"
import { type Ask, type ConsoleApi, type ForeignInfo, type HomesAnswer, type KeysView, type Operator } from "../api/types"
import { loginHref } from "../api/http"
import { foreignRequestsEnvelope } from "../trust/build"
import {
  heldRecord, namesByAnchor, requester, unsignedRecord, type HeldRecord, type Requester,
} from "../trust/foreign"
import { pollOwn } from "./ownRead"
import { CHANGED_TEXT, READING, type Side } from "./standing"
import { otherPerson } from "./freshLogin"
import { useLeft } from "./useLeft"
import { parseEnvelope } from "../trust/envelope"
import { searchOf } from "../nav"
import { approveHere, RENEW_SEC, yesHereOffered, type Approved } from "../trust/foreignRequests"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { LIFE, normalAnchor, unb64u, type ForeignLevel, type ForeignRequests } from "../trust/signedobj"
import { approvalHomes, goneHomes, held, homesFor, sendRecord, type Gone } from "./approvalsSign"
import { Sending, useSendingFocus } from "./Sending"
import { Markdown } from "./markdown"
import type { ShownName } from "./agents"
import { approvalLines, FOREIGN_LABEL, publicHome, WITHOUT_RECORD, type ApprovalLine, type ForeignSetting, type Mark, type Marked } from "./foreignState"
import { homeOf, MarkedPeople } from "./ForeignRequests"
import { approvalsSignerOf } from "./TrustFollow"
import { failureText, loadKey } from "./TrustParts"
import type { Outcome } from "./Asks"

/** What the page read to judge foreign requests: null where the login service gave none. `own`: what the reading of the
 * person's own record gave last. */
export interface ForeignData { homes: HomesAnswer | null; keys: KeysView | null; own: Side }

/** Reads the homes and the person's keys while such an ask is on the page, anew when the asks or their
 * records change. Null until read. The person's own record is read back too, again until the server is through and then
 * as on the Manage page: where one is newer than the card's, the page knows its number (`newestHere`). */
export function useForeignData(api: ConsoleApi, asks: readonly Ask[], me: Operator | null): ForeignData | null {
  const anchor = me?.anchor ?? ""
  const [data, setData] = useState<(Omit<ForeignData, "own"> & { of: string }) | null>(null)
  const [own, setOwn] = useState<{ side: Side; of: string } | null>(null)
  const wanted = asks.flatMap((a) => a.foreign ? [`${a.id} ${a.foreign.iat}`] : []).sort().join(",")
  useEffect(() => {
    if (wanted === "") return
    let gone = false
    void Promise.all([api.homes().catch(() => null), api.keysList().catch(() => null)])
      .then(([homes, keys]) => { if (!gone) setData({ homes, keys, of: anchor }) })
    return () => { gone = true }
  }, [api, wanted, anchor])
  const reads = wanted !== "" && anchor !== ""
  useEffect(() => reads ? pollOwn(api, anchor, (got) => { setOwn({ side: got.requests, of: anchor }) }) : undefined, [api, reads, anchor])
  const side = own?.of === anchor ? own.side : READING // nothing of another person's
  return useMemo(() => data?.of === anchor ? { homes: data.homes, keys: data.keys, own: side } : null, [data, anchor, side])
}

/** The row's title: only a person the page looked up, never the ask's word. A requesting agent stands with the
 * name the console shows for it (`from`), its person behind. */
export function foreignTitle(f: ForeignInfo, who: Requester | null, agent: string, from: ShownName): string {
  if (who === null) return `A request to ${agent}`
  const shown = from.shared ? `${from.text} · ${from.id}` : from.text
  return `${f.from === "agent" ? `${shown} (${who.name})` : who.name} asks ${agent}`
}

export const foreignWho = (f: ForeignInfo, me: Operator | null, data: ForeignData | null): Requester | null =>
  requester(f, me?.anchor ?? "", data?.homes ?? null)

export const WHY = {
  homes: "Homes not read: answer Once or No",
  unconfirmed: "Not confirmed by the bus: answer Once or No",
  none: "Nothing signed yet: answer Once or No",
  reading: "Reading your setting…",
  passkey: "No passkey: answer Once or No",
  record: "The record does not verify: answer Once or No",
  unsigned: "Not signed yet, and set in another browser: answer Once or No",
  newer: "Signed elsewhere since: answer Once or No",
  removed: "Signed with a passkey you removed: answer Once or No",
  full: "The record is full: answer Once or No",
} as const

/** A line of the card: `~home` (or "Other homes" for the default), "Home members" where it holds or is lost, and the
 * persons by name, marked as `approvalLines` marks them. */
export interface PreviewLine { home: string; members: Mark | null; people: Marked[] }

type Entries = Pick<ForeignRequests, "default" | "homes">
const settingOf = (r: Entries): ForeignSetting => ({
  def: r.default as ForeignLevel,
  own: Object.fromEntries(r.homes.map((e) => [e.home, e.level as ForeignLevel])),
  people: Object.fromEntries(r.homes.map((e) => [e.home, e.people])),
})

/** The asked home first, the default's line last, the others by name. */
const cardOrder = (here: string) => (a: ApprovalLine, b: ApprovalLine): number =>
  Number(b.home === here) - Number(a.home === here) || Number(a.home === null) - Number(b.home === null)
  || (a.home ?? "").localeCompare(b.home ?? "")

/** Who is approved once the record is signed, as the Manage page's question shows it (`approvalLines`, #1594): every
 * home where someone is approved after it or lost, the asked home first; a home with nobody is left out. A person
 * without a name here stands with their anchor. */
export function preview({ old, next }: { old: Entries; next: Entries },
                        { here, who, data }: { here: string; who: Requester; data: HomesAnswer }): PreviewLine[] {
  const names = namesByAnchor(data).set(who.anchor, who.name)
  return approvalLines({ before: settingOf(old), after: settingOf(next) },
    { homes: approvalHomes(data), open: (home) => publicHome(data, home), same: normalAnchor })
    .sort(cardOrder(here))
    .map((l) => ({ home: homeOf(l, "~"), members: l.members, people: l.people.map((p) => ({ ...p, who: names.get(normalAnchor(p.who)) ?? p.who })) }))
}

export interface Plan {
  old: HeldRecord; home: string; person: string; signerKey: string; rp: string; lines: PreviewLine[]
}

/** The highest number the page knows of the person's record: of the copy kept here, also one whose key was removed
 * since (nothing older holds again), and of what was read back; 0 for none. */
const newestHere = (me: Operator, own: Side): number => Math.max(loadForeign(me.anchor ?? "")?.iat ?? 0, own.above)

/** The passkey to sign with and the key list it stands on, null where either is missing. */
function passkey(me: Operator, keys: KeysView | null): { key: string; rp: string; keys: KeysView } | null {
  if (keys === null) return null
  const { key, rp } = approvalsSignerOf(keys, loadKey(me.anchor ?? "")?.cred ?? null, location.hostname)
  return key === null ? null : { key, rp, keys }
}

const anchorOf = (me: Operator): string => me.anchor ?? ""

/** The setting on the card: verified against the person's keys, or the one this browser sent before the first
 * passkey, which is then signed whole (RT-6.64). Else why there is none. */
async function onCard(f: ForeignInfo, anchor: string, keys: KeysView, now: number): Promise<HeldRecord | string> {
  const bare = unsignedRecord(f, loadForeign(anchor))
  if (bare === "foreign") return WHY.unsigned
  return bare?.own ?? await heldRecord(f, anchor, keys, now) ?? WHY.record
}

/** The setting that the next record is built on: the card's, while no newer one is known. */
async function inForce(f: ForeignInfo, me: Operator, { keys, own }: { keys: KeysView; own: Side }, now: number): Promise<HeldRecord | string> {
  const old = await onCard(f, anchorOf(me), keys, now)
  const newest = yesHereOffered(f.iat, true, Math.max(f.known, newestHere(me, own)))
  if (newest && !own.nobody && keySigned(f, keys)) return WHY.removed
  return newest || old === WHY.record ? old : WHY.newer
}

/** Whether a key the person removed since signed the card's record: then nobody's requests are held to it any more. Its
 * own word is enough here, for nothing is signed over it. */
function keySigned(f: ForeignInfo, keys: KeysView): boolean {
  try {
    const { signer_key } = parseEnvelope(unb64u(f.record)).obj
    return keys.removed.some((k) => k.credential_id === signer_key)
  } catch { return false }
}

/** What "Yes, and here" would sign, or why it signs nothing. */
export async function prepare(f: ForeignInfo, me: Operator, data: ForeignData, now: number): Promise<Plan | string> {
  if (data.homes === null) return WHY.homes
  const who = requester(f, anchorOf(me), data.homes)
  if (who === null) return WHY.unconfirmed
  if (!f.record || !f.iat) return WHY.none
  if (data.own.state === "reading") return WHY.reading // a newer one may still come
  const signer = passkey(me, data.keys)
  if (signer === null) return WHY.passkey
  const old = await inForce(f, me, { keys: signer.keys, own: data.own }, now)
  if (typeof old === "string") return old
  const next = approveHere(old, f.home, who.anchor, now)
  if (next === null) return WHY.full
  return {
    old, home: f.home, person: who.anchor, signerKey: signer.key, rp: signer.rp,
    lines: preview({ old, next }, { here: f.home, who, data: data.homes }),
  }
}

function usePlan(f: ForeignInfo, me: Operator, data: ForeignData | null): Plan | string | null {
  const [plan, setPlan] = useState<Plan | string | null>(null)
  useEffect(() => {
    if (data === null) return
    let gone = false
    void prepare(f, me, data, Math.floor(Date.now() / 1000)).then((p) => { if (!gone) setPlan(p) })
    return () => { gone = true }
  }, [f, me, data])
  return plan
}

export interface Note { text: string; login?: string | null }
const STALE = { text: "Your login is older than 10 minutes: sign in again." }

export interface ForeignBoxProps {
  api: ConsoleApi
  ask: Ask & { foreign: ForeignInfo }
  me: Operator
  data: ForeignData | null
  /** Sends the answer at a position: 0 "Yes, and here", 1 "Once", 2 "No". */
  answer: (at: number) => Promise<Outcome>
  onAnswered: () => void
}

/** The record as this browser keeps it (`foreignStore.ts`, which the Manage page reads). `own`, the homes whose
 * level the person picked, is carried over as it was: a yes picks no level. */
async function record(raw: Promise<Uint8Array>, next: Approved, last: SavedForeign | null, now: number): Promise<SavedForeign> {
  const envelope = new TextDecoder().decode(await raw)
  return {
    default: next.default as ForeignLevel, homes: next.homes as SavedForeign["homes"],
    ...(last?.own ? { own: last.own } : {}), until: next.until, iat: next.iat, envelope,
    exp: next.iat + LIFE["foreign-requests"], took: [], old: held(last, now), failed: [],
  }
}

/** Asks for the passkey over the next record, or says why not: never over a record that is not the newest the page
 * knows at the click (`own`: the newest finished reading). Nothing is awaited before the envelope: the
 * browser allows the gesture only right after a click. */
export function signRecord(plan: Plan, me: Operator, nowMs: number, own: Side): Note | { record: Promise<SavedForeign>; iat: number } {
  const anchor = me.anchor ?? ""
  if (me.loginFreshUntil !== undefined && nowMs >= me.loginFreshUntil) {
    return { text: STALE.text, login: me.freshLogin ?? null }
  }
  const last = loadForeign(anchor)
  if (newestHere(me, own) > plan.old.iat) return { text: WHY.newer }
  const now = Math.floor(nowMs / 1000)
  const next = approveHere(plan.old, plan.home, plan.person, now)
  if (next === null) return { text: WHY.full }
  const raw = foreignRequestsEnvelope({
    signer: anchor, signerKey: plan.signerKey, rp: plan.rp, default: next.default, homes: next.homes,
    now: next.iat, until: next.until,
  })
  return { iat: next.iat, record: record(raw, next, last, now) }
}

/** Sends the record to the asked agent's home first, then to the person's other homes, and keeps it for the
 * Manage page. */
export function deliverRecord(api: ConsoleApi, { rec, here, others, anchor, gone }: {
  rec: SavedForeign; here: string; others: string[]; anchor: string; gone?: Gone
}) {
  const homes = homesFor({ required: [here], other: others, gone }, rec.old).filter((h) => !rec.took.includes(h))
  return sendRecord({
    api, record: rec, homes, required: [here], keep: (r) => { saveForeign(anchor, r) },
  })
}

/** Whether the page still knows the plan's record as the newest, by all it goes by (`f.known`: the agents' numbers). */
const stillNewest = (plan: Plan, { ask, me, data }: Pick<ForeignBoxProps, "ask" | "me" | "data">): boolean =>
  Math.max(ask.foreign.known, newestHere(me, data?.own ?? READING)) <= plan.old.iat

/** The three buttons' state: one send at a time, and one signature, sent again without a new gesture. */
export function useForeignAnswer(props: ForeignBoxProps) {
  const { api, ask, me, data, answer, onAnswered } = props
  const left = useLeft(), latest = useRef(props)
  latest.current = props
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const [note, setNote] = useState<Note | null>(null)
  const signed = useRef<SavedForeign | null>(null)
  const anchor = me.anchor ?? ""
  // at every paint, not only at a send: this page too remembers a home it has seen as retired
  const gone = goneHomes(data?.homes ?? null, anchor)

  const send = async (at: number, before: string[] = []): Promise<void> => {
    const got = await answer(at)
    const lacks = before.length ? `Not sent to ${before.map((h) => `~${h}`).join(", ")}. ` : ""
    if (got.kind === "refused") setNote({ text: lacks + got.text, login: got.login })
    else if (got.kind === "unsure") setNote({ text: lacks + got.text })
    else {
      setDone(true)
      setNote({ text: lacks + (got.kind === "confirmed" ? "Answered." : "Sent.") })
    }
    if (got.kind !== "refused") onAnswered()
  }
  const run = (job: () => Promise<void>): void => {
    setBusy(true)
    setNote(null)
    job().catch((e: unknown) => { setNote({ text: failureText(e) }) }).finally(() => { setBusy(false) })
  }
  /** Answers only once the asked agent's home has the record. */
  const deliver = async (rec: SavedForeign): Promise<void> => {
    if (!rec.took.includes(ask.home)) {
      const others = data?.homes ? approvalHomes(data.homes) : []
      const got = await deliverRecord(api, { rec, here: ask.home, others, anchor, gone })
      signed.current = got.saved ?? rec
      if (!got.saved?.took.includes(ask.home)) { setNote({ text: got.problem ?? "Nothing was sent.", login: got.login }); return }
    }
    await send(0, signed.current?.failed.filter((h) => h !== ask.home) ?? [])
  }
  const sign = (plan: Plan): void => {
    const kept = signed.current
    const own = data?.own ?? READING
    if (kept && newestHere(me, own) <= kept.iat) { run(() => deliver(kept)); return }
    const got = signRecord(plan, me, Date.now(), own)
    if ("text" in got) { setNote(got); return }
    const copy = loadForeign(anchor)?.envelope
    run(async () => {
      const rec = await got.record
      // the prompt may have stood open for long: nothing goes out over another record or for another person
      const same = !left() && !otherPerson(me, latest.current.me) && loadForeign(anchor)?.envelope === copy
      if (!same || !stillNewest(plan, latest.current)) throw new Error(CHANGED_TEXT)
      signed.current = rec
      await deliver(signed.current)
    })
  }
  return { busy, done, note, sign, plain: (at: number) => { run(() => send(at)) } }
}

const day = (sec: number): string => new Date(sec * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" })

/** A home's line: its persons, the changes marked. */
function Line({ line }: { line: PreviewLine }) {
  return <span>{line.home}: <MarkedPeople line={line} name={(n) => n} /></span>
}

function Preview({ lines }: { lines: PreviewLine[] }) {
  return (
    <div className="asks__approved small">
      <span className="muted">Approved after “Yes, and here”, until {day(Date.now() / 1000 + RENEW_SEC)}:</span>
      {lines.map((l) => <Line key={l.home} line={l} />)}
    </div>
  )
}

/** What the console itself says about the request's text, outside the quote so the text cannot forge it. A
 * direct message comes with no text. */
export function requestNote(f: ForeignInfo): string {
  if (f.text === undefined) return ""
  if (f.files) return `${f.files} file${f.files > 1 ? "s" : ""}`
  return f.text === "" ? "direct message, text not shown" : ""
}

/** What an agent reads and a person does not see, or sees reordered: control characters, every format
 * character (bidi controls, zero width, soft hyphen, tags) and every default-ignorable one (variation selectors,
 * Hangul fillers). The first group is what emojis are made of, kept only where it makes one: U+200D between two
 * pictographs, U+FE0F right after one or in a keycap. Anywhere else, so also in a run of them, which could
 * carry data, both are shown like the rest. */
const HIDDEN = /((?<=\p{Extended_Pictographic}\p{Emoji_Modifier}?\uFE0F?)\u200D(?=\p{Extended_Pictographic})|(?<=\p{Extended_Pictographic})\uFE0F|(?<=[#*0-9])\uFE0F(?=\u20E3))|[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\p{Cf}\p{Default_Ignorable_Code_Point}]/gu

/** `text` with each hidden character shown as U+FFFD. */
export const revealed = (text: string): string => text.replace(HIDDEN, (_, emoji?: string) => emoji ?? "\uFFFD")

/** The request as its sender wrote it: foreign text, quoted, rendered inert (`Markdown`: no HTML, no images,
 * a link's target printed) and painted inside its box only. */
function Quote({ text, cut }: { text: string; cut?: boolean }) {
  return (
    <blockquote className={cut ? "asks__quote asks__quote--cut" : "asks__quote"} aria-label="The request">
      <Markdown text={revealed(text)} />
      {cut && <span className="chip chip--for-me asks__cut">cut</span>}
    </blockquote>
  )
}

function Request({ f }: { f: ForeignInfo }) {
  const note = requestNote(f)
  if (!f.text && !note) return null
  return (
    <div className="asks__request">
      {f.text && <Quote text={f.text} cut={f.cut} />}
      {note && <p className="small muted">{note}</p>}
    </div>
  )
}

/** A held Enter must not answer twice. */
const noRepeat = (e: { repeat: boolean; preventDefault: () => void }): void => { if (e.repeat) e.preventDefault() }

function Status({ note }: { note: Note | null }) {
  const line = useRef<HTMLDivElement | null>(null)
  useEffect(() => { if (note) line.current?.focus() }, [note])   // #1598: from "Sending…" to what came of it
  return (
    <div role="status" tabIndex={-1} ref={line}>
      {note && <p className="small asks__why">{note.text}
        {note.login && <> <a className="link" href={loginHref(note.login)}>Log in again</a></>}</p>}
    </div>
  )
}

/** Why "Yes, and here" is not offered; for a setting whose passkey was removed (#1768) what holds now, and the way to
 * the Manage page, where it is signed anew. */
export function WhyNot({ why }: { why: string | null }) {
  if (why !== WHY.removed) return <p className="small muted">{why}</p>
  return <p className="small muted">{FOREIGN_LABEL}: {WITHOUT_RECORD}. {why}. <a className="link" href={searchOf({ view: "homes" })}>Sign</a></p>
}

export function ForeignBox(props: ForeignBoxProps) {
  const { ask, me, data } = props
  const plan = usePlan(ask.foreign, me, data)
  const state = useForeignAnswer(props)
  const sending = useSendingFocus(state.busy)
  // the start is kept: an indented ``` there is text, and trimmed it would open a block (#1692)
  const context = ask.context?.trimEnd()
  const ready = typeof plan === "object" ? plan : null
  return (
    <div className="asks__foreign" aria-label="Answer the request">
      <div className="asks__foreign-text">
        <Request f={ask.foreign} />
        {ready ? <Preview lines={ready.lines} /> : <WhyNot why={plan as string | null} />}
        <Status note={state.note} />
        {context && <details className="small"><summary>Ask</summary>
          <Markdown className="asks__text" text={context} /></details>}
      </div>
      <div className="asks__foreign-buttons">
        <Sending busy={state.busy} status={sending} />
        {!state.busy && <>
          {ready && <button type="button" className="asks__foreign-yes" disabled={state.done} onKeyDown={noRepeat}
            onClick={() => { state.sign(ready) }}>Yes, and here</button>}
          <button type="button" disabled={state.done} onKeyDown={noRepeat} onClick={() => { state.plain(1) }}>Once</button>
          <button type="button" disabled={state.done} onKeyDown={noRepeat} onClick={() => { state.plain(2) }}>No</button>
        </>}
      </div>
    </div>
  )
}
