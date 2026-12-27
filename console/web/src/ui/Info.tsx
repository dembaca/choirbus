import type { ReactNode } from "react"
import { InfoIcon } from "./icons"
import "./Info.css"

/** A sentence that explains, kept off the page: an icon with the sentence in its tooltip and for a screen
 * reader. */
export function Info({ text, icon }: { text: string; icon?: ReactNode }) {
  return (
    <span className="info" title={text}>
      <span aria-hidden="true">{icon ?? <InfoIcon />}</span>
      <span className="sr-only">{text}</span>
    </span>
  )
}
