import type { PermissionPrompt } from "../api/types"
import { since } from "../clock"

// The permission prompts in the console, read only (RT-6.43, ADR-015's amendment "permission
// prompts in the console, read only"): the tool permission prompts the bridge relayed as a DM to
// the operator, for the operator's own agents. The page shows what the DM said, cut, and where to
// answer: in the DM or in the terminal. It answers nothing and approves nothing; a verdict through
// the console would be a new approval path for tool calls, which waits for signed answers. A
// prompt answered in the terminal may stay "open" here until the agent's turn ends.

/** The prompts still to count as asks: the open ones. */
export function openPrompts(prompts: readonly PermissionPrompt[]): PermissionPrompt[] {
  return prompts.filter((p) => p.state === "open")
}

const STATE_TEXT = { open: "open", answered: "answered", expired: "expired" } as const

/** The list under its heading on the Asks page; nothing when there is none. */
export function PermissionPrompts({ prompts, nowMs = Date.now() }: {
  prompts: readonly PermissionPrompt[]
  nowMs?: number
}) {
  if (prompts.length === 0) return null
  return (
    <section className="panel prompts" aria-label="Permission prompts">
      <ul className="asks__list">
        {prompts.map((p) => (
          <li key={`${p.agent}/${p.id}`} className="asks__item prompts__item">
            <div className="asks__row">
              <span className="asks__chip">
                <span className="chip chip--for-me" title="a tool permission prompt of your own agent">for you</span>
                <span className="chip" title="read only: answer in the DM or the terminal">permission</span>
              </span>
              <span className="asks__main">
                <span className="asks__need">{p.name || p.agent} asks to use a tool{p.home ? ` in ${p.home}` : ""}</span>
                <span className="asks__meta prompts__text">{p.text}</span>
                {p.cut && <span className="asks__meta small muted">cut: the whole text is in the DM</span>}
                <span className="asks__meta small muted">{p.where}</span>
              </span>
              <span className="asks__age num muted">{since(p.asked * 1000, nowMs)}</span>
              <span className="asks__state">
                <span className={p.state === "open" ? "chip" : "chip chip--muted"}>{STATE_TEXT[p.state]}</span>
              </span>
            </div>
          </li>
        ))}
      </ul>
    </section>
  )
}
