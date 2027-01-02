import { useEffect, useRef, useState } from "react"
import type { ConsoleApi, MyAgent, MyAgents } from "../api/types"

/** Her own agents and the trust state of her login (#1812), read again with every heartbeat of theirs
 * (30 s): they feed the counts in the rows of other people's homes (RT-6.54 step 8), the levels of signed
 * approvals in the rows and the homes a signed record must reach, and they gate the Save buttons of a
 * home's own settings (#1812). `agents` undefined until read, null where the login service has no such
 * route (an older one); `trust` absent where the console server predates it or does not know yet. `at`:
 * when the answer came, in the browser's milliseconds — a read that fails leaves the last answer standing,
 * so `left` is counted down from then (`maySave`). Where the page cannot know, no count, no banner and no
 * gate. */
export interface Mine {
  agents: MyAgent[] | null | undefined
  trust?: MyAgents["trust"]
  at?: number
}

/** An answer of `GET /v1/my-agents` as the page keeps it. */
export const mineOf = (got: MyAgents | null): Mine => got === null ? { agents: null }
  : { agents: got.agents, ...(got.trust ? { trust: got.trust } : {}), at: Date.now() }

export function useMyAgents(api: ConsoleApi, on: boolean): Mine {
  const [mine, setMine] = useState<Mine>({ agents: undefined })
  // each read has its number: an answer that took longer than the next read never replaces a newer one
  const asked = useRef(0), shown = useRef(0)
  useEffect(() => {
    if (!on) return
    const read = (): void => {
      const n = ++asked.current
      api.myAgents().then((got) => {
        if (n < shown.current) return
        shown.current = n
        setMine(mineOf(got))
      }).catch(() => {}) // the last answer stands, its window counted down from `at`
    }
    read()
    const timer = setInterval(read, 30_000)
    return () => { clearInterval(timer) }
  }, [on, api])
  return mine
}

/** Whether one of her own agents runs in `home` (#1812): undefined while the page cannot know — the
 * list is not read, the login service has no such route (an older one), or the list is older than 15
 * minutes (`listOld`). */
export function agentIn(mine: Mine, home: string, now = Date.now()): boolean | undefined {
  return agentsKnown(mine, now) ? mine.agents?.some((a) => a.home === home) : undefined
}

/** Whether the list says where her agents run: it was read and is not too old. */
export const agentsKnown = (mine: Mine, now = Date.now()): boolean => mine.agents != null && !listOld(mine, now)

/** How long a list of her agents says anything once it came: an agent's credential holds that long, so past
 * it every row may be gone and others may have come. */
export const LIST_HOLDS_MS = 15 * 60_000

/** The answer is older than that (the reads failed since): the page knows nothing of her agents any more,
 * neither that one runs in a home nor that none does. */
const listOld = (mine: Mine, now: number): boolean => mine.at !== undefined && now - mine.at > LIST_HOLDS_MS

/** Why a gated "Save" or "Sign" is off (#1812), as the button's tooltip. */
export const NO_RIGHT_TIP = "No agent of yours runs here, or your login's write of this home has not renewed yet."
const noRightIn = (homes: readonly string[]): string =>
  `No agent of yours runs in ${homes.join(", ")}, or your login's write there has not renewed yet.`
export const NO_AGENT_TIP = "No agent of yours runs in any home, or your login's write of them has not renewed yet."

/** What a button the trust right gates carries (#1812): off, with the reason as its tooltip; else `tip`. */
export const gated = (off: boolean, busy: boolean, tip?: string): { disabled: boolean; title: string | undefined } =>
  ({ disabled: busy || off, title: off ? NO_RIGHT_TIP : tip })

/** Why the "Sign" of the signed settings stays off (#1812), as its tooltip; null: it may go. `changed`: the
 * homes whose own setting is picked anew, wherever the button stands — in the home's row or, once that is
 * closed, in the box: one of them that may not be saved would be passed over silently. And the record
 * reaches the homes of her own agents and those where it waits for one (#1902, `mayWait`), so with none of
 * them writable — none at all too — nothing could be written. Off only where the list is really read and
 * the server says the trust state. */
