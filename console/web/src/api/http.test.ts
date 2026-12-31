// RT-6.43 step 1 (#526): a 401 sends the page to the server's /login once per
// page load, never from a hidden tab, and no request leaves after it.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

type Http = typeof import("./http")

let assign: ReturnType<typeof vi.fn>
let fetches: string[]
let visibility: "visible" | "hidden"
let listeners: Map<string, Set<() => void>>
let pageshow: Set<(event: { persisted: boolean }) => void>
let streams: FakeSource[]

class FakeSource {
  static CLOSED = 2
  readyState = 0
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  constructor(readonly url: string) { streams.push(this) }
  close(): void { this.readyState = FakeSource.CLOSED }
}

async function fresh(): Promise<Http> {
  vi.resetModules()  // a new page load: the module's flag starts over
  return await import("./http")
}

function show(): void {
  visibility = "visible"
  for (const fn of [...(listeners.get("visibilitychange") ?? [])]) fn()
}

beforeEach(() => {
  assign = vi.fn()
  fetches = []
  visibility = "visible"
  listeners = new Map()
  pageshow = new Set()
  streams = []
  vi.stubGlobal("window", {
    location: { assign },
    addEventListener: (type: string, fn: (event: { persisted: boolean }) => void) => {
      if (type === "pageshow") pageshow.add(fn)
    },
  })
  vi.stubGlobal("EventSource", FakeSource)
  vi.stubGlobal("document", {
    get visibilityState() { return visibility },
    addEventListener: (type: string, fn: () => void) => {
      if (!listeners.has(type)) listeners.set(type, new Set())
      listeners.get(type)!.add(fn)
    },
    removeEventListener: (type: string, fn: () => void) => { listeners.get(type)?.delete(fn) },
  })
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    fetches.push(url)
    return new Response(JSON.stringify({ error: "operator login required" }), { status: 401 })
  }))
})

afterEach(() => { vi.unstubAllGlobals() })

describe("#793: the login returns to the page and the ask it started from", () => {
  it("passes the web app's address as back, nothing else", async () => {
    const http = await fresh()
    vi.stubGlobal("window", { location: { assign, pathname: "/", search: "?view=asks&ask=a1&agent=x" },
                              addEventListener: () => {} })
    expect(http.loginHref()).toBe("/login?back=%2F%3Fview%3Dasks%26ask%3Da1%26agent%3Dx")
    expect(http.loginHref("/login?fresh=1")).toBe("/login?fresh=1&back=%2F%3Fview%3Dasks%26ask%3Da1%26agent%3Dx")
    http.startLogin()
    expect(assign).toHaveBeenCalledWith("/login?back=%2F%3Fview%3Dasks%26ask%3Da1%26agent%3Dx")
  })
  it("leaves back out on the start page and on any other path", async () => {
    const http = await fresh()
    vi.stubGlobal("window", { location: { assign, pathname: "/", search: "" }, addEventListener: () => {} })
    expect(http.loginHref()).toBe("/login")
    vi.stubGlobal("window", { location: { assign, pathname: "/join/x", search: "?owner=a" }, addEventListener: () => {} })
    expect(http.loginHref("/login?fresh=1")).toBe("/login?fresh=1")
  })
})

