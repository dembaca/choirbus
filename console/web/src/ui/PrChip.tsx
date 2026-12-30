import { ExternalLink } from "lucide-react"
import type { AgentCard } from "../api/types"

// The server builds the link (#201); nothing else is ever followed.
const PR_URL = /^https:\/\/github\.com\/[A-Za-z0-9-]+\/(?!\.\.?\/)[A-Za-z0-9._-]+\/pull\/[0-9]+$/

/** A card's pull request: a link to it, or its number as text when its repository is not known. */
export function PrChip({ pr }: { pr: NonNullable<AgentCard["pr"]> }) {
  if (pr.url === null || !PR_URL.test(pr.url)) return <span className="chip chip--pr">#{pr.number}</span>
  return (
    <a className="chip chip--pr" href={pr.url} target="_blank" rel="noopener noreferrer"
      onClick={(e) => { e.stopPropagation() }}>
      #{pr.number} <ExternalLink size={11} aria-hidden="true" />
    </a>
  )
}
