// The card's real role button (RT-6.70 step 11, #1643): a click sends the wish, and no new one where the role does
// not act.
import { isValidElement, type ReactElement } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("react", async (orig) => (await import("./hookTestHelper")).hooksOver(await orig<object>()))

import type { AgentCard, ConsoleApi, RoleMark, RoleWish } from "../api/types"
import { forget, render } from "./hookTestHelper"
import { RoleButton } from "./RoleMarks"

type Props = { disabled?: boolean; onClick?: () => void }

function button(mark: RoleMark | null, acts: boolean, sent: RoleWish[]): Props {
  const api = { wish: async (w: RoleWish) => { sent.push(w); return Date.now() + 3_600_000 } } as unknown as ConsoleApi
  const card = { name: "b", home: "~alpha", roles: { mine: true, crown: null, reviewer: mark } } as unknown as AgentCard
  const el = render(() => RoleButton({ api, card, role: "reviewer", acts, onSaid: () => {} }))
  if (!isValidElement(el)) throw new Error("no button")
  return (el as ReactElement<Props>).props
}

const click = async (p: Props): Promise<void> => { p.onClick?.(); await new Promise((go) => { setTimeout(go, 0) }) }

describe("the role button", () => {
  beforeEach(() => { forget() })

  it("takes no new wish while the role does not act, but lets a sent one be taken back", () => {
    expect(button(null, false, []).disabled).toBe(true)
    expect(button({ state: "ending" }, false, []).disabled).toBe(true)
    expect(button({ state: "wanted" }, false, []).disabled).toBe(false)
  })

  it("forgets its wish once the card differs, so a role that ended is wished anew", async () => {
    const sent: RoleWish[] = []
    await click(button(null, true, sent))
    await click(button(null, true, sent))             // the card has not caught up: the sent wish shows
    button({ state: "active" }, true, sent)           // assigned
    await click(button(null, true, sent))             // reviewed, the role ended
    expect(sent.map((w) => w.want)).toEqual(["on", "end", "on"])
  })
})
