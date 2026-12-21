import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { JoinPending, JoinPendingEntry } from "../api/types"
import { CODE_TEXT, SAID_TEXT, JoinPendingView, headline } from "./JoinPending"

const NOW = 1_800_000_000_000
const entry = (over: Partial<JoinPendingEntry> = {}): JoinPendingEntry =>
  ({ key: "ab12cd34", home: "dev", host: "mbp-1", project: "choirbus", harness: "claude-code",
     source: "10.0.0.1", at: NOW - 90_000, ...over })
const view = (w: JoinPending | null) => renderToStaticMarkup(<JoinPendingView waiting={w} now={NOW} />)

describe("the logins that wait", () => {
  it("counts them in the headline", () => {
    expect(headline(1)).toBe("1 agent waits to join")
    expect(headline(2)).toBe("2 agents wait to join")
  })
  it("shows nothing while none waits or the console has no route", () => {
    expect(view(null)).toBe("")
    expect(view({ entries: [], sign_in: "https://kc/device" })).toBe("")
  })
  it("shows host, project, harness, home, source and age, with the console's own sign-in link", () => {
    const html = view({ entries: [entry()], sign_in: "https://kc.example/realms/ops/device" })
    expect(html).toContain("1 agent waits to join")
    expect(html).toContain("mbp-1 · choirbus · claude-code")
    expect(html).toContain("home dev, from 10.0.0.1, 1 min ago")
    expect(html).toContain('href="https://kc.example/realms/ops/device"')
    expect(html).toContain('rel="noopener noreferrer"')
    expect(html).toContain(CODE_TEXT)
    expect(html).toContain(SAID_TEXT)
  })
  it("has no button where the console serves no issuer, and escapes what a host sent", () => {
    const html = view({ entries: [entry({ host: "<img src=x onerror=1>" })], sign_in: null })
    expect(html).not.toContain("Sign in")
    expect(html).not.toContain("<img")
  })
})
