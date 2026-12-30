/** The role symbols of an agent (RT-6.70 step 11, #1643): the crown and the reviewer's eye, off (outline),
 * wanted (dim), active (lit) or ending (slow pulse), the reason in the tooltip. A click on the card's button is
 * the home owner's wish (`POST /v1/fleet/wish`); the coordinator carries it out or declines. */
import { useState } from "react"
import { AnswerRefused, type AgentCard, type ConsoleApi, type Operator, type RoleMark, type RoleName } from "../api/types"
import { loadPattern } from "../trust/patternStore"
import { patternNow, reviewersNow } from "./PatternSwitch"
import { CrownIcon, EyeIcon } from "./icons"
import { nowSec } from "./TrustParts"
import { roleTitle, wantOn, wishFailure } from "./roles"
import "./RoleMarks.css"

const ICONS = { crown: CrownIcon, reviewer: EyeIcon }
const LABEL: Record<RoleName, string> = { crown: "Coordinator", reviewer: "Reviewer" }

function Glyph({ role, mark, size = 13 }: { role: RoleName; mark: RoleMark | null; size?: number }) {
  const state = mark?.state ?? "off"
  const Icon = ICONS[role]
  return (
    <span className={`role-mark role-mark--${state}`}><Icon size={size} outline={state === "off"} /></span>
  )
}

/** The symbols beside a name: only a role that is wanted, held or ending, or that says why it is not. */
export function RowRoles({ card }: { card: AgentCard }) {
  return (
    <>
      {(["crown", "reviewer"] as const).map((role) => {
        const mark = card.roles?.[role]
        return mark ? (
          <span key={role} role="img" aria-label={roleTitle(role, mark)} title={roleTitle(role, mark)}>
            <Glyph role={role} mark={mark} />
          </span>
        ) : null
      })}
    </>
  )
}

/** Which buttons act on this card: the crown only while its home has a coordinator (or the crown is still ending),
 * the eye only while "Designated Reviewers" is Yes (or a role is still ending). */
export function rolesShown(card: AgentCard, cards: AgentCard[], anchor: string, now: number): RoleName[] {
  if (!card.roles?.mine) return []
  const saved = loadPattern(anchor, card.home.replace(/^~/, ""))
  const acts: Record<RoleName, boolean> = {
    crown: patternNow(saved, cards, card.home, now) === "coordinator",
    reviewer: reviewersNow(saved, cards, card.home, now) === true,
  }
  return (["crown", "reviewer"] as const).filter((role) => acts[role] || card.roles?.[role]?.state === "ending")
}

function RoleButton({ api, card, role, onSaid }: {
  api: ConsoleApi; card: AgentCard; role: RoleName; onSaid: (said: string) => void
}) {
  const [busy, setBusy] = useState(false)
  const mark = card.roles?.[role] ?? null
  const click = async (): Promise<void> => {
    setBusy(true)
    onSaid("")
    try {
      await api.wish({ home: card.home.replace(/^~/, ""), agent: card.name, role, want: wantOn(mark) ? "on" : "end" })
    } catch (e: unknown) {
      onSaid(wishFailure(e instanceof AnswerRefused ? e.state : ""))
    }
    setBusy(false)
  }
  return (
    <button type="button" className={`role-button role-button--${mark?.state ?? "off"}`} disabled={busy}
      aria-pressed={!wantOn(mark)} title={mark ? roleTitle(role, mark) : LABEL[role]} onClick={() => { void click() }}>
      <Glyph role={role} mark={mark} /> {LABEL[role]}
    </button>
  )
}

/** The roles in the detail's head: the reader's own card gets its buttons, another's the symbols. */
export function HeadRoles({ api, card, cards = [], me }: {
  api: ConsoleApi; card: AgentCard; cards?: AgentCard[]; me?: Operator | null
}) {
  if (card.roles?.mine) return <RoleButtons api={api} card={card} cards={cards} anchor={me?.anchor ?? ""} />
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
function RoleButtons({ api, card, cards, anchor }: {
  api: ConsoleApi; card: AgentCard; cards: AgentCard[]; anchor: string
}) {
  const [said, setSaid] = useState("")
  return (
    <>
      {rolesShown(card, cards, anchor, nowSec()).map((role) => (
        <RoleButton key={`${card.name}:${role}`} api={api} card={card} role={role} onSaid={setSaid} />
      ))}
      {said && <span className="role-said" role="status">{said}</span>}
    </>
  )
}
