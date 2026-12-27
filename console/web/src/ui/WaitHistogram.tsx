import { Info } from "./Info"
import { Fragment } from "react"
import type { Report } from "../api/types"
import "./Stats.css"
import { cap } from "./text"

const field = (report: Report | undefined, label: string): number | null =>
  report?.fields.find((f) => f.label === label)?.value ?? null

/** A count with thousands separators, or "n/a": a missing value is never 0. */
const count = (n: number | null): string => n === null ? "n/a" : n.toLocaleString("en-US")

const WAIT_PREFIX = "answered in "

/** The wait-time histogram of the answered asks (RT-6.43 step 8): one row per bucket the server
 * names (its fields "answered in <bucket>"), the range's bar and the range before's muted bar
 * below it, then the asks still open; a bar's label states its counts. n/a, never 0, while the
 * lines carry no wait buckets. */
export function WaitHistogram({ now, before }: { now: Report; before?: Report }) {
  const buckets = now.fields.filter((f) => f.label.startsWith(WAIT_PREFIX))
  if (buckets.length === 0) return null
  const rows = buckets.map((f) => ({
    label: cap(f.label.slice(WAIT_PREFIX.length)), v: f.value, b: field(before, f.label),
  }))
  const open = { label: "Still open at the part's end", v: field(now, "still open at the part's end"), b: field(before, "still open at the part's end") }
  const max = Math.max(0, ...[...rows, open].flatMap((r) => [r.v ?? 0, r.b ?? 0]))
  const w = (n: number | null) => n === null || max === 0 ? 0 : (n / max) * 100
  const none = rows.every((r) => r.v === null)
  const shownBefore = !!before && !before.unavailable
  const beforeBars = shownBefore && rows.some((r) => r.b !== null)
  const answered = field(now, "answered")
  const held = field(now, "answered with a wait time")
  const partial = answered !== null && held !== null && held < answered
  const bar = (r: { label: string; v: number | null; b: number | null }) => (
    <Fragment key={r.label}>
      <span className="stats-bars__label">{r.label}</span>
      <span className="stats-bars__track stats-bars__track--double" role="img"
        aria-label={r.v === null ? `${r.label}: n/a`
          : `${r.label}: ${count(r.v)}${beforeBars ? `, the range before: ${count(r.b)}` : ""}`}>
        {r.v !== null && <span className="stats-bars__fill stats-bars__fill--traffic" style={{ width: `${w(r.v)}%` }} />}
        {beforeBars && r.b !== null
          && <span className="stats-bars__fill stats-bars__fill--before" style={{ width: `${w(r.b)}%` }} />}
      </span>
      <span className="stats-bars__value" aria-hidden="true">{count(r.v)}</span>
    </Fragment>
  )
  return (
    <>
      <h3 className="stats-card__sub">
        How long people took to answer{!none && beforeBars && <> <Info text="The muted bar is the range before." /></>}
      </h3>
      {none
        ? <p className="stats-card__note" role="status">n/a: the agents&apos; lines in this range carry no wait times yet</p>
        : <div className="stats-bars stats-bars--traffic" role="group" aria-label="Answered asks by wait time">
            {rows.map(bar)}
            {bar(open)}
          </div>}
      {!none && partial && <p className="stats-card__note">
        {count(held)} of {count(answered)} answered asks carry a wait time: lines from older hosts have none.</p>}
    </>
  )
}
