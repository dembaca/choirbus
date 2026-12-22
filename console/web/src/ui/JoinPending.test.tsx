import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import type { JoinPending, JoinPendingEntry } from "../api/types"
import { CODE_TEXT, SAID_TEXT, JoinHint, JoinPendingView, headline } from "./JoinPending"
import { JoinRail } from "./Glance"
import { TopBar, badgeTitle } from "./TopBar"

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
    expect(html).toContain(">Waiting to join</h2>")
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

describe("the Asks badge counts the logins that wait", () => {
  const bar = (joins: number) => renderToStaticMarkup(<TopBar view="agents" setView={() => {}} openAsks={2}
    forMe={0} joins={joins} conn="live" operator="dion" theme="light" onToggleTheme={() => {}} />)
  it("in the number, the for-me styling and the title", () => {
    const html = bar(1)
    expect(html).toContain('topbar__badge--for-me" title="2 open, 1 agent waits to join">3<')
    expect(badgeTitle(2, 1, 0, 1)).toBe("2 open, 1 for you, 1 agent waits to join")
  })
  it("keeps its wording when none waits", () => {
    expect(bar(0)).toContain('class="topbar__badge" title="2 open">2<')
    expect(badgeTitle(2, 1, 0, 0)).toBe("2 open, 1 for you")
  })
})

describe("the Agents page's line and the folded rail's box", () => {
  it("show nothing while none waits", () => {
    expect(renderToStaticMarkup(<JoinHint count={0} onShow={() => {}} />)).toBe("")
    expect(renderToStaticMarkup(<JoinRail count={0} onShow={() => {}} />)).toBe("")
  })
  it("say how many wait, without the rows", () => {
    const hint = renderToStaticMarkup(<JoinHint count={2} onShow={() => {}} />)
    expect(hint).toContain("2 agents wait to join")
    expect(hint).toContain(">Show on Asks</button>")
    const rail = renderToStaticMarkup(<JoinRail count={2} onShow={() => {}} />)
    expect(rail).toContain('class="rail rail--hot rail--joins"')
    expect(rail).toContain('title="2 agents wait to join" aria-label="2 agents wait to join">+2<span class="rail__label sr-only"> to join</span></button>')
  })
  it("go where they are told on a click", () => {
    const show = () => {}
    expect(JoinRail({ count: 1, onShow: show })?.props.onClick).toBe(show)
    const [, button] = JoinHint({ count: 1, onShow: show })?.props.children
    expect(button.props.onClick).toBe(show)
  })
})
