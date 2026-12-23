import { useEffect, useRef, useState } from "react"
import { AnswerRefused, type ConsoleApi, type Operator, type PermissionPrompt, type PromptOutcome, type PromptSent } from "../api/types"
import { since } from "../clock"
import { PasskeyError } from "../trust/passkey"
import { unb64u, type Bytes } from "../trust/signedobj"
import { PROMPT_MAX_BYTES, PROMPT_SALT_BYTES, promptRef, verdictProof } from "../trust/verdict"
import { holdKeyRepeat } from "./Asks"
import { HostKeyPick, useHostKey, useSigner } from "./AskSign"
import { Drawn, outsideAscii } from "./Drawn"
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
export const GONE = "No open prompt with this id for you. It may be answered or expired; look at the terminal."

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

/** What the two buttons act on, or null: no button. The server's `answerable` and the host's `signed`
 * are both needed, and the row must be one the page can sign exactly as it draws it. In doubt: none. */
export function offerOf(p: PermissionPrompt): Offer | null {
  if (p.state !== "open" || p.answerable !== true || p.allow !== "signed") return null
  const { tool, call, description } = p
  const salt = saltOf(p.salt)
  if (salt === null || tool === null || call === null || description === null) return null
  if (!TOOL.test(tool) || !ID.test(p.id) || p.home === "") return null
  return signableText(call, description) ? { tool, salt, call, description } : null
}

const OUTCOME: Record<PromptOutcome, string> = {
  allowed: "allowed", denied: "denied", lapsed: "lapsed", terminal: "answered at the terminal" }
const outcomeWord = (o: PromptOutcome | null): string => (o === null ? "closed" : OUTCOME[o])

function stateWord(p: PermissionPrompt): string {
  return p.state === "closed" ? outcomeWord(p.outcome) : p.state
}

/** Where an open prompt without buttons is answered. */
export function whereOf(p: PermissionPrompt): string {
  if (p.allow === null) return p.where   // the record alone, as before 0.132.0
  return p.allow === "plain" ? "Answer in the DM or at the terminal." : "Answer at the terminal."
}

/** The passkey's gesture over this one prompt. The key list is read now: a removed key does not sign. */
export async function allowProof(api: ConsoleApi, anchor: string, p: PermissionPrompt, o: Offer,
                                 hostKey: string | null): Promise<string> {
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
export async function answerPrompt(api: ConsoleApi, anchor: string, p: PermissionPrompt, behavior: "allow" | "deny",
                                   hostKey: string | null): Promise<PromptSent> {
  const o = offerOf(p)
  if (o === null) throw new Error("this prompt is answered at the terminal")
  const head = { agent: p.agent, request: p.id }
  if (behavior === "deny") return api.answerPrompt({ ...head, behavior, promptRef: await promptRef(o.salt) })
  return api.answerPrompt({ ...head, behavior, proof: await allowProof(api, anchor, p, o, hostKey) })
}

/** What the row says after a click, and whether the buttons may be used again. */
export interface Said { text: string; again: boolean; login?: string }

export function saidOf(sent: PromptSent, behavior: "allow" | "deny"): Said {
  if (sent.state === "confirmed") return { text: cap(outcomeWord(sent.outcome)), again: false }
  if (sent.state === "refused") return { text: "The host refused the signature.", again: true }
  return { text: behavior === "allow" ? "Sent; it applies unless the terminal answered first." : "Sent, not confirmed.",
           again: false }
}

const cap = (t: string): string => t.charAt(0).toUpperCase() + t.slice(1)

const REFUSED: Record<string, Said> = {
  unknown: { text: GONE, again: false },
  not_offered: { text: "Answer at the terminal.", again: false },
  agent_gone: { text: "The agent is not reachable. Answer at the terminal.", again: true },
  agent_release: { text: "Answer at the terminal.", again: false },
  rate: { text: "Too fast. Wait a moment.", again: true },
  unavailable: { text: "Not sent. Try again.", again: true },
}

export function failedOf(error: unknown): Said {
  if (error instanceof AnswerRefused) {
    if (error.login !== null) return { text: "Not sent.", again: true, login: error.login }
    return REFUSED[error.state] ?? { text: `Not sent: ${error.state}`, again: true }
  }
  if (error instanceof PasskeyError || (error as { name?: string }).name === "NotAllowedError") {
    return { text: "Not signed. Nothing was sent.", again: true }
  }
  return { text: error instanceof Error ? error.message : String(error), again: true }
}

export interface Focus { agent: string; id: string }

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
  const isFocus = (p: PermissionPrompt) => focus !== null && p.id === focus.id && p.agent === focus.agent
  const gone = focus !== null && loaded && !prompts.some(isFocus)
  if (prompts.length === 0 && !gone) return null
  return (<>
    {gone && (
      <div className="asks__missing" role="status">
        <span>{GONE}</span>
        <button type="button" className="linkish asks__missing-all" onClick={onClearFocus}>Show all asks</button>
      </div>
    )}
    {prompts.length > 0 && (
      <section className="panel prompts" aria-label="Permission prompts">
        <ul className="asks__list">
          {/* a new salt is a new prompt: nothing said about the old one stays on it */}
          {prompts.map((p) => (
            <Prompt key={`${p.agent}/${p.id}/${p.salt ?? ""}`} p={p} api={api} operator={operator}
              onAnswered={onAnswered} focused={isFocus(p)} nowMs={nowMs} />
          ))}
        </ul>
      </section>
    )}
  </>)
}