describe("a 401 (RT-6.43 step 1, #526)", () => {
  it("redirects a visible tab once, and later polls send no request", async () => {
    const http = await fresh()
    const api = http.httpApi("")
    await expect(api.asks()).rejects.toBeInstanceOf(http.SignedOutError)
    expect(assign).toHaveBeenCalledTimes(1)
    expect(assign).toHaveBeenCalledWith("/login")
    expect(http.signedOutState()).toBe("redirecting")
    // the 30 s polls and every other call after it: refused before a fetch
    await expect(api.asks()).rejects.toBeInstanceOf(http.SignedOutError)
    await expect(api.notices()).rejects.toBeInstanceOf(http.SignedOutError)
    await expect(api.me()).rejects.toBeInstanceOf(http.SignedOutError)
    await expect(api.confirmNotice("x")).rejects.toBeInstanceOf(http.SignedOutError)
    expect(fetches).toEqual(["/v1/asks"])
    http.startLogin()  // a click after it: still the one redirect
    expect(assign).toHaveBeenCalledTimes(1)
  })

  it("two 401s at once redirect once", async () => {
    const http = await fresh()
    const api = http.httpApi("")
    await Promise.allSettled([api.asks(), api.notices(), api.me()])
    expect(assign).toHaveBeenCalledTimes(1)
  })

  it("waits in a hidden tab until it is shown, then redirects once", async () => {
    visibility = "hidden"
    const http = await fresh()
    const api = http.httpApi("")
    await expect(api.asks()).rejects.toBeInstanceOf(http.SignedOutError)
    expect(http.signedOutState()).toBe("waiting")
    expect(assign).not.toHaveBeenCalled()
    await expect(api.notices()).rejects.toBeInstanceOf(http.SignedOutError)
    expect(fetches).toEqual(["/v1/asks"])  // the polls stopped here too
    show()
    expect(assign).toHaveBeenCalledTimes(1)
    expect(assign).toHaveBeenCalledWith("/login")
    show()
    expect(assign).toHaveBeenCalledTimes(1)
  })

  it("a hidden tab's 'sign in again' starts the login at once, and showing it later adds nothing", async () => {
    visibility = "hidden"
    const http = await fresh()
    await expect(http.httpApi("").asks()).rejects.toBeInstanceOf(http.SignedOutError)
    http.startLogin()
    expect(assign).toHaveBeenCalledTimes(1)
    show()
    expect(assign).toHaveBeenCalledTimes(1)
  })

  it("closes the fleet stream at a sign-out and opens none after it", async () => {
    const http = await fresh()
    const api = http.httpApi("")
    const stop = api.watchFleet(() => {})
    expect(streams.map((x) => x.url)).toEqual(["/v1/fleet"])
    await expect(api.asks()).rejects.toBeInstanceOf(http.SignedOutError)
    expect(streams[0].readyState).toBe(FakeSource.CLOSED)
    api.watchFleet(() => {})  // the App reopening it: nothing leaves
    expect(streams).toHaveLength(1)
    stop()
  })

  it("a page restored from the back/forward cache may go to the login once more", async () => {
    const http = await fresh()
    const api = http.httpApi("")
    await expect(api.asks()).rejects.toBeInstanceOf(http.SignedOutError)
    expect(assign).toHaveBeenCalledTimes(1)
    for (const fn of pageshow) fn({ persisted: false })  // a plain load: nothing changes
    expect(http.signedOutState()).toBe("redirecting")
    for (const fn of pageshow) fn({ persisted: true })   // "Back" from Keycloak
    expect(http.signedOutState()).toBe("in")
    await expect(api.asks()).rejects.toBeInstanceOf(http.SignedOutError)
    expect(assign).toHaveBeenCalledTimes(2)
    expect(fetches).toEqual(["/v1/asks", "/v1/asks"])
  })
})

describe("an answer from the console (RT-6.43 step 14)", () => {
  const ask = {
    id: "n1:dev:2105", by: "agent-x", displayName: "x", home: "dev", kind: "approval" as const,
    human: "dion", need: "Ship it?", at: 0, end: "open" as const, forMe: true, mayAnswer: true,
    agentGone: false, threadId: "n1:dev:2105", cardSha256: "c".repeat(64), consoleAnswer: true,
  }
  const sent: { url: string; init: RequestInit }[] = []
  const answerWith = (status: number, body: unknown) => {
    sent.length = 0
    vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
      sent.push({ url, init })
      return new Response(JSON.stringify(body), { status })
    }))
  }

  it("posts the ask, the choice and the card hash as same-origin JSON, nothing about who answers", async () => {
    const http = await fresh()
    answerWith(202, { state: "sent" })
    expect(await http.httpApi("").answerAsk(ask, "go")).toBe("sent")
    expect(sent[0].url).toBe("/v1/asks/answer")
    expect(sent[0].init.method).toBe("POST")
    expect(sent[0].init.credentials).toBe("same-origin")
    expect((sent[0].init.headers as Record<string, string>)["Content-Type"]).toBe("application/json")
    expect(JSON.parse(sent[0].init.body as string)).toEqual(
      { ask: "n1:dev:2105", choice: "go", card: "c".repeat(64) })
    answerWith(200, { state: "confirmed" })
    expect(await http.httpApi("").answerAsk(ask, "no")).toBe("confirmed")
    answerWith(202, { state: "sent" })
    await http.httpApi("").answerAsk(ask, "go", "UFJPT0Y")   // RT-6.56: a signed approval's envelope
    expect(JSON.parse(sent.at(-1)?.init.body as string)).toEqual(
      { ask: "n1:dev:2105", choice: "go", card: "c".repeat(64), proof: "UFJPT0Y" })
  })

  it("throws the server's refusal with its state, and the fresh login's path only for a stale login", async () => {
    const http = await fresh()
    const { AnswerRefused } = await import("./types")
    answerWith(409, { state: "card" })
    await expect(http.httpApi("").answerAsk(ask, "go")).rejects.toMatchObject(
      { state: "card", status: 409, login: null })
    answerWith(403, { state: "login_stale", login: "/login?fresh=1" })
    const stale = await http.httpApi("").answerAsk(ask, "go").catch((e: unknown) => e)
    expect(stale).toBeInstanceOf(AnswerRefused)
    expect(stale).toMatchObject({ state: "login_stale", login: "/login?fresh=1" })
    answerWith(403, { state: "login_stale", login: "https://evil.example/" })
    await expect(http.httpApi("").answerAsk(ask, "go")).rejects.toMatchObject({ login: null })
  })
})

