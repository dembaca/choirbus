import { useEffect, type FormEvent, type ReactNode } from "react"
import { AnswerRefused, type Ask, type ConsoleApi, type MemberAnswers } from "../api/types"
import { SignedOutError } from "../api/http"
import { mayType } from "./askRights"
import { useWritten, type RemarkFailure, type SentText, type Written } from "./remarkMemory"
import { cleanRemark, remarkBytes, REMARK_MAX_BYTES, REMARK_NEAR } from "./remarkText"

const UNSURE: RemarkFailure = { text: "May not have been sent.", login: null }

/** The refusals a login changes nothing about, by the server's state (`remarks.check`). */
const REFUSED: Readonly<Record<string, RemarkFailure>> = {
  rate: { text: "Not sent: too many. Try again later.", login: null },
  unknown: { text: "This ask is no longer open for you.", login: null, closed: true },
  agent_gone: { text: "Not sent: the agent is gone.", login: null },
  agent_release: { text: "Not sent: the agent takes no text from the console.", login: null },
  ambiguous: { text: "Not sent: another agent lists the same ask.", login: null },
}

export function remarkFailure(err: unknown): RemarkFailure {
  if (err instanceof SignedOutError) return { text: "Not sent.", login: null }
  // no answer of the server: it may have gone out
  if (!(err instanceof AnswerRefused) || err.state === "unavailable") return UNSURE
  return REFUSED[err.state] ?? { text: "Not sent.", login: err.login }
}

const clock = (ms: number): string => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })

/** The bytes left near the limit, or the bytes too many. */
function Count({ left }: { left: number }) {
  if (left < 0) return <span className="small asks__remark-over">{-left} too many</span>
  return left <= REMARK_NEAR ? <span className="small muted">{left} left</span> : null
}

const leftOf = (text: string): number => REMARK_MAX_BYTES - remarkBytes(text)

const isReady = ({ text, busy, failed }: Written): boolean =>
  !busy && failed?.closed !== true && leftOf(text) >= 0 && cleanRemark(text).trim() !== ""

/** The field's text and its sending, held by the page (remarkMemory): the text leaves the field only once
 * the server confirmed it. A field opened anew takes a text again after a refusal that closed it. */
function useRemark(api: ConsoleApi, ask: Ask, who: string | null) {
  const [written, pad] = useWritten(api, ask, who)
  useEffect(() => { if (pad.now().failed?.closed) pad.set({ failed: null }) }, [api, ask.by, ask.id, who])
  const send = async (e: FormEvent) => {
    e.preventDefault()
    const before = pad.now()       // not what this field last drew: the other one may be sending
    if (!isReady(before)) return
    const text = cleanRemark(before.text)
    pad.set({ busy: true, failed: null })
    try {
      await api.sendRemark(ask.id, text)
      pad.set({ busy: false, text: "", sent: [...pad.now().sent, { at: Date.now(), text }] })
    } catch (err) {
      pad.set({ busy: false, failed: remarkFailure(err) })
    }
  }
  const closed = written.failed?.closed === true
  const type = (text: string) => { pad.set(closed ? { text } : { text, failed: null }) }
  return { ...written, type, send, left: leftOf(written.text), ready: isReady(written), off: written.busy || closed }
}

function SentTexts({ sent, who }: { sent: readonly SentText[]; who: string | null }) {
  return sent.map((s) => (
    <div key={s.at} className="asks__remark-sent" role="status">
      <p className="asks__text">{s.text}</p>
      <p className="small muted">{who ? `Sent as ${who}` : "Sent"} · {clock(s.at)}</p>
    </div>
  ))
}

function Failed({ failed }: { failed: RemarkFailure | null }) {
  if (failed === null) return null
  return (
    <p className="small asks__why" role="alert">
      {failed.text} {failed.login && <a href={failed.login}>Log in again</a>}
    </p>
  )
}

/** The one rule for the free-text field (ADR-031), on an ask's card and in the panel behind "Chat with agent":
 * for a person the ask is meant for, where the server says a text can reach the agent; else null. */
export function remarkField(api: ConsoleApi, ask: Ask, member: MemberAnswers | undefined, who: string | null): ReactNode {
  return mayType(ask, true, member) && ask.consoleRemark === true ? <RemarkBox api={api} ask={ask} who={who} /> : null
}

/** The free-text field (RT-6.43 step 14, ADR-031 point 10): a remark to the
 * asking agent, which approves nothing. "Sent" shows only once the server said so;
 * until then the text stays in the field. */
export function RemarkBox({ api, ask, who }: { api: ConsoleApi; ask: Ask; who: string | null }) {
  const remark = useRemark(api, ask, who)
  return (
    <form className="asks__remark" onSubmit={remark.send}>
      <SentTexts sent={remark.sent} who={who} />
      <textarea rows={3} aria-label="Write to the agent" placeholder="Write to the agent" value={remark.text}
        disabled={remark.off} onChange={(e) => remark.type(e.target.value)} />
      <div className="asks__remark-row">
        <Count left={remark.left} />
        {ask.kind === "approval" && <span className="small muted">approves nothing</span>}
        <button type="submit" disabled={!remark.ready}>Send</button>
      </div>
      <Failed failed={remark.failed} />
    </form>
  )
}
