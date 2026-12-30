// The service tiles of the Stats page and the mark on its tab (RT-6.66, ADR-044 part 2;
// operators only): the accepted picture of 2026-12-23. Four tiles, each with its state as a word and a
// symbol, since when, up to two numbers, and one sentence only when it is not OK.
import { useCallback, useState } from "react"
import type { ConsoleApi, ServicesAnswer, ServiceTile } from "../api/types"
import { usePolled } from "../polled"
import "./Services.css"
import { wait } from "./text"

export const SERVICES_EVERY_MS = 30_000
export const SERVICES_LOADING_MS = 3_000

/** When to ask again: soon while a tile is still loading. */
export function servicesEvery(answer: ServicesAnswer | null): number {
  return answer?.services.some((s) => s.state === "loading") ? SERVICES_LOADING_MS : SERVICES_EVERY_MS
}

/** `GET /v1/services` every 30 s while `on`, every 3 s while a tile is loading; null until it
 * answered, and after a read that failed: an old OK would say nothing about now. */
export function useServices(api: ConsoleApi, on: boolean): ServicesAnswer | null {
  const [answer, setAnswer] = useState<ServicesAnswer | null>(null)
  const load = useCallback(() => api.services().then(setAnswer, () => { setAnswer(null) }), [api])
  usePolled(on, load, servicesEvery(answer))
  return on ? answer : null
}

const NAME: Record<ServiceTile["id"], string> = { auth: "Login service", nats: "NATS", bridge: "Bridge", console: "Console" }
const STATE: Record<ServiceTile["state"], string> = { ok: "OK", fault: "Fault", none: "No report", loading: "Loading…" }

type Figure = readonly [key: string, label: string, text: (n: number) => string]
const whole = (n: number) => n.toLocaleString("en-US")
const FIGURES: Record<ServiceTile["id"], readonly Figure[]> = {
  auth: [["logins_1h", "logins, last hour", whole], ["refused_1h", "refused", whole]],
  nats: [["response_ms", "response time", (n) => `${whole(n)} ms`], ["agents", "agents reachable", whole]],
  bridge: [["oldest_undelivered_sec", "oldest undelivered", (n) => n === 0 ? "none" : wait(n)], ["homes_stuck", "stuck homes", whole]],
  console: [["data_age_sec", "data age", wait]],
}

/** The sentence of a fault, by its service and reason word; a word not listed here (a newer
 * service) gets the plain sentence, never the word itself. */
const FAULTS: Record<ServiceTile["id"], Record<string, string>> = {
  auth: {
    keycloak: "The login service cannot reach Keycloak, so new logins may fail.",
  },
  nats: { unreachable: "NATS does not answer the console." },
  bridge: {
    failed: "A part of the bridge has stopped, so posts may not reach people or agents.",
    mattermost: "The bridge has lost its connection to Mattermost, so people there see no new posts or asks.",
    homes_stuck: "The bridge cannot deliver the posts of some homes.",
  },
  console: { pin: "The signature of the pinned release does not verify, so agents get no version from the console." },
}

export function sentence(tile: ServiceTile): string | null {
  const name = tile.id === "nats" ? "NATS" : `The ${NAME[tile.id].toLowerCase()}`
  if (tile.state === "none") {
    const what = tile.last === null ? "has sent no report" : "stopped writing reports"
    return `${name} ${what}, so its state is not known.`
  }
  if (tile.state !== "fault") return null
  const known = FAULTS[tile.id]
  return tile.reason !== null && Object.hasOwn(known, tile.reason) ? known[tile.reason] : `${name} reports a fault.`
}

/** "09:12" for today, "14 Dec, 07:30" for another day, in the browser's time. */
export function stamp(sec: number, now = new Date()): string {
  const at = new Date(sec * 1000)
  const time = at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
  if (at.toDateString() === now.toDateString()) return time
  return `${at.toLocaleDateString("en-GB", { day: "numeric", month: "short" })}, ${time}`
}

function when(tile: ServiceTile): string | null {
  if (tile.state === "none") return tile.last === null ? null : `last report ${stamp(tile.last)}`
  return tile.since === null ? null : `since ${stamp(tile.since)}`
}

function StateIcon({ state }: { state: ServiceTile["state"] }) {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {state === "ok" && <><circle cx="12" cy="12" r="10" /><path d="M7.5 12.5l3 3 6-6.5" /></>}
      {state === "fault" && <><path d="M12 3 22 20H2z" /><path d="M12 10v4.5M12 17.4v.1" /></>}
      {state === "loading" && <><circle cx="12" cy="12" r="10" /><path d="M7.5 12h.1M12 12h.1M16.5 12h.1" /></>}
      {state === "none" && <><circle cx="12" cy="12" r="10" strokeDasharray="3.5 3" />
        <path d="M9.4 9.2a2.7 2.7 0 1 1 3.9 2.4c-.9.5-1.3 1-1.3 2M12 17v.1" /></>}
    </svg>
  )
}

function Tile({ tile }: { tile: ServiceTile }) {
  const time = when(tile)
  const why = sentence(tile)
  return (
    <article className={`service service--${tile.state}`}
      aria-label={[`${NAME[tile.id]}: ${STATE[tile.state]}`, time].filter(Boolean).join(", ")}>
      <h3 className="service__name">{NAME[tile.id]}</h3>
      <div className="service__head">
        <span className="service__state"><StateIcon state={tile.state} />{STATE[tile.state]}</span>
        {time && <span className="service__time">{time}</span>}
      </div>
      {tile.state !== "loading" && <dl className="service__figures">
        {FIGURES[tile.id].map(([key, label, text]) => {
          const n = tile.numbers[key] ?? null
          return <div key={key}><dt>{label}</dt><dd>{n === null ? "n/a" : text(n)}</dd></div>
        })}
      </dl>}
      {why && <p className="service__why">{why}</p>}
    </article>
  )
}

export function Services({ tiles }: { tiles: ServiceTile[] }) {
  return (
    <section className="services" aria-label="Services">
      <h2 className="services__title">Services · right now, whatever the time range</h2>
      <div className="services__tiles">
        {tiles.map((tile) => <Tile key={tile.id} tile={tile} />)}
      </div>
    </section>
  )
}

/** The mark on the Stats tab: red "!" while a service has a fault, else a grey "?" while one
 * sends no report, else none. */
export function ServiceMark({ answer }: { answer: ServicesAnswer | null }) {
  const states = answer?.services.map((s) => s.state) ?? []
  const worst = states.includes("fault") ? "fault" : states.includes("none") ? "none" : null
  if (worst === null) return null
  const says = worst === "fault" ? "a service has a fault" : "a service sends no report"
  return <span className={`service-mark service-mark--${worst}`} role="img" aria-label={says} title={says}>{worst === "fault" ? "!" : "?"}</span>
}
