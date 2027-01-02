import { isNatsPostId, type AgentCard, type Ask, type ConsoleApi, type Operator } from "../api/types"
import { mayType, memberRight } from "./askRights"
import { ThreadView } from "./Detail"
import { remarkField } from "./RemarkBox"
import { versionAtLeast } from "./Trust"
import { since } from "../clock"
import { running } from "./gaps"

/** The first release whose host reads a text from the console (the server's `remarks.REMARK_RELEASE`). */
const TEXTS_FROM = "0.134.0"

/** An open ask of a reachable agent in its own home: nothing but the host's release can keep a text from it. */
const inReach = (ask: Ask): boolean =>
  ask.end === "open" && isNatsPostId(ask.id) && !ask.agentGone && !ask.outsideHome && !ask.foreign

/** Whether the asking agent states a release before TEXTS_FROM; one that states none is not blamed. */
function hostTooOld(ask: Ask, cards: readonly AgentCard[]): boolean {
  const version = cards.find((c) => c.name === ask.by)?.version
  return inReach(ask) && !!version && !versionAtLeast(version, TEXTS_FROM)
}

/** Where a person writes when the panel takes no text: the ask's thread in Mattermost, linked once its link is known. */
function WriteInChat({ link }: { link: string | null }) {
  const thread = "thread in Mattermost"
  return (
    <p className="muted threadd__where">
      Write in the ask's {link ? <a href={link} target="_blank" rel="noreferrer">{thread}</a> : thread}.
    </p>
  )
}

/** The thread of an ask as a panel from the right (#285): the one thread view
 * (Detail's ThreadView, #796 review) between the ask's words and, where the ask's card
 * has it too, the field that writes to the agent (remarkField, RT-6.43 step 14); else
 * one sentence says where to write, or that the agent's host is too old. A text written
 * here approves nothing. Opening it marks the posts shown as read (`onRead`). A thread a
 * post id opened belongs to no ask (#1624): no field, no sentence, no marking. */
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
  const foot = ask && footOf(api, ask, operator, cards)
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
        askId={ask?.id ?? null} operator={operator} onRead={onRead} onFail={onFail}
        chatLine={ask && !foot ? (link) => <WriteInChat link={link} /> : undefined} />
      {foot}
    </div>
  )
}

/** What stands under an ask's thread: the field, or to an operator that the host is too old; null where the chat is the place. */
function footOf(api: ConsoleApi, ask: Ask, operator: Operator | null, cards: readonly AgentCard[]) {
  const member = memberRight(operator)
  const field = remarkField(api, ask, member, operator?.username ?? null)
  if (field) return field
  // a member writes no text here, so no update of the agent would help them
  if (operator?.operator === false || !mayType(ask, true, member) || !hostTooOld(ask, cards)) return null
  return <p className="muted threadd__where">The agent must be updated before you can write to it here.</p>
}
