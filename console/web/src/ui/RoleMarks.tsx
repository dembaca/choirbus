/** The role symbols of an agent (RT-6.70 step 11, #1643): the crown and the reviewer's eye, off (outline),
 * wanted (outline, slow pulse: pending), active (filled) or ending (filled, slow pulse), the reason in the tooltip. A click on the card's button is
 * the home owner's wish (`POST /v1/fleet/wish`); the coordinator carries it out or declines. */
import { useEffect, useMemo, useState } from "react"
import { AnswerRefused, type AgentCard, type ConsoleApi, type Operator, type RoleMark, type RoleName } from "../api/types"
import type { OwnPatterns } from "../trust/ownSettings"
import { useKnownOwn, type LostHomes } from "./ownRead"
import { patternKept, patternNow, reviewersNow } from "./PatternSwitch"
import { CrownIcon, EyeIcon } from "./icons"
import { nowSec } from "./TrustParts"
import { agentName } from "./agents"
import { roleText, roleTitle, rowTitle, wantOn, wishFailure } from "./roles"
import "./RoleMarks.css"

const ICONS = { crown: CrownIcon, reviewer: EyeIcon }

function Glyph({ role, mark, size = 13 }: { role: RoleName; mark: RoleMark | null; size?: number }) {
  const state = mark?.state ?? "off"
  const Icon = ICONS[role]
  return (
    <span className={`role-mark role-mark--${state}`}><Icon size={size} outline={state === "off" || state === "wanted"} /></span>
  )
}

/** A wish this page sent, shown until its card says something new: `was` is the card's mark at the click. */
interface Sent { was: string; mark: RoleMark; at: number }
const sentWishes = new Map<string, Sent>()
const SENT_MS = 60_000 // a card follows within seconds; one not drawn meanwhile must not bring the wish back

export function remember(key: string, card: RoleMark | null, mark: RoleMark, now: number): void {
  sentWishes.set(key, { was: JSON.stringify(card), mark, at: now })
}

/** The mark this page sent, while the card's own is as it was at the click; once it differs, it is forgotten. */
export function sentFor(key: string, card: RoleMark | null, now: number): RoleMark | undefined {
  const sent = sentWishes.get(key)
  if (sent && (sent.was !== JSON.stringify(card) || now - sent.at >= SENT_MS)) sentWishes.delete(key)
  return sentWishes.get(key)?.mark
}

/** The mark a symbol shows at `now`: a wish just sent, and no "wanted" past its time. */
export function markNow(mark: RoleMark | null, sent: RoleMark | undefined, now: number): RoleMark | null {
  const shown = sent && (sent.until ?? 0) > now ? sent : mark
  if (shown?.state === "off" && !shown.why) return null
  if (shown?.state !== "wanted" || shown.until === undefined || shown.until > now) return shown
  return { state: "off", why: "expired" }
}

/** Draws anew once `until` (ms) has passed: no delivery says so. */
function useLapse(until: number | undefined): void {
  const [, setPassed] = useState(0)
  useEffect(() => {
    if (until === undefined || until <= Date.now()) return undefined
    const timer = setTimeout(() => { setPassed((n) => n + 1) }, until - Date.now() + 50)
    return () => { clearTimeout(timer) }
  }, [until])
}

function RowRole({ card, role }: { card: AgentCard; role: RoleName }) {
  const stated = card.roles?.[role] ?? null
  const mark = markNow(stated, sentFor(`${card.name}:${role}`, stated, Date.now()), Date.now())
  useLapse(mark?.until)
  return mark ? (
    <span role="img" aria-label={rowTitle(role, mark, card.home)} title={rowTitle(role, mark, card.home)}>
      <Glyph role={role} mark={mark} />
    </span>
  ) : null
}

/** The symbols beside a name: only a role that is wanted, held or ending, or that says why it is not. */
export function RowRoles({ card }: { card: AgentCard }) {
  return (
    <>
      <RowRole card={card} role="crown" />
      <RowRole card={card} role="reviewer" />
    </>
  )
}

/** What the home switches count beside the hosts (`PatternSwitch`, the Manage page's row): the homes whose pattern
 * went with its passkey (#1768), and the own records read back from the bus, read at `at` (s); none while nothing
 * was read. */
export interface SwitchRead { lost?: LostHomes; patterns?: OwnPatterns; at?: number }

/** How long a reading of the own records counts before the hosts' statements (s). Only the Manage page and the
 * foreign-ask view read anew; past this the hosts count again, so a reading no view renews does not outlive a
 * change made since. `lost` has no such limit: it compares numbers. */
export const READ_FRESH_SEC = 60

/** The records read back, while the reading is fresh at `now` (READ_FRESH_SEC); none after it, nor without a time. */
export const freshPatterns = (read: SwitchRead, now: number): OwnPatterns | undefined =>
  read.at !== undefined && now - read.at < READ_FRESH_SEC ? read.patterns : undefined

/** The same, as the page's readings of the signed-in person gave it so far (`useKnownOwn`). */
export function useSwitchRead(api: ConsoleApi, me: Operator | null | undefined): SwitchRead {
  const known = useKnownOwn(api, me?.anchor ?? "")
  return useMemo(() => ({ lost: known?.lost?.pattern, patterns: known?.patterns, at: known?.patternsAt }), [known])
}

/** Which roles can be wished in the card's home: the crown only while it has a coordinator, the reviewer only
 * while "Designated Reviewers" is Yes, as the home's switch counts them (`read`, while fresh at `now`). */
