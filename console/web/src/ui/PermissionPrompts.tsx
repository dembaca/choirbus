import { Fragment, useEffect, useLayoutEffect, useRef, useState } from "react"
import type { ConsoleApi, Operator, PermissionPrompt, PromptSent } from "../api/types"
import { since } from "../clock"
import { unb64u, type Bytes } from "../trust/signedobj"
import { PROMPT_MAX_BYTES, PROMPT_SALT_BYTES, promptRef, verdictProof } from "../trust/verdict"
import { holdKeyRepeat } from "./Asks"
import { HostKeyPick, useHostKey, useSigner, type Picker } from "./AskSign"
import { Drawn, outsideAscii } from "./Drawn"
import { changedSince, LineWatch, ordered, ShiftLock, shownFor, signatureOf } from "./promptGuards"
import { failedOf, GONE, listIsOld, outcomeWord, saidOf, shownSaid, UNCONFIRMED_MS, type Said } from "./promptSaid"
import { Sending } from "./Sending"
import "./PermissionPrompts.css"

// The permission prompts on the Asks page (RT-6.13, RT-6.43 step 15; ADR-022's amendment of 2026-12-23,
// points 6 and 9 to 12, #1380): the tool permission prompts of the operator's own agents. A prompt whose
// whole text is here is drawn whole; where the row is `answerable` and the host takes a signature, it is
// allowed with a fresh passkey gesture or denied with a click. Anything less is read only: the terminal (or,
// for a host without pins, the DM) answers. What is signed is made from the same strings the page draws.
// An allow without a signature does not exist here, whatever a host's level of signed approvals.

/** The prompts still to count as asks: the open ones. */
export function openPrompts(prompts: readonly PermissionPrompt[]): PermissionPrompt[] {
  return prompts.filter((p) => p.state === "open")
}

const NO_ASKS: never[] = []
export const NOTE = "Line breaks arrive here as spaces. What is sent or run may be laid out differently from what you see, "
  + "and what follows a # in a command may still run."
export const NOTE_SHORT = "Line breaks show as spaces."
export const NOTE_HASH = "What follows # may still run."
export const CHANGED = "Changed. Answer at the terminal."

const ID = /^[a-km-z]{5}$/
const TOOL = /^[A-Za-z0-9_.:-]{1,128}$/

export interface Offer { tool: string; salt: Bytes; call: string; description: string }

function saltOf(text: string | null): Bytes | null {
  try {
    const salt = unb64u(text)
    return salt.length === PROMPT_SALT_BYTES ? salt : null
  } catch {
    return null
  }
}

const signableText = (call: string, description: string): boolean =>
  call !== "" && call !== "{}" && !/\p{Cs}/u.test(call + description)
  && new TextEncoder().encode(call + description).length <= PROMPT_MAX_BYTES

/** The server's word and the host's: both are needed. */
const offered = (p: PermissionPrompt): boolean => p.state === "open" && p.answerable === true && p.allow === "signed"

/** The request, the tool and the home in a form the page can sign. */
const named = (p: PermissionPrompt): boolean => TOOL.test(p.tool ?? "") && ID.test(p.id) && p.home !== ""

/** What the two buttons act on, or null: no button. The row must be one the page can sign exactly as it
 * draws it. In doubt: none. */
export function offerOf(p: PermissionPrompt): Offer | null {
  if (!offered(p) || !named(p)) return null
  const { tool, call, description } = p
  const salt = saltOf(p.salt)
  if (salt === null || call === null || description === null) return null
  return signableText(call, description) ? { tool: tool!, salt, call, description } : null
}

function stateWord(p: PermissionPrompt): string {
  return p.state === "closed" ? outcomeWord(p.outcome) : p.state
}

/** Where an open prompt without buttons is answered. */
export function whereOf(p: PermissionPrompt): string {
  // no `allow`: the record alone, as an older server or host leaves it
  return p.allow === null || p.allow === "plain" ? "Answer in the DM or at the terminal." : "Answer at the terminal."
}

/** Who answers from this browser: the person's anchor and the passkey picked beside the buttons. */
export interface Answerer { api: ConsoleApi; anchor: string; hostKey: string | null }

