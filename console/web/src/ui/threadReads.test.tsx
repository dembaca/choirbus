// The reads' hooks without a page (#796): the ids an ask's texts name resolve in
// one read made on the row's unfold, and the drawer's thread is read once per
// thread id — a failed read ends in an empty part, never in an endless
// "loading…". As the Manage page's hook tests (#1494), `render` runs the hook
// once more and then the effects whose dependencies changed; a mock of "react"
// with `hooksOver` makes that work (useMemo is plain here: nothing depends on
// its memoisation for these tests).
import { beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => {
  const over = (await import("./hookTestHelper")).hooksOver(await orig<object>())
  return { ...over, useMemo: (make: () => unknown) => make() }
})

import type { ConsoleApi, Operator, Post, PostInfo, ThreadPage } from "../api/types"
import { forget, render as renderHook } from "./hookTestHelper"
import { usePostRefs } from "./postRefs"
import { useThreadPart } from "./threadPosts"

/** Everything the microtasks have queued, flushed. */
const flushed = (): Promise<void> => new Promise((done) => setTimeout(done, 0))

const post = (id: string, rootId: string | null = null): Post =>
  ({ id, rootId, author: "hu:robin", at: 1, message: "a post" })

beforeEach(() => { forget() })

describe("the ids an ask's texts name (#796): one read, made when the row unfolds", () => {
  const texts = ["see n1:dev:3", "and n1:dev:4 once more"]
  const answer = { posts: [{ id: "n1:dev:3", author: "hu:robin", at: 1 } as PostInfo], locked: [] }

  it("reads nothing while the row is folded, once when it unfolds, and keeps what came", async () => {
    const postInfos = vi.fn(async (_ids: string[]) => answer)
    const api = { postInfos } as unknown as ConsoleApi
    const onOpen = vi.fn()
    // folded: no read at all
    expect(renderHook(() => usePostRefs(api, texts, onOpen, [], false))).toBeNull()
    await flushed()
    expect(postInfos).not.toHaveBeenCalled()
    // unfolded: one read for the whole ask, the row and the card read from it
    renderHook(() => usePostRefs(api, texts, onOpen, [], true))
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(1)
    expect(postInfos.mock.calls[0][0]).toEqual(["n1:dev:3", "n1:dev:4"])
    const refs = renderHook(() => usePostRefs(api, texts, onOpen, [], true))
    expect(refs?.posts.get("n1:dev:3")?.author).toBe("hu:robin")
    // folded again, unfolded again: the same result, no second read
    expect(renderHook(() => usePostRefs(api, texts, onOpen, [], false))?.posts.size).toBe(1)
    renderHook(() => usePostRefs(api, texts, onOpen, [], true))
    await flushed()
    expect(postInfos).toHaveBeenCalledTimes(1)
  })

  it("keeps asking nothing when a read failed: the ids stay plain text", async () => {
    const postInfos = vi.fn(async () => { throw new Error("the read did not finish") })
    const api = { postInfos } as unknown as ConsoleApi
    renderHook(() => usePostRefs(api, texts, vi.fn(), [], true))
    await flushed()
    expect(renderHook(() => usePostRefs(api, texts, vi.fn(), [], true))).toBeNull()
  })
})

describe("the thread a drawer shows (#285, #796): read once per thread, failures end somewhere", () => {
  const page = (posts: Post[]): ThreadPage => ({ rootId: "n1:dev:3", posts, next: null })
  const me = { username: "dion", displayName: "Dion" } as unknown as Operator

  it("re-reads nothing when the asks come again: the thread and the ask's id are the key", async () => {
    const thread = vi.fn(async () => page([post("n1:dev:3"), post("n1:dev:7", "n1:dev:3")]))
    const api = { thread, chatLink: vi.fn(async () => "https://chat.example/x") } as unknown as ConsoleApi
    const onRead = vi.fn(), onFail = vi.fn()
    renderHook(() => useThreadPart(api, "n1:dev:3", "a1", me, onRead, onFail))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(1)
    expect(onRead).toHaveBeenCalledWith("a1", 1)   // one reply by another person, hers does not count
    // the asks are read again: a new ask object with the same id re-reads nothing
    renderHook(() => useThreadPart(api, "n1:dev:3", "a1", me, onRead, onFail))
    await flushed()
    expect(thread).toHaveBeenCalledTimes(1)
    expect(onRead).toHaveBeenCalledTimes(1)
  })

  it("ends a failed read in an empty part, never in an endless \"loading…\"", async () => {
    const thread = vi.fn(async () => { throw new Error("the read did not finish") })
    const api = { thread, chatLink: vi.fn(async () => null) } as unknown as ConsoleApi
    const onRead = vi.fn(), onFail = vi.fn()
    renderHook(() => useThreadPart(api, "n1:dev:3", null, null, onRead, onFail))
    await flushed()
    const again = renderHook(() => useThreadPart(api, "n1:dev:3", null, null, onRead, onFail))
    expect(again.part).toEqual({ posts: [], next: null })
    expect(onFail).toHaveBeenCalledWith(expect.any(Error))
    expect(onRead).not.toHaveBeenCalled()          // no ask's count of an unread thread
  })
})