function rolesAct(card: AgentCard, cards: AgentCard[], anchor: string, now: number, read: SwitchRead): Record<RoleName, boolean> {
  const saved = patternKept(anchor, card.home.replace(/^~/, ""), read.lost)
  const patterns = freshPatterns(read, now)
  return {
    crown: patternNow(saved, cards, card.home, now, patterns) === "coordinator",
    reviewer: reviewersNow(saved, cards, card.home, now, patterns) === true,
  }
}

/** Which buttons stand on this card: a role that acts there, or one that is still worn. */
export function rolesShown(card: AgentCard, cards: AgentCard[], anchor: string, now: number, read: SwitchRead = {}): RoleName[] {
  if (!card.roles?.mine) return []
  const acts = rolesAct(card, cards, anchor, now, read)
  return (["crown", "reviewer"] as const).filter((role) => {
    const state = card.roles?.[role]?.state
    return acts[role] || state === "wanted" || state === "active" || state === "ending" // a sent wish can be taken back
  })
}

/** A crown still worn in a home without a coordinator is ending (RT-6.70 step 8), before any host says so. */
export function underSwitch(role: RoleName, card: AgentCard, acts: boolean): AgentCard {
  if (role !== "crown" || acts || card.roles?.crown?.state !== "active") return card
  return { ...card, roles: { ...card.roles, crown: { state: "ending", why: "no_coordinator" } } }
}

/** The cards as every view draws them, list and head alike (`underSwitch`). */
export function underSwitches(cards: AgentCard[], me: Operator | null | undefined, now: number,
  read: SwitchRead = {}): AgentCard[] {
  const anchor = me?.anchor ?? ""
  return cards.map((card) => card.roles?.crown?.state === "active"
    ? underSwitch("crown", card, rolesAct(card, cards, anchor, now, read).crown) : card)
}

/** What a click on the symbol makes of it until the card says: an end of a wish not yet held is just off. */
export function sentMark(want: "on" | "end", stated: RoleMark | null, until: number): RoleMark {
  if (want === "on") return { state: "wanted", until }
  return { state: stated?.state === "active" || stated?.state === "ending" ? "ending" : "off", until }
}

/** The shown name of the home's coordinator where another agent than the card's is one, for the tooltips: the
 * agent a wish on this card waits for. None in a home without a coordinator, whose crown takes no wish. */
export function holderFor(card: AgentCard, cards: AgentCard[], coordinated: boolean): string | undefined {
  const holder = coordinated ? cards.find((c) => c.crown && c.home === card.home && c.name !== card.name) : undefined
  return holder && agentName(holder).text
}

/** A role's button on an own card: its words say what a click makes or what the role does now (`roleText`),
 * `holder` the home's coordinator the tooltip names (`holderFor`). */
export function RoleButton({ api, card, role, acts, holder, onSaid }: {
  api: ConsoleApi; card: AgentCard; role: RoleName; acts: boolean; holder?: string; onSaid: (said: string) => void
}) {
  const [busy, setBusy] = useState(false)
  const key = `${card.name}:${role}`
  const stated = card.roles?.[role] ?? null
  const drawn = underSwitch(role, card, acts).roles?.[role] ?? null // a row draws the card's own, not this
  const mark = markNow(drawn, sentFor(key, stated, Date.now()), Date.now())
  useLapse(mark?.until)
  const click = async (): Promise<void> => {
    setBusy(true)
    onSaid("")
    try {
      const want = wantOn(mark) ? "on" : "end"
      const until = await api.wish({ home: card.home.replace(/^~/, ""), agent: card.name, role, want })
      remember(key, stated, sentMark(want, drawn, until), Date.now())
    } catch (e: unknown) {
      onSaid(wishFailure(e instanceof AnswerRefused ? e.state : ""))
    }
    setBusy(false)
  }
  const takes = acts || !wantOn(mark)
  const scene = { agent: agentName(card).text, home: card.home, holder, click: takes, plain: role === "crown" && !acts }
  return (
    <button type="button" className={`role-button role-button--${mark?.state ?? "off"}`} disabled={busy || !takes}
      title={roleTitle(role, mark, scene)} onClick={() => { void click() }}>
      <Glyph role={role} mark={mark} /> {roleText(role, mark)}
    </button>
  )
}

/** The roles in the detail's head: the reader's own card gets its buttons, another's the symbols. */
export function HeadRoles({ api, card, cards = [], me, read = {} }: {
  api: ConsoleApi; card: AgentCard; cards?: AgentCard[]; me?: Operator | null; read?: SwitchRead
}) {
  if (card.roles?.mine) return <RoleButtons api={api} card={card} cards={cards} anchor={me?.anchor ?? ""} read={read} />
  return (
    <>
      {card.roles?.reviewer && <RowRoles card={{ ...card, roles: { ...card.roles, crown: null } }} />}
      {card.crown && (
        <span className="pill pill--bus pill--plain detail__crown">
          <CrownIcon size={12} /> coordinator of {card.home}
        </span>
      )}
    </>
  )
}

/** The card's role buttons, one for each role that acts there. */
function RoleButtons({ api, card, cards, anchor, read }: {
  api: ConsoleApi; card: AgentCard; cards: AgentCard[]; anchor: string; read: SwitchRead
}) {
  const [said, setSaid] = useState({ agent: "", text: "" })
  const now = nowSec()
  const acts = rolesAct(card, cards, anchor, now, read)
  const holder = holderFor(card, cards, acts.crown)
  return (
    <>
      {rolesShown(card, cards, anchor, now, read).map((role) => (
        <RoleButton key={`${card.name}:${role}`} api={api} card={card} role={role} acts={acts[role]} holder={holder}
          onSaid={(text) => { setSaid({ agent: card.name, text }) }} />
      ))}
      {said.agent === card.name && said.text && <span className="role-said" role="status">{said.text}</span>}
    </>
  )
}
