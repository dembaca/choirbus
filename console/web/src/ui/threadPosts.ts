import { useCallback, useEffect, useState } from "react"
import type { ConsoleApi, Operator, Post } from "../api/types"
import { repliesByOthers } from "../reads"

/** How many pages a thread loads of itself (#796): the rest waits behind the
 * More button, so one drawer costs the login service few reads. */
export const THREAD_PAGES = 5

/** One stretch of a thread, page after page (GET /v1/threads/<id>), at most
 * `pages` pages, ending with the next page's cursor. Read only. */
export async function threadPart(api: ConsoleApi, threadId: string, cursor: string | null = null,
                                 pages: number = THREAD_PAGES): Promise<{ posts: Post[]; next: string | null }> {
  const posts: Post[] = []
  let next: string | null = cursor
  for (let i = 0; i < pages; i++) {
    const page = await api.thread(threadId, next)
    posts.push(...page.posts)
    next = page.next
    if (!next) break
  }
  return { posts, next }
}

/** The thread a drawer shows, read once per thread (#285, #796): its first
 * pages and the chat's link. A new ask object with the same id re-reads
 * nothing — the asks are read again and again, and the drawer stays on its
 * thread. A read that fails ends in an empty part, never in an endless
 * "loading…"; the count of others' replies goes to `onRead` when an ask names
 * the thread. */
export function useThreadPart(api: ConsoleApi, threadId: string, askId: string | null,
  operator: Operator | null, onRead: (ask: string, others: number) => void,
  onFail: (error: unknown) => void): {
  part: { posts: Post[]; next: string | null } | null; chatLink: string | null; more: (cursor: string) => void } {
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
      if (askId !== null) onRead(askId, repliesByOthers(got.posts, threadId, operator))
    }).catch((error: unknown) => {
      if (gone) return
      onFail(error)
      setPart({ posts: [], next: null })    // no endless "loading…": the drawer says it holds nothing
    })
    api.chatLink(threadId)
      .then((link) => { if (!gone) setChatLink(link) })
      .catch(() => { if (!gone) setChatLink(null) })
    return () => { gone = true }
  }, [api, threadId, askId, operator, onRead, onFail])
  const more = useCallback((cursor: string): void => {
    void threadPart(api, threadId, cursor).then((got) => {
      setPart((was) => was === null ? got : { posts: [...was.posts, ...got.posts], next: got.next })
    }).catch((error: unknown) => onFail(error))
  }, [api, threadId, onFail])
  return { part, chatLink, more }
}
