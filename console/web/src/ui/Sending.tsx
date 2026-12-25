import { useEffect, useRef } from "react"
import "./Sending.css"

/** In place of a row of buttons while their send runs (#1598). The region stands there from the start, so
 * the word is announced; the row's owner gives it the focus the tapped button had. */
export function Sending({ busy, status }: { busy: boolean; status: { current: HTMLParagraphElement | null } }) {
  return <p className="sending small muted" role="status" tabIndex={-1} ref={status}>{busy ? "Sending…" : null}</p>
}

/** The region's ref, which takes the focus once a send starts: the tapped button is gone then. */
export function useSendingFocus(busy: boolean): { current: HTMLParagraphElement | null } {
  const region = useRef<HTMLParagraphElement | null>(null)
  useEffect(() => { if (busy) region.current?.focus() }, [busy])
  return region
}
