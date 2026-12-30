import type { ConsoleApi, Post } from "../api/types"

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