describe("/v1/me's login window (RT-6.43 step 14)", () => {
  const meWith = (extra: Record<string, unknown>) => vi.stubGlobal("fetch", vi.fn(async () =>
    new Response(JSON.stringify({ username: "dion", display_name: "Dion", groups: [], ...extra }),
                 { status: 200, headers: { "Content-Type": "application/json" } })))

  it("counts the server's seconds from when the answer came, and keeps its fresh login path", async () => {
    meWith({ login_fresh_sec: 120, fresh_login: "/login?fresh=1" })
    const before = Date.now()
    const me = await (await fresh()).httpApi("").me()
    expect(me.loginFreshUntil).toBeGreaterThanOrEqual(before + 120_000)
    expect(me.loginFreshUntil).toBeLessThanOrEqual(Date.now() + 120_000)
    expect(me.freshLogin).toBe("/login?fresh=1")
  })

  it("keeps the login's anchor, and an older server or an empty one names none", async () => {
    meWith({ anchor: "ann~x" })
    expect((await (await fresh()).httpApi("").me()).anchor).toBe("ann~x")
    meWith({ anchor: "" })
    expect((await (await fresh()).httpApi("").me()).anchor).toBeUndefined()
    meWith({})
    expect((await (await fresh()).httpApi("").me()).anchor).toBeUndefined()
  })

  it("a stale login is a window already past; an older server names none", async () => {
    meWith({ login_fresh_sec: 0 })
    const stale = await (await fresh()).httpApi("").me()
    expect(stale.loginFreshUntil).toBeLessThanOrEqual(Date.now())
    meWith({})
    const older = await (await fresh()).httpApi("").me()
    expect(older.loginFreshUntil).toBeUndefined()
    expect(older.freshLogin).toBeUndefined()
  })

  it("takes no other origin's path as the way to a fresh login", async () => {
    for (const path of ["https://elsewhere.example/login", "//elsewhere.example/login", "/\\elsewhere.example"]) {
      meWith({ login_fresh_sec: 60, fresh_login: path })
      expect((await (await fresh()).httpApi("").me()).freshLogin).toBeUndefined()
    }
  })
})

describe("#1767: an ask whose class is not known yet", () => {
  it("is read from the card's class_pending, and absent without it", async () => {
    const http = await fresh()
    const row = (id: string, more: object) => ({ id, home: "dev", agent: "a", need: "Merge?", kind: "approval",
      human: "dion", at: 0, end: "open", for_me: true, may_answer: true, agent_gone: false, thread_id: id,
      card: { context: "", recommendation: "", where: "", decision: "", answers: [], chosen: null, ...more } })
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(
      [row("n1:dev:1", { class_pending: true }), row("n1:dev:2", {})]), { status: 200 })))
    const [pending, read] = await http.httpApi("").asks()
    expect(pending.classPending).toBe(true)
    expect(read.classPending).toBeUndefined()
  })
})

