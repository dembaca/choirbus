import { type AgentCard, type ConsoleApi, type HomesAnswer, type Operator } from "../api/types"
import { useNow } from "./TrustParts"
import { YourKeys } from "./YourKeys"
export { failureText } from "./TrustParts"
import "./Homes.css"

/** The first release whose hosts take signed approvals and read the key list record (RT-6.55). From 0.130.0
 * no host reads a key sent to its own carrier or set by a command at the host (ADR-038): the list is the only
 * way the page gives a host the person's keys. */
export const KEYS_FROM = "0.125.0"

/** `version` is at least `from` as x.y.z numbers; anything else (empty, a suffix) is not. */
export function versionAtLeast(version: string, from: string = KEYS_FROM): boolean {
  const a = /^(\d+)\.(\d+)\.(\d+)$/.exec(version), b = /^(\d+)\.(\d+)\.(\d+)$/.exec(from)
  if (a === null || b === null) return false
  for (let i = 1; i <= 3; i++) if (Number(a[i]) !== Number(b[i])) return Number(a[i]) > Number(b[i])
  return true
}

/** The homes (of `homes`) with an agent of the person's own on a host that reads the key list. */
export function keysHomes(cards: AgentCard[] | undefined, homes: string[], person: string): string[] {
  return homes.filter((h) => cards?.some((c) => c.home === h && c.for === person && versionAtLeast(c.version)) === true)
}

/** A person's own keys (ADR-024 as amended by ADR-038, RT-6.55): "Your keys", the login service's key list that
 * the hosts of the person's agents read. Shown to everyone with a home and a known anchor; an operator, who sees
 * the agent cards, is told when no agent of theirs runs a release that reads the list yet. */
export function TrustPanel({ api, me, cards, homes }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; homes: string[]
}) {
  const now = useNow()
  const stale = me.loginFreshUntil !== undefined && now >= me.loginFreshUntil
  const anchor = me.anchor ?? ""
  const unread = me.operator !== false && keysHomes(cards, homes, me.username).length === 0
  return (
    <>
      {stale && (
        <div className="notice" role="alert">
          <span>Sending needs a login of at most 10 minutes. {me.freshLogin && <a href={me.freshLogin}>Sign in again</a>}</span>
        </div>
      )}
      {anchor === "" && <p className="homes-note">Your login's anchor is not known yet: your keys wait for it.</p>}
      {anchor !== "" && <YourKeys api={api} anchor={anchor} {...(me.freshLogin ? { freshLogin: me.freshLogin } : {})} />}
      {anchor !== "" && unread && <p className="homes-note">No agent of yours runs {KEYS_FROM} or later yet: only hosts of that release read this list.</p>}
    </>
  )
}

/** The homes the key panes offer: the person's own and those they belong to, never a retired one (as the
 * "Add agent" choices): no agent of a retired home runs any more. */
export function trustHomeNames(data: HomesAnswer): string[] {
  const live = [...data.owned.filter((h) => !h.retired), ...(data.member ?? []).filter((h) => h.state !== "retired")]
  return [...new Set(live.map((h) => h.name))]
}

/** "Your keys" in the Yours view (the canvas): for a person who owns a home or belongs to one (their agents may
 * run in either), also outside the operators group. */
export function TrustSection({ api, me, cards, data }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; data: HomesAnswer | null
}) {
  if (data === null) return null
  const homes = trustHomeNames(data)
  if (homes.length === 0) return null // nothing of theirs to send for
  return <TrustPanel api={api} me={me} cards={cards} homes={homes} />
}
