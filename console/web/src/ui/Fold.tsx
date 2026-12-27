import type { ReactNode } from "react"
import "./promptDraw.css"

/** "Raw", closed at first: the original, a second look and never the only one, on a permission prompt and on an
 * ask's decision. `onToggle`: it moves what stands below. */
export function Fold({ children, onToggle }: { children: ReactNode; onToggle?: () => void }) {
  return (
    <details className="prompts__raw" onToggle={onToggle}>
      <summary>Raw</summary>
      {children}
    </details>
  )
}
