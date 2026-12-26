import type { ConnState, Reading } from "../api/types"
import { useReading } from "./BusReading"

// What the top bar says of the bus: the Asks number and the stream's state (RT-6.43 step 15).

/** The Asks number; a dash while the asks are not read from the bus (`loaded`) and nothing is known to wait. */
export function Badge({ total, forYou, title, loaded = true }: { total: number; forYou: number; title: string; loaded?: boolean }) {
  const reading = useReading()
  const known = (loaded && reading === "yes") || total > 0
  if (!known) return <span className="topbar__badge">–</span>
  return <span className={"topbar__badge" + (forYou > 0 ? " topbar__badge--for-me" : "")} title={title}>{total}</span>
}

/** A live stream over a bus the console does not read is not "live". */
const LIVE: Record<Reading, ConnState> = { yes: "live", wait: "live", no: "reconnecting", ended: "error" }

export function Conn({ stream }: { stream: ConnState }) {
  const reading = useReading()
  const conn = stream === "live" ? LIVE[reading] : stream
  return (
    <span className={"topbar__conn topbar__conn--" + conn} title={"flock stream: " + conn}>
      <i aria-hidden="true" />{conn === "syncing" ? "syncing…" : conn}
    </span>
  )
}
