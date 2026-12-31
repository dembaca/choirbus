import { useEffect, useMemo, useRef, useState } from "react"
import type { AgentCard, ConsoleApi, PostInfo } from "../api/types"
import { NATS_POST_ID } from "../api/types"

/** What the Markdown renderer needs to turn a post id into a link (#796, #1624):
 * the author and time the server named of the posts it may read, the homes it
 * named locked, where a click opens the thread, and the cards the authors'
 * names come from. */
export interface PostRefs {
  posts: Map<string, PostInfo>
  locked: Set<string>
  cards: readonly AgentCard[]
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
 * name no id or nothing has come back, and the ids stay plain text then. The
 * fetch waits for `when` (#796, one read per ask): a folded row resolves
 * nothing, an unfolded one once — and what came stays when the row folds again,
 * so both read from the same result. */
export function usePostRefs(api: ConsoleApi, texts: string[], onOpen: (id: string) => void,
                            cards: readonly AgentCard[] = [], when = true): PostRefs | null {
  const key = texts.join("\u0000")
  const ids = useMemo(() => postIdsOf(key.split("\u0000")), [key])
  const wanted = ids.join(",")
  const [found, setFound] = useState<{ posts: PostInfo[]; locked: string[] } | null>(null)
  const asked = useRef("")            // what a fetch was made for, so once is once
  useEffect(() => {
    if (!when || !wanted || asked.current === wanted) return
    asked.current = wanted
    let gone = false
    let answered = false
    api.postInfos(wanted.split(","))
      .then((answer) => {
        answered = true
        if (!gone) setFound({ posts: answer.posts, locked: answer.locked })
      })
      .catch(() => { asked.current = "" })   // no answer: the row's next unfold tries again
    return () => {
      gone = true
      // the row folded while the read was under way (or left it): the read was
      // wasted — the next unfold makes it again, never a render in between
      if (!answered) asked.current = ""
    }
  }, [api, wanted, when])
  if (found === null) return null
  return {
    posts: new Map(found.posts.map((p) => [p.id, p])),
    locked: new Set(found.locked),
    cards,
    onOpen,
  }
}
