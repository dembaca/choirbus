import { createContext, useContext } from "react"
import { startLogin } from "../api/http"
import type { Reading } from "../api/types"

// Whether this login reads the bus (RT-6.43 step 15, #1520), for every view: without it an empty list says
// nothing, so no view may call it empty.

export const ReadingContext = createContext<Reading>("yes")
export const useReading = (): Reading => useContext(ReadingContext)

/** Whether the bus is read and the page's own stream stands: what is only true now shows then alone (#1644). */
export const LiveContext = createContext(true)

/** Nothing is read and the console says so; `wait` is a login or a short reconnect, which it does not. */
export const stopped = (reading: Reading): boolean => reading === "no" || reading === "ended"

/** An answer as it came, `under` the reading at its request. */
export type Read<T> = { answer: T | null; under: Reading }

/** What a page shows of an answer: one that holds nothing (`some` false) says nothing, unless the bus was read
 * when it was asked for and still is. */
export const answerShown = <T,>({ answer, under }: Read<T>, some: boolean, reading: Reading): T | null =>
  (some || (under === "yes" && reading === "yes") ? answer : null)

/** In place of what is not known: `waiting` while it may come any moment, else a dash. */
export const unknownYet = (reading: Reading, waiting: string): string => (stopped(reading) ? "–" : waiting)

export const NOT_READING = "The console cannot read the bus right now."

/** One notice for the whole app; it goes by itself once the bus is read. The server does not know the cause
 * (NATS says the same for a refused login and a login service that is down), so none is named. */
export function BusNotice({ reading, on }: { reading: Reading; on: boolean }) {
  if (!on || !stopped(reading)) return null
  return (
    <div className="notice" role="alert">
      <span>{NOT_READING}</span>
      {reading === "ended" && <button type="button" onClick={startLogin}>Sign in again</button>}
    </div>
  )
}