/** The passkey's gesture over this one prompt. The key list is read now: a removed key does not sign. */
export async function allowProof({ api, anchor, hostKey }: Answerer, p: PermissionPrompt, o: Offer): Promise<string> {
  if (!anchor) throw new Error("your login's anchor is not known yet")
  const view = await api.keysList()
  const listed = view.keys.map((k) => k.credential_id)
  const key = hostKey !== null && listed.includes(hostKey) ? hostKey : listed[0]
  if (!view.rp_id || key === undefined) throw new Error("no passkey is listed for you: add one on the page \"Your Passkeys\"")
  return verdictProof({
    home: p.home, agent: p.agent, request: p.id, tool: o.tool, salt: o.salt, call: o.call, description: o.description,
    anchor, key, rp: view.rp_id, now: Math.floor(Date.now() / 1000),
  })
}

/** One answer: sign and send an allow, or send a deny that names the prompt on screen. */
export async function answerPrompt(by: Answerer, p: PermissionPrompt, behavior: "allow" | "deny"): Promise<PromptSent> {
  const o = offerOf(p)
  if (o === null) throw new Error("this prompt is answered at the terminal")
  const head = { agent: p.agent, request: p.id }
  if (behavior === "deny") return by.api.answerPrompt({ ...head, behavior, promptRef: await promptRef(o.salt) })
  return by.api.answerPrompt({ ...head, behavior, proof: await allowProof(by, p, o) })
}

export interface Focus { agent: string; id: string }

const namedBy = (focus: Focus | null, p: PermissionPrompt): boolean =>
  focus !== null && p.id === focus.id && p.agent === focus.agent

/** The list under the Asks page's heading; nothing when there is none. `focus` is the prompt a DM's link
 * names: it only says which row to show, never what is signed. */
export function PermissionPrompts({ prompts, api, operator = null, onAnswered = () => {}, focus = null,
                                    loaded = false, onClearFocus = () => {}, nowMs = Date.now() }: {
  prompts: readonly PermissionPrompt[]
  api: ConsoleApi
  operator?: Operator | null
  onAnswered?: () => void
  focus?: Focus | null
  loaded?: boolean
  onClearFocus?: () => void
  nowMs?: number
}) {
  const isFocus = (p: PermissionPrompt) => namedBy(focus, p)
  const gone = focus !== null && loaded && !prompts.some(isFocus)
  const anchor = operator?.anchor ?? ""
  const { rows, changed, keys, locked, shifted } = useRows(prompts, api, operator, gone)
  const scrolled = useRef(new Set<string>())
  if (prompts.length === 0 && !gone) return null
  return (<>
    {gone && <Gone onClearFocus={onClearFocus} />}
    {prompts.length > 0 && (
      <section className="panel prompts" aria-label="Permission prompts">
        <ul className="asks__list">
          {rows.map((p, i) => (
            <Prompt key={`${p.agent}/${p.id}`} p={p} api={api} anchor={anchor} keys={keys}
              changed={changed[i]!} locked={locked} onAnswered={onAnswered} onShift={shifted}
              focused={isFocus(p)} scrolled={scrolled.current} nowMs={nowMs} />
          ))}
        </ul>
      </section>
    )}
  </>)
}

function Gone({ onClearFocus }: { onClearFocus: () => void }) {
  return (
    <div className="asks__missing" role="status">
      <span>{GONE}</span>
      <button type="button" className="linkish asks__missing-all" onClick={onClearFocus}>Show all asks</button>
    </div>
  )
}

/** The rows in their order, which of them changed their text, the passkey that signs and the lock. */
function useRows(prompts: readonly PermissionPrompt[], api: ConsoleApi, operator: Operator | null, gone: boolean) {
  const rows = ordered(prompts)
  const shown = shownFor(api)
  const changed = rows.map((p) => changedSince(shown, p))
  // one reader of the key list for all rows, and only where a row has buttons
  const signer = useSigner(api, operator, NO_ASKS)
  const keys = useHostKey(signer, rows.some((p, i) => !changed[i] && offerOf(p) !== null))
  const [shifts, setShifts] = useState(0)   // a row's own line came or went
  const locked = useShiftLock(signatureOf(rows, gone, shifts, keys.pick?.keys.length ?? 0, ...changed))
  return { rows, changed, keys, locked, shifted: () => { setShifts((n) => n + 1) } }
}

/** True for a second after the list changed (ShiftLock), so no click lands on a row that just moved. */
function useShiftLock(signature: string): boolean {
  const lock = useRef<ShiftLock | null>(null)
  lock.current ??= new ShiftLock()
  const [, tick] = useState(0)
  const left = lock.current.left(signature, Date.now())
  useEffect(() => {
    if (left === 0) return
    const timer = setTimeout(() => { tick((n) => n + 1) }, left + 10)
    return () => { clearTimeout(timer) }
  })
  return left > 0
}