describe("#796: a refused read carries its status and the server's own word", () => {
  const refuseWith = (status: number, error: string) =>
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error }), { status })))

  it("throws the member lock's 403 with the server's text, so the page can show the lock", async () => {
    const http = await fresh()
    refuseWith(403, "you are not a member of this home")
    const refused = await http.httpApi("").latest("dev", "agent-a").catch((e: unknown) => e)
    expect(refused).toBeInstanceOf(http.HttpError)
    expect(refused).toMatchObject({ status: 403, message: "you are not a member of this home" })
    expect(http.notMemberLock(refused)).toBe(true)
  })

  it("keeps a halted home's 403 and a gone thread's 404 apart from the lock", async () => {
    const http = await fresh()
    refuseWith(403, "this home is halted")
    const halted = await http.httpApi("").latest("dev", "agent-a").catch((e: unknown) => e)
    expect(halted).toMatchObject({ status: 403 })
    expect(http.notMemberLock(halted)).toBe(false)   // a refusal the page reports, no lock
    refuseWith(404, "the thread's root is not in the stream")
    const gone = await http.httpApi("").thread("n1:dev:3").catch((e: unknown) => e)
    expect(gone).toMatchObject({ status: 404, message: "the thread's root is not in the stream" })
    expect(http.notMemberLock(gone)).toBe(false)
    expect(http.notMemberLock(new Error("not a member of this home"))).toBe(false)  // no status, no lock
  })

  it("names a closed home's 403, so no retry is offered for it (#796 review)", async () => {
    const http = await fresh()
    refuseWith(403, "the home is closed")
    const closed = await http.httpApi("").latest("dev", "agent-a").catch((e: unknown) => e)
    expect(http.homeClosed(closed)).toBe(true)
    expect(http.notMemberLock(closed)).toBe(false)   // the lock is the member's 403 alone
    refuseWith(403, "you are not a member of this home")
    const refused = await http.httpApi("").latest("dev", "agent-a").catch((e: unknown) => e)
    expect(http.homeClosed(refused)).toBe(false)
  })
})

