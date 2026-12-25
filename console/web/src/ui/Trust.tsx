import { type AgentCard, type ConsoleApi, type HomesAnswer, type KeysView, type Operator } from "../api/types"
import { approvalHomes } from "./approvalsSign"
import { useReading } from "./BusReading"
import { SignedApprovals } from "./SignedApprovals"
import type { Foreign } from "./useForeign"
import type { SettingsSigning } from "./useSettingsSigning"
import type { SignAll } from "./useSignAll"
import type { Approvals, Note } from "./useApprovals"
import { freshLogin, isNote, loginOld } from "./freshLogin"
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

/** Stops nobody from adding a key or signing, so it is a tooltip on "Your Passkeys". */
const UNREAD_TIP = `No agent of yours runs ${KEYS_FROM} or later yet`

/** Whether an operator is told that no agent of theirs reads the key list yet: not while the bus is not read
 * (RT-6.43 step 15), for then nobody knows. */
function useNoneReads(cards: AgentCard[] | undefined, homes: string[], me: Operator): boolean {
  const known = useReading() === "yes" && me.operator !== false
  return known && keysHomes(cards, homes, me.username).length === 0
}

/** A person's own keys (ADR-024 as amended by ADR-038, RT-6.55): "Your Passkeys", the login service's key list that
 * the hosts of the person's agents read. Shown to everyone with a home and a known anchor; an operator, who sees
 * the agent cards, is told in a tooltip when no agent of theirs runs a release that reads the list yet
 * (`useNoneReads`). */
export function TrustPanel({ api, me, cards, homes, onKeys, onMe }: {
  api: ConsoleApi; me: Operator; cards?: AgentCard[]; homes: string[]
  /** The key list as this panel read or changed it: what the box above signs with. */
  onKeys?: (view: KeysView) => void
  /** `/v1/me` as it answered after a fresh login in the pop-up. */
  onMe?: (me: Operator) => void
}) {
  // adding or removing a key needs a login of at most 10 minutes: an older one gets a fresh one first (#1594)
  const fresh = (force: boolean): Promise<Note | null> | null => !force && !loginOld(me) ? null
    : freshLogin(api, me, onMe, { force }).then((r) => (isNote(r) ? r : null))
  const anchor = me.anchor ?? ""
  const unread = useNoneReads(cards, homes, me)
  return (
    <>
      {anchor === "" && <p className="homes-note">Your login's anchor is not known yet: your keys wait for it.</p>}
      {anchor !== "" && <YourKeys api={api} anchor={anchor} fresh={fresh} {...(unread ? { tip: UNREAD_TIP } : {})} {...(onKeys ? { onView: onKeys } : {})} />}
    </>
  )
}

/** The homes the key panes offer: the person's own and those they belong to, never a retired one (as the
 * "Add agent" choices): no agent of a retired home runs any more. */
export function trustHomeNames(data: HomesAnswer): string[] {
  return approvalHomes(data)
}

/** The "Default Settings" box with "Your Passkeys" in it, in the Yours view (the canvas): for a person who owns a
 * home or belongs to one (their agents may run in either), also outside the operators group. */
export function TrustSection({ a, f, s, all, api, me, cards, data, inRow, notesInRow, onMe }: {
  a: Approvals; f: Foreign; s: SettingsSigning; all?: SignAll; api: ConsoleApi; me: Operator; cards?: AgentCard[]; data: HomesAnswer | null; inRow?: boolean
  notesInRow?: boolean; onMe?: (me: Operator) => void
}) {
  if (data === null) return null
  return <SignedApprovals a={a} f={f} s={s} all={all} api={api} me={me} cards={cards} data={data} inRow={inRow} notesInRow={notesInRow} onMe={onMe} />
}
