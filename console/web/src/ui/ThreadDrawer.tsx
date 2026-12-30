import { useEffect, useState } from "react"
import { isNatsPostId, type Ask, type ConsoleApi, type Operator, type Post } from "../api/types"
import { repliesByOthers } from "../reads"
import { PostRow } from "./Detail"
import { threadPart } from "./threadPosts"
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

/** The thread of an ask as a drawer from the right (#285): its posts, read
 * only. The reply field is disabled and says why: no write path to the bus is
 * built before the human security review (ADR-015, RT-6.43). Opening it marks
 * the posts shown as read (`onRead`). */
export function ThreadDrawer({ api, ask = null, postId = null, operator = null, onClose, onRead, onFail }: {
  api: ConsoleApi
  /** The ask whose thread this is; null for a thread a post id opened (#1624). */
  ask?: Ask | null
  /** The thread's root, when no ask names it (#1624): a post id. */
  postId?: string | null
  /** Who is reading: their own posts never count as new. */
  operator?: Operator | null
  onClose: () => void
  /** The replies by others now in the thread, which the operator has seen. */
  onRead: (ask: string, others: number) => void
  onFail: (what: string, error: unknown) => void
}) {
  const threadId = postId ?? ask?.threadId ?? ""
  const [part, setPart] = useState<{ posts: Post[]; next: string | null } | null>(null)
  const [chatLink, setChatLink] = useState<string | null>(null)
  useEffect(() => {
    setPart(null)
    setChatLink(null)
    if (threadId === "") return
    let gone = false
    threadPart(api, threadId).then((got) => {
      if (gone) return
      setPart(got)
      if (ask) onRead(ask.id, repliesByOthers(got.posts, threadId, operator))
    }).catch((error: unknown) => { if (!gone) onFail("thread", error) })
    // The chat's link to the thread (#796): a permalink when the bridge holds
    // one, none without — the thread stays here either way.
    api.chatLink(threadId)
      .then((link) => { if (!gone) setChatLink(link) })
      .catch(() => { if (!gone) setChatLink(null) })
    return () => { gone = true }
  }, [api, ask, threadId, operator, onRead, onFail])
  const posts = part?.posts ?? []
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
      <section className="panel thread" aria-label="Thread">
        <div className="panel__head">
          <h2>Thread</h2>
          {chatLink && <a className="thread__chat" href={chatLink} target="_blank" rel="noreferrer">Open in chat</a>}
          <span className="muted">{part === null ? "loading…" : `${posts.length} posts`}</span>
        </div>
        {part !== null && posts.length === 0 &&
          <p className="muted threadd__empty">The console has no posts of this thread to show yet.</p>}
        <ol className="thread__posts">
          {posts.map((post) => <PostRow key={post.id} post={post} />)}
        </ol>
        {part?.next && <button type="button" className="thread__more" onClick={() => {
          void threadPart(api, threadId, part.next).then((got) => {
            setPart({ posts: [...part.posts, ...got.posts], next: got.next })
          }).catch((error: unknown) => onFail("thread", error))
        }}>More</button>}
      </section>
      <form className="threadd__reply" onSubmit={(e) => { e.preventDefault() }}>
        <textarea disabled rows={3} aria-label="Reply"
          placeholder={ask ? answerDisabled(ask) : ANSWER_DISABLED} />
        <div className="threadd__reply-row">
          <span className="muted">
            Later, what is written here reaches the agent as a remark of yours and approves nothing.
            To restrict an approval, say so here: the agent asks again with the restriction in its words.
            Disabled: {ask ? answerDisabled(ask) : ANSWER_DISABLED}.
          </span>
          <button type="submit" disabled title={ask ? answerDisabled(ask) : ANSWER_DISABLED}>Send</button>
        </div>
      </form>
    </div>
  )
}