describe("#1812: /v1/my-agents with the trust state of the login", () => {
  const answers = (status: number, body: unknown): void => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body), { status })))
  }

  it("hands the agents and the trust state on, and leaves it out where the server says none", async () => {
    const http = await fresh()
    const agents = [{ name: "agent-a", home: "dev", last_login: 7 }]
    answers(200, { agents, trust: { left: 480, covered: ["dev"] } })
    expect(await http.httpApi("").myAgents()).toEqual({ agents, trust: { left: 480, covered: ["dev"] } })
    answers(200, { agents }) // a console server before 0.134.0, or right after the login
    const bare = await http.httpApi("").myAgents()
    expect(bare).toEqual({ agents })
    expect(bare !== null && "trust" in bare).toBe(false)
    answers(200, {})
    expect(await http.httpApi("").myAgents()).toEqual({ agents: [] })
    answers(404, {}) // a login service without the route
    expect(await http.httpApi("").myAgents()).toBeNull()
  })
})
describe("#1883: a 429 that names its wait is waited out, once", () => {
  const answer = (status: number, body: unknown, retryAfter?: string): Response =>
    new Response(JSON.stringify(body), { status, headers: retryAfter === undefined ? {} : { "Retry-After": retryAfter } })

  it("a read that gets a 429 and then succeeds waits the named seconds and tries once more", async () => {
    vi.useFakeTimers()
    const random = vi.spyOn(Math, "random").mockReturnValue(0) // the spread pinned: no random part
    try {
      const http = await fresh()
      const given = [answer(429, { error: "too many requests" }, "2"), answer(200, { owned: [], offered: [], names: {}, join: {} })]
      const fetch = vi.fn(async () => given.shift()!)
      vi.stubGlobal("fetch", fetch)
      const pending = http.httpApi("").homes()
      await vi.advanceTimersByTimeAsync(2000)
      expect(await pending).toEqual({ owned: [], offered: [], names: {}, join: {} })
      expect(fetch).toHaveBeenCalledTimes(2)
    } finally { random.mockRestore(); vi.useRealTimers() }
  })

  it("the read waits a random part of up to about 2 s on top of the named wait", async () => {
    vi.useFakeTimers()
    const random = vi.spyOn(Math, "random").mockReturnValue(0.5) // 1000 ms on top of the 1 s named
    try {
      const http = await fresh()
      const given = [answer(429, { error: "too many requests" }, "1"), answer(200, { owned: [], offered: [], names: {}, join: {} })]
      const fetch = vi.fn(async () => given.shift()!)
      vi.stubGlobal("fetch", fetch)
      const pending = http.httpApi("").homes()
      await vi.advanceTimersByTimeAsync(1999)
      expect(fetch).toHaveBeenCalledTimes(1) // not yet: the spread has not run out
      await vi.advanceTimersByTimeAsync(1)
      expect(await pending).toEqual({ owned: [], offered: [], names: {}, join: {} })
      expect(fetch).toHaveBeenCalledTimes(2)
    } finally { random.mockRestore(); vi.useRealTimers() }
  })

  it("a named wait over 5 s is not waited out: the first answer stands", async () => {
    const http = await fresh()
    const fetch = vi.fn(async () => answer(429, { error: "too many requests" }, "6"))
    vi.stubGlobal("fetch", fetch)
    await expect(http.httpApi("").homes()).rejects.toThrow()
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it("a named wait of 5 s is still waited out", async () => {
    vi.useFakeTimers()
    const random = vi.spyOn(Math, "random").mockReturnValue(0)
    try {
      const http = await fresh()
      const given = [answer(429, { error: "too many requests" }, "5"), answer(200, { owned: [], offered: [], names: {}, join: {} })]
      const fetch = vi.fn(async () => given.shift()!)
      vi.stubGlobal("fetch", fetch)
      const pending = http.httpApi("").homes()
      await vi.advanceTimersByTimeAsync(5000)
      expect(await pending).toEqual({ owned: [], offered: [], names: {}, join: {} })
      expect(fetch).toHaveBeenCalledTimes(2)
    } finally { random.mockRestore(); vi.useRealTimers() }
  })

  it("a second 429 stands: the read is never sent a third time", async () => {
    vi.useFakeTimers()
    const random = vi.spyOn(Math, "random").mockReturnValue(0)
    try {
      const http = await fresh()
      const given = [answer(429, { error: "too many requests" }, "1"), answer(429, { error: "too many requests" })]
      const fetch = vi.fn(async () => given.shift()!)
      vi.stubGlobal("fetch", fetch)
      const refused = http.httpApi("").homes().catch((e: unknown) => e)
      await vi.advanceTimersByTimeAsync(1000)
      expect(await refused).toBeInstanceOf(Error)
      expect(fetch).toHaveBeenCalledTimes(2)
    } finally { random.mockRestore(); vi.useRealTimers() }
  })

  it("an act without Retry-After is not sent again", async () => {
    const http = await fresh()
    const fetch = vi.fn(async () => answer(429, { error: "too many requests" }))
    vi.stubGlobal("fetch", fetch)
    await expect(http.httpApi("").homesAct({ act: "purpose", home: "dev", purpose: "p" })).rejects.toThrow()
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it("an act whose 429 names its wait is sent once more, the same body", async () => {
    vi.useFakeTimers()
    try {
      const http = await fresh()
      const given = [answer(429, { error: "too many requests" }, "3"), answer(200, {})]
      const fetch = vi.fn(async (_url: string, _init?: RequestInit) => given.shift()!)
      vi.stubGlobal("fetch", fetch)
      const pending = http.httpApi("").homesAct({ act: "purpose", home: "dev", purpose: "p" })
      await vi.advanceTimersByTimeAsync(3000)
      await pending
      expect(fetch).toHaveBeenCalledTimes(2)
      expect(fetch.mock.calls[0][1]?.body).toBe(fetch.mock.calls[1][1]?.body)
    } finally { vi.useRealTimers() }
  })

  it("an act is not sent again where the wait would run past the login's fresh window", async () => {
    vi.useFakeTimers()
    try {
      const http = await fresh()
      const seen: string[] = []
      const fetch = vi.fn(async (url: string) => {
        seen.push(url)
        if (url.endsWith("/v1/me")) {
          return answer(200, { username: "ann", display_name: "Ann", groups: [], login_fresh_sec: 1 })
        }
        return answer(429, { error: "too many requests" }, "5") // the wait would run past the login's 1 s
      })
      vi.stubGlobal("fetch", fetch)
      const api = http.httpApi("")
      await api.me()
      await expect(api.homesAct({ act: "purpose", home: "dev", purpose: "p" })).rejects.toThrow()
      expect(seen.filter((u) => u.endsWith("/v1/homes/act"))).toHaveLength(1) // the first answer stands
      // a login with room to spare: the same act is sent once more
      seen.length = 0
      fetch.mockImplementation(async (url: string) => {
        seen.push(url)
        if (url.endsWith("/v1/me")) {
          return answer(200, { username: "ann", display_name: "Ann", groups: [], login_fresh_sec: 3600 })
        }
        return seen.filter((u) => u.endsWith("/v1/homes/act")).length === 1
          ? answer(429, { error: "too many requests" }, "5") : answer(200, {})
      })
      await api.me()
      const pending = api.homesAct({ act: "purpose", home: "dev", purpose: "p" })
      await vi.advanceTimersByTimeAsync(5000)
      await pending
      expect(seen.filter((u) => u.endsWith("/v1/homes/act"))).toHaveLength(2)
    } finally { vi.useRealTimers() }
  })
})
