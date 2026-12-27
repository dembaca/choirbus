import { describe, expect, it } from "vitest"
import { renderToStaticMarkup } from "react-dom/server"
import type { ActivityBar } from "../api/types"
import { mockApi } from "../api/mock"
import { WaitHistogram } from "./WaitHistogram"
import { ActivityChart, AsksCard, Cards, RANGES, ShareCard, Stats, TokensCard, TrafficCard, barLabel } from "./Stats"

const groups = [{ id: "working", label: "working on it" }, { id: "finished", label: "finished something" },
  { id: "asking", label: "asking a human" }, { id: "organising", label: "organising" }]

describe("Stats (#284)", () => {
  it("offers the five time ranges and names the range under the heading", () => {
    expect(RANGES.map((r) => r.label)).toEqual(["24 h", "7 days", "30 days", "90 days", "12 months"])
    const html = renderToStaticMarkup(<Stats api={mockApi()} onFail={() => {}} range="30d" onRange={() => {}} />)
    expect(html).toContain("<h1>Stats</h1>")
    expect(html).toContain("the last 30 days")
    expect(html).toContain('aria-pressed="true">30 days<')
    for (const r of RANGES) expect(html).toContain(`>${r.label}</button>`)
  })

  it("draws a stacked bar per bucket with the exact words in its title, and explains the groups", () => {
    const bars: ActivityBar[] = [
      { start: 1763942400, groups: { working: 5, finished: 2, asking: 1, organising: 3 },
        words: { ACK: 3, PROGRESS: 2, RESULT: 1, DONE: 1, ask: 1, TASK: 1, plain: 2 } },
      { start: 1764028800, groups: { working: 0, finished: 0, asking: 0, organising: 0 }, words: {} },
    ]
    const html = renderToStaticMarkup(<ActivityChart activity={{ bucket: "day", groups, bars }} />)
    expect(html.match(/activity__col/g)).toHaveLength(2)
    expect(html).toContain("ACK 3, PROGRESS 2, RESULT 1, DONE 1, ask 1, TASK 1, plain 2")
    for (const l of groups) expect(html).toContain(l.label)
    expect(html).toContain("ACK, PROGRESS")
    expect(html).toContain("TASK, HELLO, IDLE, BYE, plain posts")
    expect(html).toContain("Every post of an agent starts with a bus word")
    expect(html).toContain("people&#x27;s posts are not in it")
    // one legend, and no paragraph of explanation: the words and the footnote are in tooltips and for screen readers
    for (const l of groups) expect(html.split(`>${l.label}<`)).toHaveLength(2)
    expect(html).toContain('title="ACK, PROGRESS">working on it<span class="sr-only"> (ACK, PROGRESS)</span>')
    expect(html).toContain('<span class="info" title="Every post of an agent starts with a bus word.')
    expect(html).not.toMatch(/<p[ >]/)
    expect(html).not.toMatch(/fleet/i)
  })

  it("24 h shows its hourly bars with the note on how many lines carried hours", () => {
    const bars: ActivityBar[] = Array.from({ length: 24 }, (_, i) => ({
      start: 1763942400 + i * 3600, groups: { working: i === 23 ? 3 : 0, finished: 0, asking: 0, organising: 0 },
      words: (i === 23 ? { ACK: 3 } : {}) as Record<string, number> }))
    const html = renderToStaticMarkup(
      <ActivityChart activity={{ bucket: "hour", groups, bars, hours: { lines: 3, of: 5 } }} />)
    expect(html.match(/activity__col/g)).toHaveLength(24)
    expect(html).toContain("Hours from 3 of 5 lines. Running sessions are still to come:")
    expect(html).toContain("their hours arrive only with their next daily part.")
    expect(html).not.toContain("n/a")
    const dayChart = renderToStaticMarkup(<ActivityChart activity={{ bucket: "day", groups, bars }} />)
    expect(dayChart).not.toContain("Running sessions")
  })

  it("the mock's 24 h card has the bars and the note", async () => {
    const act = (await mockApi().stats("24h"))[0].activity!
    expect(act.bars).toHaveLength(24)
    expect(act.hours).toEqual({ lines: 3, of: 5 })
    expect(act.unavailable).toBeUndefined()
  })

  it("says why 24 h has no bars when no line carries hours, and when nothing was counted", () => {
    const why = "hourly figures need agents that publish hourly"
    const html = renderToStaticMarkup(
      <ActivityChart activity={{ bucket: "hour", groups, bars: [], unavailable: "no hourly data yet", reason: why }} />)
    expect(html).toContain("no hourly data yet")
    expect(html).toContain(why)
    expect(html).not.toMatch(/>0</)
    expect(html).not.toContain("activity__col")
    expect(html).not.toContain("Running sessions")
    const none = renderToStaticMarkup(<ActivityChart activity={{ bucket: "day", groups, bars: [] }} />)
    expect(none).toContain("no posts counted in this range")
  })

  it("builds no old report markup anywhere on the page", async () => {
    const html = renderToStaticMarkup(<Cards reports={await mockApi().stats("7d")} />)
    expect(html).not.toContain("report__")
    expect(html).not.toMatch(/class="report[ "]/)
    expect(html.match(/<section/g)).toHaveLength(5)
  })

  it("share card: a thin bar per version, full width 20 %, n/a for a version without counts", async () => {
    const r = (await mockApi().stats("7d")).find((x) => x.id === "share-per-version")!
    const html = renderToStaticMarkup(<ShareCard report={r} />)
    expect(html).toContain("0.100.0")
    expect(html).toContain("7.4%")
    expect(html).toContain('aria-label="0.100.0: 7.4 percent of all tokens"')
    expect(html).toContain("width:37%")
    expect(html).toContain('aria-label="0.99.0: n/a, no token counts"')
    expect(html).toContain("The bar&#x27;s full width is 20%")
    expect(html).not.toMatch(/>0%</)
  })

  it("asks card: the range and the range before as table rows, headers with scope", async () => {
    const reports = await mockApi().stats("7d")
    const html = renderToStaticMarkup(<AsksCard now={reports.find((x) => x.id === "asks")!}
      before={reports.find((x) => x.id === "asks-before")} />)
    for (const h of ["Window", "Asked", "Answered", "Mean wait", "Longest wait"]) expect(html).toContain(`scope="col">${h}<`)
    expect(html).toContain('scope="row">7 d<')
    expect(html).toContain('scope="row">The 7 d before<')
    expect(html).toContain("stats-asks__row--before")
    expect(html).toContain('<td data-label="Asked">19</td>')
    expect(html).toContain("11 min")
    expect(html).toContain("38 min")
    expect(html).toContain("An ask that expired without an answer counts as asked")
  })

  it("asks card: the range before the stream does not hold is n/a with its reason, never 0", async () => {
    const reports = await mockApi().stats("12m")
    const before = reports.find((r) => r.id === "asks-before")!
    expect(before.window).toBe("the 12 mo before")
    expect(before.fields.every((f) => f.value === null)).toBe(true)
    const html = renderToStaticMarkup(<AsksCard now={reports.find((x) => x.id === "asks")!} before={before} />)
    expect(html).toContain("The 12 mo before: n/a, the stream holds 12 months at most")
    expect(html.match(/<td data-label="[^"]+">n\/a<\/td>/g)).toHaveLength(5)
    expect(html).not.toMatch(/<td[^>]*>0/)
    const held = await mockApi().stats("7d")
    expect(held.find((r) => r.id === "asks-before")!.unavailable).toBeUndefined()
  })

  it("asks card: the wait-time histogram, one bar per bucket with its counts in the label (RT-6.43)", async () => {
    const reports = await mockApi().stats("7d")
    const html = renderToStaticMarkup(<AsksCard now={reports.find((x) => x.id === "asks")!}
      before={reports.find((x) => x.id === "asks-before")} />)
    expect(html).toContain("How long people took to answer")
    for (const b of ["Under 1 min", "1-5 min", "5-15 min", "15-60 min", "1-4 h", "Over 4 h", "Still open at the part&#x27;s end"]) {
      expect(html).toContain(`<span class="stats-bars__label">${b}</span>`)
    }
    expect(html).toContain('aria-label="1-5 min: 6, the range before: 5"')
    expect(html).toContain('aria-label="Over 4 h: 0, the range before: 0"')
    expect(html).toContain("stats-bars__fill--before")
    expect(html).toContain("The muted bar is the range before.")
    expect(html).not.toContain("answered asks carry a wait time") // the mock's buckets cover every answer
    // the widest bar (6 in 1-5 min) fills the track, a smaller one is relative to it
    expect(html).toContain("width:100%")
    expect(html).toContain("width:50%")
  })

  const held0 = (rs: Awaited<ReturnType<ReturnType<typeof mockApi>["stats"]>>) => rs.find((x) => x.id === "asks-before")!

  it("wait histogram: n/a, never 0, when the lines carry no wait times; no muted bar without a range before", async () => {
    const reports = await mockApi().stats("7d")
    const now = reports.find((x) => x.id === "asks")!
    const na = { ...now, fields: now.fields.map((f) => f.label.startsWith("answered in ") ? { ...f, value: null } : f) }
    const html = renderToStaticMarkup(<WaitHistogram now={na} />)
    expect(html).toContain("n/a: the agents&#x27; lines in this range carry no wait times yet")
    expect(html).not.toContain("stats-bars__fill")
    const one = renderToStaticMarkup(<WaitHistogram now={now} />)
    expect(one).not.toContain("stats-bars__fill--before")
    expect(one).not.toContain("range before")
    // a mixed range: the buckets hold fewer answers than the table says, and the card says so
    const mixed = { ...now, fields: now.fields.map((f) => f.label === "answered with a wait time" ? { ...f, value: 5 } : f) }
    expect(renderToStaticMarkup(<WaitHistogram now={mixed} />)).toContain("5 of 18 answered asks carry a wait time")
    // a range before without buckets draws no muted bar and no note about it
    const bare = { ...held0(reports), fields: held0(reports).fields.map((f) => f.label.startsWith("answered in ") ? { ...f, value: null } : f) }
    const noBefore = renderToStaticMarkup(<WaitHistogram now={now} before={bare} />)
    expect(noBefore).not.toContain("stats-bars__fill--before")
    expect(noBefore).not.toContain("The muted bar")
    const noBuckets = renderToStaticMarkup(<WaitHistogram now={{ ...now, fields: [] }} />)
    expect(noBuckets).toBe("")
    // the range before not held: its bars are left out, n/a is no 0
    const held = reports.find((x) => x.id === "asks-before")!
    const gone = renderToStaticMarkup(<WaitHistogram now={now} before={{ ...held, unavailable: "not held" }} />)
    expect(gone).not.toContain("stats-bars__fill--before")
  })

  it("traffic card: bars relative to the largest with thousands separators, n/a where missing", async () => {
    const r = (await mockApi().stats("7d")).find((x) => x.id === "traffic-by-category")!
    const html = renderToStaticMarkup(<TrafficCard report={r} />)
    expect(html).toContain("96,400")
    expect(html).toContain("width:100%")
    expect(html).toContain('aria-label="Items, Bus overhead: 212"')
    expect(html).toContain("Counted from the STATS lines every session publishes.")
    const na = { ...r, fields: r.fields.map((f) => ({ ...f, value: null })), unavailable: "no lines in this range" }
    const nahtml = renderToStaticMarkup(<TrafficCard report={na} />)
    expect(nahtml).toContain("n/a: no lines in this range")
    expect(nahtml).toContain('aria-label="Items, Bus overhead: n/a"')
    expect(nahtml).not.toMatch(/>0</)
  })

  it("tokens card: estimated chip, unit switch, a stacked bar per row with its numbers in the label", async () => {
    const r = (await mockApi().stats("7d")).find((x) => x.id === "tokens-by-category")!
    const html = renderToStaticMarkup(<TokensCard report={r} />)
    expect(html).toContain("estimated</span>")
    expect(html).toContain('aria-pressed="true">Input-token equivalents<')
    expect(html).toContain('aria-pressed="false">Raw tokens<')
    expect(html).toContain('aria-label="flock: 83 percent task work, 6 percent bus overhead, 11 percent coordination"')
    for (const l of ["task work", "bus overhead", "coordination"]) expect(html).toContain(l)
    expect(html).toContain("A request&#x27;s tokens are split by what its context and output hold")
    const none = renderToStaticMarkup(<TokensCard report={{ ...r, stacks: [], unavailable: "no token split" }} />)
    expect(none).toContain("n/a: no token split")
  })

  it("labels a bar by its bucket, in UTC", () => {
    expect(barLabel(Date.UTC(2026, 10, 2) / 1000, "week")).toMatch(/^week of /)
    expect(barLabel(Date.UTC(2026, 10, 2) / 1000, "month")).toMatch(/26/)
  })
})
