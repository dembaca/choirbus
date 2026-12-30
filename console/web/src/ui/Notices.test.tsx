import { afterEach, describe, expect, it, vi } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"
import type { TheftNotice } from "../api/types"
import { httpApi } from "../api/http"
import { mockApi } from "../api/mock"
import { Asks } from "./Asks"
import { NoticeBanner, noticeText, Notices } from "./Notices"
import { badgeTitle, TopBar } from "./TopBar"

// RT-6.34, the ADR-015 addition of 2026-11-29 "a theft notice stays until its owner confirms
// it": the entry on the Asks page, under its heading, with its "Seen" button; a banner on every
// other page and the Asks number in the top bar; a copied one stays unconfirmed past the old
// 24 h + 24 h, a moved one goes after its day; nothing is kept in the browser.

const NOW = 1_764_061_800_000
const HOUR = 3_600_000
const base: TheftNotice = {
  id: "k3x9q2m4n5p6r7s8", agent: "agent-b", kind: "session", verdict: "copied",
  at: NOW - HOUR, exp: NOW - HOUR + 30 * 24 * HOUR, state: "unconfirmed",
}
const noSeen = () => Promise.resolve()

afterEach(() => { vi.unstubAllGlobals() })

describe("the theft notice (RT-6.34)", () => {
  it("names the agent, what was copied and its age, with Seen, never a session id", () => {
    const html = renderToStaticMarkup(<Notices notices={[base]} onSeen={noSeen} nowMs={NOW} />)
    expect(html).toContain("Your login key was copied: agent-b")
    expect(html).toContain("Keycloak session")
    expect(html).toContain("1 h")
    expect(html).toContain(">Seen</button>")
    expect(html).toContain("unconfirmed")
    expect(html).not.toContain("dismiss")
    expect(html).not.toContain("expired")
    // a warning, never the green of an open ask
    expect(html).toMatch(/<span class="chip chip--danger"[^>]*>unconfirmed<\/span>/)
    expect(html).not.toContain("chip--open")
    expect(noticeText({ ...base, kind: "host_key" })).toContain("Rotate the host key")
    expect(noticeText({ ...base, kind: "host_key" })).toContain("of the same console on that machine, in the same corral sandbox")
    expect(noticeText({ ...base, verdict: "moved" })).toContain("Nothing is refused")
  })

  // #1378: signing out sessions leaves the agents' offline logins running on Keycloak 26.4.2; the
  // application's Remove access ends them there and on 26.8.1.
  it.each(["session", "host_key"] as const)("a copied %s: how to end all the agents' logins, with the served address and client id", (kind) => {
    const logins = { page: "https://kc.example/realms/ops/account/applications", client_id: "agent-bus" }
    const html = renderToStaticMarkup(<Notices notices={[{ ...base, kind }]} agentLogins={logins} onSeen={noSeen} nowMs={NOW} />)
    expect(html).toContain('<a href="https://kc.example/realms/ops/account/applications" target="_blank" rel="noopener noreferrer">')
    expect(html).toContain("the application with the client ID <code>agent-bus</code>")
    expect(html).toContain("choose Remove access")
    expect(html).toContain("on every machine; each agent then needs a new approval")
    expect(html).toContain("up to 15 more minutes")
    // the login service refuses the copied Keycloak session, which an approval in the same browser joins
    expect(html).toContain("Before you approve, sign out of that page or use a private window: in the same browser session the bus may refuse the new login for up to 30 minutes.")
    expect(html).not.toContain("Sessions")
  })

  it("names the page in words where the console serves no address, and only for a copy", () => {
    for (const agentLogins of [null, undefined]) {
      const html = renderToStaticMarkup(<Notices notices={[base]} agentLogins={agentLogins} onSeen={noSeen} nowMs={NOW} />)
      expect(html).not.toContain("<a ")
      expect(html).toContain("your Keycloak account page, Applications")
      expect(html).toContain("client ID (your operator knows it)")
      expect(html).toContain("choose Remove access")
    }
    const moved = renderToStaticMarkup(<Notices notices={[{ ...base, verdict: "moved" }]} onSeen={noSeen} nowMs={NOW} />)
    expect(moved).not.toContain("Remove access")
  })

  it("a copied host key: rotate first, then end the logins, then restart", () => {
    const text = noticeText({ ...base, kind: "host_key" })
    const at = ["Rotate the host key", "every other console", "end all your agents' logins", "restart"].map((w) => text.indexOf(w))
    expect(at.every((i) => i >= 0)).toBe(true)
    expect([...at].sort((a, b) => a - b)).toEqual(at)
  })

  it("keeps an unconfirmed copied notice past the old 24 h + 24 h", () => {
    const later = renderToStaticMarkup(<Notices notices={[base]} onSeen={noSeen} nowMs={NOW + 49 * HOUR} />)
    expect(later).toContain("unconfirmed")
    expect(later).toContain(">Seen</button>")
    expect(renderToStaticMarkup(<Notices notices={[base]} onSeen={noSeen} nowMs={base.exp + 1} />)).toBe("")
  })

  it("shows a moved notice as a report of a day", () => {
    const moved: TheftNotice = { ...base, verdict: "moved", exp: base.at + 24 * HOUR }
    const html = renderToStaticMarkup(<Notices notices={[moved]} onSeen={noSeen} nowMs={NOW} />)
    expect(html).toContain("until ")
    expect(html).toContain("Your login key was used from another network: agent-b")
    expect(html).not.toContain("unconfirmed")
    expect(html).not.toContain("chip--open")
    expect(renderToStaticMarkup(<Notices notices={[moved]} onSeen={noSeen} nowMs={moved.exp} />)).toBe("")
  })

  it("sits under the Asks heading, above the asks", () => {
    const html = renderToStaticMarkup(<Asks api={mockApi()} asks={[]} onOpenThread={() => {}} onThread={() => {}}
      notices={<Notices notices={[base]} onSeen={noSeen} nowMs={NOW} />} />)
    const heading = html.indexOf("<h1>Asks</h1>")
    const warning = html.indexOf('aria-label="Login warnings"')
    expect(heading).toBeGreaterThanOrEqual(0)
    expect(warning).toBeGreaterThan(heading)
    expect(warning).toBeLessThan(html.indexOf('aria-label="Asks"'))
  })

  it("shows on every other page as a banner that leads to Asks, until its life ends", () => {
    let shown = 0
    const html = renderToStaticMarkup(<NoticeBanner notices={[base]} onShow={() => { shown++ }} nowMs={NOW} />)
    expect(html).toContain('role="alert"')
    expect(html).toContain("Your login key was copied: agent-b.")
    expect(html).toContain(">Show on Asks</button>")
    expect(html).not.toContain("dismiss")  // only Seen ends it
    expect(shown).toBe(0)
    const two = renderToStaticMarkup(<NoticeBanner notices={[base, { ...base, id: "m", verdict: "moved" }]}
      onShow={() => {}} nowMs={NOW} />)
    expect(two).toContain("2 warnings about your login key, 1 of them copied.")
    expect(renderToStaticMarkup(<NoticeBanner notices={[]} onShow={() => {}} nowMs={NOW} />)).toBe("")
    expect(renderToStaticMarkup(<NoticeBanner notices={[base]} onShow={() => {}} nowMs={base.exp} />)).toBe("")
  })

  it("is counted in the Asks number, marked as the operator's", () => {
    const html = renderToStaticMarkup(
      <TopBar view="agents" setView={() => {}} openAsks={3} forMe={0} warnings={1} conn="live"
        operator="dion" theme="light" onToggleTheme={() => {}} />)
    expect(html).toMatch(/class="topbar__badge topbar__badge--for-me"[^>]*>4<\/span>/)
    expect(badgeTitle(3, 0, 1)).toBe("3 open; 1 warning about your login key")
    expect(badgeTitle(3, 1, 2)).toBe("3 open, 1 for you; 2 warnings about your login key")
    expect(badgeTitle(3, 0, 0)).toBe("3 open")
    const none = renderToStaticMarkup(
      <TopBar view="agents" setView={() => {}} openAsks={3} forMe={0} conn="live"
        operator="dion" theme="light" onToggleTheme={() => {}} />)
    expect(none).toMatch(/class="topbar__badge"[^>]*>3<\/span>/)
  })

  it("keeps nothing in the browser", () => {
    const touched: string[] = []
    vi.stubGlobal("window", { get localStorage(): unknown { touched.push("localStorage"); throw new Error("no") } })
    renderToStaticMarkup(<Notices notices={[base]} onSeen={noSeen} nowMs={NOW} />)
    expect(touched).toEqual([])
  })

  it("offers Seen all above two or more warnings, and only with a handler", () => {
    const two = [base, { ...base, id: "k3x9q2m4n5p6r7s9", agent: "agent-c" }]
    const withAll = renderToStaticMarkup(<Notices notices={two} onSeen={noSeen} onSeenAll={noSeen} nowMs={NOW} />)
    expect(withAll).toContain("Seen all (2)")
    expect(withAll.indexOf("Seen all (2)")).toBeLessThan(withAll.indexOf("<ul"))
    expect(renderToStaticMarkup(<Notices notices={[base]} onSeen={noSeen} onSeenAll={noSeen} nowMs={NOW} />)).not.toContain("Seen all")
    expect(renderToStaticMarkup(<Notices notices={two} onSeen={noSeen} nowMs={NOW} />)).not.toContain("Seen all")
  })

  it("sends Seen all as a same-origin POST with no id", async () => {
    const calls: [string, RequestInit | undefined][] = []
    const answer = (status: number, body: object) => new Response(JSON.stringify(body), { status })
    const replies = [answer(200, { state: "confirmed", n: 3 }), answer(202, { state: "sent", n: 2 }),
      answer(200, { state: "none", n: 0 }), answer(503, { state: "unavailable", n: 1 })]
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      calls.push([url, init])
      return Promise.resolve(replies.shift())
    })
    const api = httpApi("")
    expect(await api.confirmAllNotices()).toEqual({ state: "confirmed", n: 3 })
    expect(await api.confirmAllNotices()).toEqual({ state: "sent", n: 2 })
    expect(await api.confirmAllNotices()).toEqual({ state: "none", n: 0 })
    await expect(api.confirmAllNotices()).rejects.toThrow()
    expect(calls[0]).toEqual(["/v1/notices/confirm-all", { method: "POST", credentials: "same-origin" }])
  })

  it("sends Seen as a same-origin POST with the key alone", async () => {
    const calls: [string, RequestInit | undefined][] = []
    const answer = (status: number, state: string) => new Response(JSON.stringify({ state }), { status })
    const replies = [answer(200, "confirmed"), answer(202, "sent"), answer(404, "unknown")]
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      calls.push([url, init])
      return Promise.resolve(replies.shift())
    })
    const api = httpApi("")
    expect(await api.confirmNotice(base.id)).toBe("confirmed")
    expect(await api.confirmNotice(base.id)).toBe("sent")
    await expect(api.confirmNotice("zzzzzzzzzzzzzzzz")).rejects.toThrow("no longer open")
    expect(calls[0]).toEqual([`/v1/notices/confirm?id=${base.id}`, { method: "POST", credentials: "same-origin" }])
  })
})
