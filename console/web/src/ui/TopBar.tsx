import { LogOut } from "lucide-react"
import { useEffect, useRef } from "react"
import type { ConnState } from "../api/types"
import { toggleLabel, type Theme } from "../theme"
import { clearAll } from "../trust/sessionStore"
import { Logo, MoonIcon, SunIcon } from "./icons"
import { headline } from "./JoinPending"
import { stopped, useReading } from "./BusReading"
import "./TopBar.css"

export type View = "agents" | "asks" | "progress" | "stats" | "homes"

export const VIEW_LABEL: Record<View, string> = {
  agents: "Agents",
  asks: "Asks",
  progress: "Progress",
  stats: "Stats",
  homes: "Manage",
}

// #283: the agents list is the start page; #326: Progress after Asks; #817 slice 5:
// Manage (the view id stays "homes", so every address keeps working) before Stats,
// and Stats always last (a test pins the order).
export const NAV: readonly View[] = ["agents", "asks", "progress", "homes", "stats"]

/** What a person outside the operators group sees: the Manage page alone. */
const HOMES_ONLY: readonly View[] = ["homes"]

/** What a member who is no operator sees (ADR-035 point 5): her own sphere, no Stats. */
export const MEMBER_NAV: readonly View[] = NAV.filter((id) => id !== "stats")

/** The top bar (the agreed design, 2026-11-25; #283): the Choirbus logo and
 * wordmark, which leads to the agents list, the four views Agents (the start page),
 * Asks, Progress (#326) and Stats, with the number of open asks and of the warnings
 * about the operator's own login key beside Asks (orange when one is the operator's:
 * a warning always is, RT-6.34; so is an agent that waits to join), the flock stream's state (one state for the whole
 * console), the theme toggle, and the logged-in operator with the logout. The console
 * reads; its one write is "Seen" on such a warning. */
/** Keeps `--topbar-now` at the bar's real height: the drawer starts below it, and the
 * bar wraps to two or three lines on a narrow window (#367). */
function useBarHeight() {
  const bar = useRef<HTMLElement>(null)
  useEffect(() => {
    const el = bar.current
    if (!el || typeof ResizeObserver === "undefined") return
    const root = document.documentElement
    const set = () => root.style.setProperty("--topbar-now", `${Math.ceil(el.getBoundingClientRect().height)}px`)
    set()
    const watch = new ResizeObserver(set)
    watch.observe(el)
    return () => { watch.disconnect(); root.style.removeProperty("--topbar-now") }
  }, [])
  return bar
}

export function TopBar({ view, setView, openAsks, forMe, warnings = 0, joins = 0, conn, operator, theme, onToggleTheme, homesOnly = false, member = false }: {
  view: View
  setView: (view: View) => void
  openAsks: number
  forMe: number
  /** Open theft notices about the operator's own login key (RT-6.34), counted with the asks. */
  warnings?: number
  /** Logins that wait for the person (ADR-040 point 3.3), counted with the asks. */
  joins?: number
  conn: ConnState
  operator: string
  theme: Theme
  onToggleTheme: () => void
  /** A person who is not an operator: only Manage, no Asks badge, no flock-stream state. */
  homesOnly?: boolean
  /** A member's own view (ADR-035): every view but Stats. */
  member?: boolean
}) {
  const barHeight = useBarHeight()
  return (
    <header className="topbar" ref={barHeight}>
      <div className="topbar__inner">
        <button type="button" className="topbar__brand" onClick={() => setView(homesOnly ? "homes" : "agents")}
          aria-label={homesOnly ? "Choirbus, the homes" : "Choirbus, the agents"}>
          <Logo size={28} />
          <span>Choirbus</span>
        </button>
        <nav className="topbar__nav" aria-label="Views">
          {(homesOnly ? HOMES_ONLY : member ? MEMBER_NAV : NAV).map((id) => (
            <button
              key={id}
              type="button"
              className={"topbar__link" + (view === id ? " topbar__link--active" : "")}
              aria-current={view === id ? "page" : undefined}
              onClick={() => setView(id)}
            >
              <span className="topbar__label">
                <span>{VIEW_LABEL[id]}</span>
                {/* the bold width, reserved: picking a view moves nothing */}
                <span className="topbar__label-bold" aria-hidden="true">{VIEW_LABEL[id]}</span>
              </span>
              {id === "asks" && (
                <Badge openAsks={openAsks} forMe={forMe} warnings={warnings} joins={joins} />
              )}
            </button>
          ))}
        </nav>
        <div className="topbar__end">
          {!homesOnly && <Conn stream={conn} />}
          <ThemeToggle theme={theme} onToggle={onToggleTheme} />
          <span className="topbar__who" title={`signed in as ${operator}`}>
            <span className="topbar__avatar" aria-hidden="true">{initials(operator)}</span>
            <span className="topbar__name">{operator}</span>
          </span>
          {/* RT-6.43 step 9: a POST (no link or <img> can log anyone out);
              the server ends its session, then Keycloak's */}
          <form method="post" action="/logout" className="topbar__logout" onSubmit={endSessionKeys}>
            <button type="submit" title="log out of the console and of Keycloak">
              <LogOut size={13} aria-hidden="true" /> Log out
            </button>
          </form>
        </div>
      </div>
    </header>
  )
}