function Prompt({ p, api, operator, onAnswered, focused, nowMs }: {
  p: PermissionPrompt
  api: ConsoleApi
  operator: Operator | null
  onAnswered: () => void
  focused: boolean
  nowMs: number
}) {
  const row = useRef<HTMLLIElement | null>(null)
  useEffect(() => {
    if (focused) row.current?.scrollIntoView?.({ block: "start" })
  }, [focused])
  const whole = p.call !== null && p.description !== null
  return (
    <li ref={row} className={"asks__item prompts__item" + (focused ? " asks__item--focus" : "")}>
      <div className="prompts__head">
        <span className="chip chip--for-me" title="a tool permission prompt of your own agent">for you</span>
        <span className="chip">permission</span>
        {p.tool !== null && <strong className="prompts__tool"><Drawn text={p.tool} /></strong>}
        <span><Drawn text={p.name || p.agent} /></span>
        {p.name && p.name !== p.agent && <span className="muted small"><Drawn text={p.agent} /></span>}
        {p.home && <span className="muted">in <Drawn text={p.home} /></span>}
        <span className="prompts__age num muted">{since(p.asked * 1000, nowMs)}</span>
        <span className={p.state === "open" ? "chip" : "chip chip--muted"}>{stateWord(p)}</span>
      </div>
      {whole ? <Whole call={p.call!} description={p.description!} /> : <Cut p={p} />}
      <Answer p={p} api={api} operator={operator} onAnswered={onAnswered} />
    </li>
  )
}

/** The call first, the description after it, both whole, in no box that scrolls or folds. */
function Whole({ call, description }: { call: string; description: string }) {
  return (<>
    <pre className="prompts__text prompts__call" aria-label="Call"><Drawn text={call} /></pre>
    <p className="prompts__note">{NOTE}</p>
    {description !== "" && (
      <div className="prompts__description">
        <h3>This is how the agent describes it</h3>
        <pre className="prompts__text"><Drawn text={description} /></pre>
      </div>
    )}
  </>)
}

/** Without the whole text: the record's cut copy, or nothing. */
function Cut({ p }: { p: PermissionPrompt }) {
  if (p.text === "") return null
  return (<>
    <pre className="prompts__text prompts__record"><Drawn text={p.text} /></pre>
    {p.cut && <p className="small muted">cut: the whole text is in the DM</p>}
  </>)
}

function Answer({ p, api, operator, onAnswered }: {
  p: PermissionPrompt
  api: ConsoleApi
  operator: Operator | null
  onAnswered: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [said, setSaid] = useState<Said | null>(null)
  const offer = offerOf(p)
  const signer = useSigner(api, operator, NO_ASKS)
  const { hostKey, pick } = useHostKey(signer, offer !== null)
  const far = p.call === null ? 0 : outsideAscii(p.call, p.description ?? "")
  async function answer(behavior: "allow" | "deny") {
    setBusy(true)
    setSaid(null)
    try {
      setSaid(saidOf(await answerPrompt(api, operator?.anchor ?? "", p, behavior, hostKey), behavior))
      onAnswered()
    } catch (error: unknown) {
      setSaid(failedOf(error))
    } finally {
      setBusy(false)
    }
  }
  const off = busy || said?.again === false
  return (
    <div className="prompts__answer">
      {far > 0 && <p className="prompts__far small">{far} {far === 1 ? "character" : "characters"} outside ASCII</p>}
      {offer === null && p.state === "open" && <p className="prompts__where small">{whereOf(p)}</p>}
      {p.last === "refused" && p.state === "open" && said === null
        && <p className="prompts__refused small">The host refused the last signature.</p>}
      {offer !== null && (<>
        {pick && <HostKeyPick pick={pick} />}
        <div className="prompts__buttons">
          <button type="button" className="prompts__allow" disabled={off} onKeyDown={holdKeyRepeat}
            onClick={() => { void answer("allow") }}>Allow</button>
          <button type="button" className="prompts__deny" disabled={off} onKeyDown={holdKeyRepeat}
            onClick={() => { void answer("deny") }}>Deny</button>
        </div>
      </>)}
      <p className="prompts__said small" role="status">
        {said?.text}
        {said?.login && <> <a href={said.login}>Sign in again</a></>}
      </p>
    </div>
  )
}
