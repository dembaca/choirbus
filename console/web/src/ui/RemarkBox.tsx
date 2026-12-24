import { useState, type FormEvent } from "react"
import { AnswerRefused, type Ask, type ConsoleApi } from "../api/types"
import { SignedOutError } from "../api/http"
import { cleanRemark, remarkBytes, REMARK_MAX_BYTES, REMARK_NEAR } from "./remarkText"

/** Why a remark did not go out: the line under the field, a way to a fresh login where one
 * helps, and whether the ask takes no further text (RT-6.43 step 14). */
export interface RemarkFailure { text: string; login: string | null; closed?: boolean }

const UNSURE: RemarkFailure = { text: "May not have been sent.", login: null }

export function remarkFailure(err: unknown): RemarkFailure {
  if (err instanceof SignedOutError) return { text: "Not sent.", login: null }
  // no answer of the server, or no ack of the stream: it may have gone out
  if (!(err instanceof AnswerRefused) || err.state === "unavailable") return UNSURE
  if (err.state === "rate") return { text: "Not sent: too many. Try again later.", login: null }
  if (err.state === "unknown") return { text: "This ask is no longer open for you.", login: null, closed: true }
  return { text: "Not sent.", login: err.login }
}

interface Sent { at: number; text: string }

const clock = (ms: number): string => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })

/** The bytes left near the limit, or the bytes too many. */
function Count({ left }: { left: number }) {
  if (left < 0) return <span className="small asks__remark-over">{-left} too many</span>
  return left <= REMARK_NEAR ? <span className="small muted">{left} left</span> : null
}

/** The free-text field on an ask's card (RT-6.43 step 14, ADR-031 point 10): a remark to the
 * asking agent, which approves nothing. "Sent" shows only once the server said the stream
 * holds it; until then the text stays in the field. */
export function RemarkBox({ api, ask, who }: { api: ConsoleApi; ask: Ask; who: string | null }) {
  const [text, setText] = useState("")
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState<RemarkFailure | null>(null)
  const [sent, setSent] = useState<Sent[]>([])
  const left = REMARK_MAX_BYTES - remarkBytes(text)
  const closed = failed?.closed === true
  const ready = !busy && !closed && left >= 0 && cleanRemark(text).trim() !== ""
  const send = async (e: FormEvent) => {
    e.preventDefault()
    if (!ready) return
    setBusy(true)
    setFailed(null)
    try {
      await api.sendRemark(ask.id, cleanRemark(text))
      setSent((was) => [...was, { at: Date.now(), text: cleanRemark(text) }])
      setText("")
    } catch (err) {
      setFailed(remarkFailure(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="asks__remark" onSubmit={send}>
      {sent.map((s) => (
        <div key={s.at} className="asks__remark-sent" role="status">
          <p className="small muted">{clock(s.at)} {who}</p>
          <p className="asks__text">{s.text}</p>
          <p className="small muted">{who ? `Sent as ${who}` : "Sent"}</p>
        </div>
      ))}
      <textarea rows={3} aria-label="Write to the agent" placeholder="Write to the agent" value={text}
        disabled={busy || closed} onChange={(e) => { setText(e.target.value); if (!closed) setFailed(null) }} />
      <div className="asks__remark-row">
        <Count left={left} />
        {ask.kind === "approval" && <span className="small muted">approves nothing</span>}
        <button type="submit" disabled={!ready}>Send</button>
      </div>
      {failed && (
        <p className="small asks__why" role="alert">
          {failed.text} {failed.login && <a href={failed.login}>Log in again</a>}
        </p>
      )}
    </form>
  )
}