/** The Asks number; a dash while the bus is not read and nothing is known to wait. */
function Badge({ openAsks, forMe, warnings, joins }: Record<"openAsks" | "forMe" | "warnings" | "joins", number>) {
  const reading = useReading()
  const total = openAsks + warnings + joins
  if (reading !== "yes" && total === 0) return <span className="topbar__badge">–</span>
  return (
    <span className={"topbar__badge" + (forMe + warnings + joins > 0 ? " topbar__badge--for-me" : "")}
      title={badgeTitle(openAsks, forMe, warnings, joins)}>
      {total}
    </span>
  )
}

/** The stream's state; never "live" over a bus the console does not read (RT-6.43 step 15). */
function Conn({ stream }: { stream: ConnState }) {
  const reading = useReading()
  const conn = stream === "live" && stopped(reading) ? (reading === "ended" ? "error" : "reconnecting") : stream
  return (
    <span className={"topbar__conn topbar__conn--" + conn} title={"flock stream: " + conn}>
      <i aria-hidden="true" />{conn === "syncing" ? "syncing…" : conn}
    </span>
  )
}

/** The logout ends the session keys this browser keeps (RT-6.56 step 7) before the form goes: a
 * shared browser keeps no key that signs in the person's name. At most a second's wait. */
export function endSessionKeys(e: { preventDefault: () => void; currentTarget: HTMLFormElement }, clear = clearAll): void {
  e.preventDefault()
  const form = e.currentTarget
  const wait = new Promise((r) => setTimeout(r, 1000))
  void Promise.race([clear().catch(() => {}), wait]).finally(() => { form.submit() })
}

/** What the Asks number counts: the open asks, those for the operator, the
 * warnings about their own login key and the logins that wait for them. */
export function badgeTitle(openAsks: number, forMe: number, warnings: number, joins = 0): string {
  let title = forMe > 0 ? `${openAsks} open, ${forMe} for you` : `${openAsks} open`
  if (warnings > 0) title += `; ${warnings} ${warnings === 1 ? "warning" : "warnings"} about your login key`
  if (joins > 0) title += `${warnings > 0 ? ";" : ","} ${headline(joins)}`
  return title
}

/** The sun/moon button: it names the theme it switches to. */
export function ThemeToggle({ theme, onToggle }: { theme: Theme; onToggle: () => void }) {
  const label = toggleLabel(theme)
  return (
    <button type="button" className="topbar__icon" onClick={onToggle}
      aria-label={label} title={label}>
      {theme === "dark" ? <SunIcon /> : <MoonIcon />}
    </button>
  )
}

/** Two letters for the operator's square: the name's first letters. */
export function initials(name: string): string {
  const parts = name.split(/[^A-Za-z0-9]+/).filter(Boolean)
  if (parts.length === 0) return "?"
  const two = parts.length > 1 ? parts[0][0] + parts[1][0] : parts[0].slice(0, 2)
  return two.toUpperCase()
}
