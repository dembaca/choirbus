import type { Light } from "../live"

/** The light of an agent or a home (#1644): a ring, filled while lit. `none` keeps its place in a list. */
export function Led({ light }: { light: Light }) {
  if (light === "lit") return <span className="led led--lit" role="img" aria-label="activity just now" title="activity just now" />
  return <span className={light === "none" ? "led led--none" : "led"} aria-hidden="true" />
}
