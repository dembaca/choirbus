import { isNatsPostId, type AgentCard, type Ask, type ConsoleApi, type Operator } from "../api/types"
import { ThreadView } from "./Detail"
import { since } from "../clock"
import { running } from "./gaps"

export const ANSWER_DISABLED = "answer in the chat for now"

/** An ask over NATS (plan B piece 6, #380) is named by its NATS post id
 * `n1:<home>:<n>` (isNatsPostId). People answer it on the bridge's copy in
 * Mattermost (RT-6.11 step 7), which the console cannot write to, so its
 * disabled answer says where. */
export const ANSWER_IN_MATTERMOST = "answer in Mattermost, where the bridge copies the ask"

export function overNats(ask: Pick<Ask, "id">): boolean {
  return isNatsPostId(ask.id)
}

/** Why the answer is disabled, and where to answer instead. */
export function answerDisabled(ask: Pick<Ask, "id">): string {
  return overNats(ask) ? ANSWER_IN_MATTERMOST : ANSWER_DISABLED
}

/** The thread of an ask as a drawer from the right (#285): the one thread view
 * (Detail's ThreadView, #796 review) with the ask's words above it, read only.
 * The reply field is disabled and says why: no write path to the bus is built
 * before the human security review (ADR-015, RT-6.43). Opening it marks the
 * posts shown as read (`onRead`). A thread a post id opened belongs to no ask
 * (#1624): no field, no marking. */
export function ThreadDrawer({ api, ask = null, postId = null, operator = null, cards = [], onClose, onRead, onFail }: {
  api: ConsoleApi
  /** The ask whose thread this is; null for a thread a post id opened (#1624). */
  ask?: Ask | null
  /** The thread's root, when no ask names it (#1624): a post id. */
  postId?: string | null
  /** Who is reading: their own posts never count as new. */
  operator?: Operator | null
  /** The flock: the posts' authors show their cards' names (#796). */
  cards?: readonly AgentCard[]
  onClose: () => void
  /** The replies by others now in the thread, which the operator has seen. */
  onRead: (ask: string, others: number) => void
  onFail: (what: string, error: unknown) => void
}) {
  const threadId = postId ?? ask?.threadId ?? ""
  return (
    <div className="threadd">
      <div className="threadd__head">
        <h1>{ask ? "Chat with agent" : "Thread"}</h1>
        <button type="button" className="detail__close" aria-label="Close" onClick={onClose}>×</button>
      </div>
      {ask && (
        <p className="muted threadd__sub">
          {running(ask.need)} · asked {since(ask.at)} ago
        </p>
      )}
      <ThreadView key={threadId} api={api} threadId={threadId} cards={cards}
        askId={ask?.id ?? null} operator={operator} onRead={onRead} onFail={onFail} />
      {/* The ask's answer stays half done (ADR-031): the disabled field says where
          to answer. A thread a post id opened belongs to no ask (#1624): no field. */}
      {ask && (
        <form className="threadd__reply" onSubmit={(e) => { e.preventDefault() }}>
          <textarea disabled rows={3} aria-label="Reply" placeholder={answerDisabled(ask)} />
          <div className="threadd__reply-row">
            <span className="muted">
              Later, what is written here reaches the agent as a remark of yours and approves nothing.
              To restrict an approval, say so here: the agent asks again with the restriction in its words.
              Disabled: {answerDisabled(ask)}.
            </span>
            <button type="submit" disabled title={answerDisabled(ask)}>Send</button>
          </div>
        </form>
      )}
    </div>
  )
}