interface Keys { hostKey: string | null; pick: Picker | null }

interface RowProps {
  p: PermissionPrompt
  api: ConsoleApi
  anchor: string
  keys: Keys
  changed: boolean
  locked: boolean
  onAnswered: () => void
  onShift: () => void
}

/** The DM's link brings its row into view, once. */
function useScrollOnce(focused: boolean, key: string, scrolled: Set<string>) {
  const row = useRef<HTMLLIElement | null>(null)
  useEffect(() => {
    if (!focused || scrolled.has(key)) return
    scrolled.add(key)
    row.current?.scrollIntoView?.({ block: "start" })
  }, [focused, key, scrolled])
  return row
}

/** A text for a screen reader: what is not printable ASCII as its number. */
const spoken = (text: string): string => text.replace(/[^\x20-\x7e]/gu, (ch) => ` U+${ch.codePointAt(0)!.toString(16).toUpperCase()} `)

function Prompt({ focused, scrolled, nowMs, ...row }: RowProps & { focused: boolean; scrolled: Set<string>; nowMs: number }) {
  const { p } = row
  const item = useScrollOnce(focused, `${p.agent}/${p.id}`, scrolled)
  const whole = p.call !== null && p.description !== null
  return (
    <li ref={item} className={"asks__item prompts__item" + (focused ? " asks__item--focus" : "")}>
      <div role="group" aria-label={spoken(`${p.tool ?? "tool"}, ${p.agent}, ${p.id}`)}>
        <Head p={p} nowMs={nowMs} />
        {whole ? <Whole call={p.call!} description={p.description!} /> : <Cut p={p} />}
        <Answer {...row} />
      </div>
    </li>
  )
}

/** The tool, the agent and the home on top, then the age and what became of it. */
function Head({ p, nowMs }: { p: PermissionPrompt; nowMs: number }) {
  return (
    <div className="prompts__head">
      <span className="chip">permission</span>
      {p.tool !== null && <strong className="prompts__tool"><Drawn text={p.tool} /></strong>}
      <Who p={p} />
      <span className="prompts__age num muted">{since(p.asked * 1000, nowMs)}</span>
      <span className={p.state === "open" ? "chip" : "chip chip--muted"}>{stateWord(p)}</span>
    </div>
  )
}

/** The agent's name, its id where that differs (it is what is signed), and the home. */
function Who({ p }: { p: PermissionPrompt }) {
  const name = p.name || p.agent
  return (<>
    <span><Drawn text={name} /></span>
    {name !== p.agent && <span className="muted small"><Drawn text={p.agent} /></span>}
    {p.home && <span className="muted">in <Drawn text={p.home} /></span>}
  </>)
}

/** The call first, the description after it, both whole, in no box that scrolls or folds. */
function Whole({ call, description }: { call: string; description: string }) {
  return (<>
    <pre className="prompts__text prompts__call" aria-label="Call"><Drawn text={call} /></pre>
    <Note call={call} />
    {description !== "" && (
      <div className="prompts__description">
        <h3>This is how the agent describes it</h3>
        <pre className="prompts__text"><Drawn text={description} /></pre>
      </div>
    )}
  </>)
}

/** Under every call: a few words to see, the whole sentence in the tooltip and for a screen reader. */
function Note({ call }: { call: string }) {
  return (
    <p className="prompts__note" title={NOTE}>
      <span aria-hidden="true">{NOTE_SHORT}{call.includes("#") && ` ${NOTE_HASH}`}</span>
      <span className="sr-only">{NOTE}</span>
    </p>
  )
}

/** Without the whole text: the record's cut copy, or nothing. It is never signed, so its line breaks are
 * breaks and the zero-width space that defuses a mention in the DM is left out. */
function Cut({ p }: { p: PermissionPrompt }) {
  if (p.text === "") return null
  const lines = p.text.replaceAll("\u200b", "").split("\n")
  return (<>
    <pre className="prompts__text prompts__record">
      {lines.map((line, i) => <Fragment key={i}>{i > 0 && "\n"}<Drawn text={line} /></Fragment>)}
    </pre>
    {p.cut && (
      <p className="small muted" title="The whole text is in the DM">cut<span className="sr-only">: the whole text is in the DM</span></p>
    )}
  </>)
}

