import { BotIcon } from "./icons"

/** What an open home says where no agent of the person's own runs in it (#1812), an own home as one of
 * another person's: nothing that needs the trust right can be saved there until one does, and "Add agent"
 * next to it opens the drawer. Not for a halted or retired home: nothing runs there, as its state says. */
export function NoAgentHere({ home, onAddAgent }: { home: string; onAddAgent?: (home: string) => void }) {
  return (
    <div className="homes-noagent" role="note" aria-label={`No agent of yours in ${home}`}>
      <span className="homes-noagent__mark">No agent of yours here</span>
      {onAddAgent && (
        <button type="button" className="homes-primary" aria-label={`Add agent to ${home}`}
          onClick={() => { onAddAgent(home) }}><BotIcon />Add agent</button>
      )}
    </div>
  )
}
