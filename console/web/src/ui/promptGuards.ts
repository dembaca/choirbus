// What keeps a click on a permission prompt from landing on something else than what was read (RT-6.43 step
// 15, #1380): the order of the rows, a lock after every change under the pointer, and the memory of what a
// prompt showed first.
import type { ConsoleApi, PermissionPrompt } from "../api/types"

/** Open prompts first, the oldest of them on top: a new one comes in below and moves nothing. */
export function ordered(prompts: readonly PermissionPrompt[]): PermissionPrompt[] {
  const open = (p: PermissionPrompt) => Number(p.state === "open")
  return [...prompts].sort((a, b) => open(b) - open(a) || a.asked - b.asked
    || `${a.agent}/${a.id}`.localeCompare(`${b.agent}/${b.id}`))
}

/** Everything of the list that can move a row or change what a button means. The age is not in it. */
export function signatureOf(rows: readonly PermissionPrompt[], ...more: (string | number | boolean)[]): string {
  return JSON.stringify([more, rows.map((p) => [p.agent, p.id, p.name, p.home, p.state, p.tool, p.allow, p.salt, p.call,
    p.description, p.text, p.cut, p.answerable, p.doubt, p.last, p.outcome])])
}

export const LOCK_MS = 1000

/** Locked for a second after every new signature, the first one too. */
export class ShiftLock {
  private signature: string | null = null
  private openAt = 0

  /** How long the buttons stay locked for this signature; 0: they are open. */
  left(signature: string, now: number): number {
    if (signature !== this.signature) {
      this.signature = signature
      this.openAt = now + LOCK_MS
    }
    return Math.max(0, this.openAt - now)
  }
}

/** Whether a row's own line came, went or changed since the last look: each moves what stands below it. */
export class LineWatch {
  private line = ""

  moved(said: { text: string; again: boolean } | null): boolean {
    const line = said === null ? "" : `${said.again} ${said.text}`
    const moved = line !== this.line
    this.line = line
    return moved
  }
}

export type Shown = Map<string, { first: string; changed: boolean }>

// kept beside the client, not in the component: a look at another page forgets nothing
const memory = new WeakMap<ConsoleApi, Shown>()

export function shownFor(api: ConsoleApi): Shown {
  const held = memory.get(api) ?? new Map<string, { first: string; changed: boolean }>()
  memory.set(api, held)
  return held
}

/** Whether an open prompt's text, tool or home is not what this agent and id showed first. Once changed, it
 * stays so: the terminal answers. */
export function changedSince(shown: Shown, p: PermissionPrompt): boolean {
  const key = `${p.agent}/${p.id}`
  const held = shown.get(key)
  if (p.state !== "open" || p.call === null) return held?.changed ?? false
  const now = JSON.stringify([p.salt, p.tool, p.home, p.call, p.description])
  if (held === undefined) {
    shown.set(key, { first: now, changed: false })
    return false
  }
  held.changed ||= held.first !== now
  return held.changed
}