/** The status line. A line that came or went moves the rows below; after a click it takes the focus, as
 * after an ask's answer, the buttons being disabled then. */
function useStatusLine(kept: Said | null, said: Said | null, onShift: () => void) {
  const status = useRef<HTMLParagraphElement | null>(null)
  const watch = useRef(new LineWatch())
  useLayoutEffect(() => {   // before the paint: the rows never move while open
    if (watch.current.moved(said)) onShift()
  }, [said?.text, said?.again])
  useEffect(() => {
    if (kept !== null) status.current?.focus()
  }, [kept?.text])
  return status
}

/** Without a confirmation the buttons come back after ten seconds, and the list is read again. */
function useComeBack(kept: Said | null, setSaid: (said: Said) => void, onAnswered: () => void) {
  useEffect(() => {
    if (kept?.waits !== true || kept.again) return
    const timer = setTimeout(() => { setSaid({ ...kept, again: true }); onAnswered() }, UNCONFIRMED_MS)
    return () => { clearTimeout(timer) }
  }, [kept])
}

/** One click at a time on one prompt, and what it came to. */
function useAnswer({ p, api, anchor, keys, onAnswered, onShift }: RowProps) {
  const [busy, setBusy] = useState(false)
  const [kept, setSaid] = useState<Said | null>(null)
  const said = shownSaid(kept, p)
  const status = useStatusLine(kept, said, onShift)
  useComeBack(kept, setSaid, onAnswered)
  async function answer(behavior: "allow" | "deny") {
    setBusy(true)
    setSaid(null)
    try {
      const sent = await answerPrompt({ api, anchor, hostKey: keys.hostKey }, p, behavior)
      setSaid({ ...saidOf(sent, behavior), stale: p.last === "refused" })
      onAnswered()
    } catch (error: unknown) {
      setSaid(failedOf(error))
      if (listIsOld(error)) onAnswered()
    } finally {
      setBusy(false)
    }
  }
  return { said, status, busy, off: said?.again === false, answer }
}

export function Answer(row: RowProps) {
  const { p, keys, changed, locked } = row
  const offer = changed ? null : offerOf(p)
  const { said, status, busy, off, answer } = useAnswer(row)
  const disabled = off || locked
  const sending = useRef<HTMLParagraphElement | null>(null)
  useEffect(() => { if (busy) sending.current?.focus() }, [busy])
  return (
    <div className="prompts__answer">
      {offer !== null && <Far p={p} />}
      {p.state === "open" && <OpenNote p={p} buttons={offer !== null} changed={changed} said={said} />}
      {offer !== null && (<>
        {keys.pick && <HostKeyPick pick={keys.pick} />}
        <div className="prompts__buttons">
          <Sending busy={busy} status={sending} />
          {!busy && <>
            <button type="button" className="prompts__allow" disabled={disabled} onKeyDown={holdKeyRepeat}
              onClick={() => { void answer("allow") }}>Allow</button>
            <button type="button" className="prompts__deny" disabled={disabled} onKeyDown={holdKeyRepeat}
              onClick={() => { void answer("deny") }}>Deny</button>
          </>}
        </div>
      </>)}
      <SaidLine said={said} status={status} />
    </div>
  )
}

/** The count of characters outside ASCII, above the buttons. */
function Far({ p }: { p: PermissionPrompt }) {
  const far = p.call === null ? 0 : outsideAscii(p.call, p.description ?? "")
  if (far === 0) return null
  return <p className="prompts__far small">{far} {far === 1 ? "character" : "characters"} outside ASCII</p>
}

function OpenNote({ p, buttons, changed, said }: {
  p: PermissionPrompt; buttons: boolean; changed: boolean; said: Said | null
}) {
  // the row's own word, unless an answer given here says something newer
  const refused = p.last === "refused" && (said === null || (said.waits === true && said.again))
  return (<>
    {!buttons && <p className="prompts__where small">{changed ? CHANGED : whereOf(p)}</p>}
    {refused && <p className="prompts__refused small">The host refused the last signature.</p>}
  </>)
}

function SaidLine({ said, status }: { said: Said | null; status: { current: HTMLParagraphElement | null } }) {
  return (
    <p className="prompts__said small" role="status" tabIndex={-1} ref={status}>
      {said?.text}
      {said?.login && <> <a href={said.login}>Sign in again</a></>}
    </p>
  )
}
