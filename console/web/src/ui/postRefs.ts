import { useEffect, useMemo, useState } from "react"
import type { ConsoleApi, PostInfo } from "../api/types"
import { NATS_POST_ID } from "../api/types"

/** What the Markdown renderer needs to turn a post id into a link (#796, #1624):
 * the author and time the server named of the posts it may read, the homes it
 * named locked, and where a click opens the thread. */
export interface PostRefs {
  posts: Map<string, PostInfo>
  locked: Set<string>
  onOpen: (id: string) => void
}

/** How many ids one ask resolves (#796): the server's own bound is sixteen, and the
 * rest stays text. */
export const IDS_MAX = 16

/** The post ids the texts name, in order and without repeats, at most IDS_MAX —
 * the first sixteen, the rest stays text. */
export function postIdsOf(texts: string[]): string[] {
  const seen = new Set<string>()
  for (const text of texts) {
    const ids = new RegExp(NATS_POST_ID.source.slice(1, -1), "g")
    let m: RegExpExecArray | null
    while ((m = ids.exec(text)) !== null && seen.size < IDS_MAX) seen.add(m[0])
  }
  return [...seen]
}

/** The home of a post id (`n1:<home>:<seq>`), or null for any other form. */
export function homeOf(postId: string): string | null {
  const m = /^n1:([a-z0-9][a-z0-9_-]{0,63}):/.exec(postId)
  return m ? m[1] : null
}

/** How a post's author shows (#796): an agent by its name, a person without the
 * `hu:` the bus names her by — like the rest of the console. */
export function authorName(author: string): string {
  return author.startsWith("hu:") ? author.slice(3) : author
}

/** The posts behind the ids an ask's texts name (#1624): one fetch for the first
 * sixteen ids, the homes the server names locked with them; null while the texts
 * name no id or nothing has come back, and the ids stay plain text then. */
export function usePostRefs(api: ConsoleApi, texts: string[],
                            onOpen: (id: string) => void): PostRefs | null {
  const key = texts.join("\u0000")
  const ids = useMemo(() => postIdsOf(key.split("\u0000")), [key])
  const wanted = ids.join(",")
  const [found, setFound] = useState<{ posts: PostInfo[]; locked: string[] } | null>(null)
  useEffect(() => {
    setFound(null)
    if (!wanted) return
    let gone = false
    api.postInfos(wanted.split(","))
      .then((answer) => { if (!gone) setFound({ posts: answer.posts, locked: answer.locked }) })
      .catch(() => { /* no answer: the ids stay plain text */ })
    return () => { gone = true }
  }, [api, wanted])
  if (found === null) return null
  return {
    posts: new Map(found.posts.map((p) => [p.id, p])),
    locked: new Set(found.locked),
    onOpen,
  }
}