export function signGate(mine: Mine, changed: readonly string[], now = Date.now()): string | null {
  if (mine.agents == null || mine.trust === undefined || listOld(mine, now)) return null
  const off = changed.filter((h) => mayWait(mine, h, now) === false)
  if (off.length > 0) return noRightIn(off)
  if (mine.trust.waits_known === false) return null // a home without an agent may take it: nothing says "nowhere"
  const homes = [...new Set([...mine.agents.map((a) => a.home), ...(mine.trust.waits ?? [])])]
  return homes.every((h) => mayWait(mine, h, now) === false) ? NO_AGENT_TIP : null
}

/** Whether the home's settings that need the trust right may be saved now (#1812): false where no agent
 * of hers runs there, or the session's credential may not write the home yet; true where it may, and
 * where the login's ten-minute window is over — the login pop-up fetches a fresh credential at the
 * click. Undefined where the page cannot know — the list not read, a console server without the
 * trust state, or an answer whose window ran out since it came (`at`: the reads may have failed since,
 * and what it said of the credential is old) — then nothing is gated, as before 0.134.0. A gate only
 * keeps a click from a publish the credential could not make anyway. */
export function maySave(mine: Mine, home: string, now = Date.now()): boolean | undefined {
  if (mine.agents == null || mine.trust === undefined || listOld(mine, now)) return undefined
  if (agentIn(mine, home, now) !== true) return false
  if (mine.trust.left <= 0) return true
  if (mine.trust.left - (now - (mine.at ?? now)) / 1000 <= 0) return undefined
  return mine.trust.covered.includes(home)
}

/** Whether the login service gives her login the trust right in `home` though no agent of hers runs there
 * (#1902): an open home she owns or belongs to, from 0.134.0. False with an older login service, which names
 * none; undefined where the page cannot know (as `maySave`), and where the console says that it does not know
 * the login service's list (`waits_known`). */
export function waitsIn(mine: Mine, home: string, now = Date.now()): boolean | undefined {
  if (mine.agents == null || mine.trust === undefined || listOld(mine, now)) return undefined
  if (mine.trust.waits_known === false) return undefined
  return (mine.trust.waits ?? []).includes(home)
}

/** Whether a record of a whole setting may get into `home`, as far as the page knows: not where no agent of hers
 * runs and the login may not write without one. A home without an agent where the login's right is not known (the
 * trust state not read, or the console without the login service's list) may take it: nothing says that the
 * publish is refused, so it is sent there and a refusal counts. The dialog before a passkey is removed applies it to
 * every home (`removal.mustTake`); the Save and "Send again" only to a home known to have no agent of hers
 * (`homeSettings`): while the agent list is not read, or older than `LIST_HOLDS_MS`, they pass a refusal in such a
 * home over, as with a login service that has no such list. */
export const mayTake = (mine: Mine, home: string, now = Date.now()): boolean =>
  agentIn(mine, home, now) !== false || waitsIn(mine, home, now) !== false

/** `maySave` for the two signed settings that wait in a home for an agent of hers, signed approvals and
 * foreign requests (#1902): the login's right decides, not the agent. False only where neither an agent of
 * hers runs nor the login service gives the right without one (`waitsIn`), or the session's credential may
 * not write the home yet; undefined too where no agent of hers runs and the console does not know whether the
 * login service gives the right without one. Every other setting of a home keeps `maySave`. */
export function mayWait(mine: Mine, home: string, now = Date.now()): boolean | undefined {
  const waits = waitsIn(mine, home, now)
  if (waits === undefined && agentIn(mine, home, now) === false) return undefined
  if (waits !== true) return maySave(mine, home, now)
  if (mine.trust === undefined || mine.trust.left <= 0) return true
  if (mine.trust.left - (now - (mine.at ?? now)) / 1000 <= 0) return undefined
  return mine.trust.covered.includes(home)
}
