import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { App } from "./App"
import { httpApi } from "./api/http"
import { mockApi } from "./api/mock"
import type { JoinPending, Operator } from "./api/types"

// The server render runs no effect, so the one poll (useJoinPending) is stood in for.
const polled = vi.hoisted(() => ({ waiting: null as JoinPending | null, calls: 0 }))
vi.mock("./ui/JoinPending", async (load) => ({
  ...await load<typeof import("./ui/JoinPending")>(),
  useJoinPending: () => {
    polled.calls += 1
    return { waiting: polled.waiting, count: polled.waiting?.entries.length ?? 0, now: 0 }
  },
}))

const one: JoinPending = { sign_in: null, entries: [
  { key: "k", home: "dev", host: "mbp-1", project: "choirbus", harness: "pi", source: "10.0.0.1", at: 0 }] }
const me = { username: "dion", displayName: "Dion", groups: [], operator: true } as unknown as Operator

/** The app as loaded at `search`, with or without a login that waits. */
function app(search: string, waiting: JoinPending | null): string {
  vi.stubGlobal("window", { location: { search } })
  polled.waiting = waiting
  polled.calls = 0
  return renderToStaticMarkup(<App api={mockApi()} initialMe={me} />)
}

afterEach(() => { vi.unstubAllGlobals() })

describe("a login that waits, in the app", () => {
  it("is one line on Agents and counts in the badge", () => {
    const html = app("", one)
    expect(html).toContain("Show on Asks")
    expect(html).not.toContain("Waiting to join")
    expect(html).toContain("1 agent waits to join")
    expect(html).toContain("topbar__badge--for-me")
    expect(polled.calls).toBe(1)
  })

  it("is a section at the top of Asks", () => {
    const html = app("?view=asks", one)
    expect(html).toContain(">Waiting to join</h2>")
    expect(html).toContain("mbp-1 · choirbus · pi")
    expect(html).not.toContain("Show on Asks")
  })

  it("is polled on a view that shows none of it", () => {
    expect(app("?view=progress", one)).toContain("1 agent waits to join")  // the badge's title
    expect(polled.calls).toBe(1)
  })

  it("hands the login warning the address the console serves (#1378)", async () => {
    const page = "https://kc.example/realms/ops/account/applications"
    const answers = [{ entries: [], sign_in: null, agent_logins: { page, client_id: "agent-bus" } }, { entries: [], sign_in: null }]
    vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(answers.shift()), { status: 200 })))
    const api = httpApi("https://console.example/")
    expect((await api.joinPending())?.agent_logins).toEqual({ page, client_id: "agent-bus" })
    expect((await api.joinPending())?.agent_logins).toBeNull()  // a console before 0.132.0
  })

  it("shows nothing anywhere when none waits", () => {
    for (const search of ["", "?view=asks"]) {
      expect(app(search, null)).not.toMatch(/to join|Show on Asks|joinpending|joinhint|rail--joins/)
    }
  })
})
