import { createContext, useContext, useEffect, useState } from "react"
import type { Ask, ConsoleApi, MemberHome, Operator } from "../api/types"
import { loadFollows, type SavedFollow } from "./TrustFollow"

/** "Yes, and accept tasks from <owner> here" (RT-6.54 step 9): an ask of the person's own agent in a home of
 * another person, whose crown this browser signed no follow for, may be answered with yes and
 * lead on to that home's follow form. Two acts: the answer goes out as every yes does and counts
 * for this one ask; the follow is the record the form signs with the passkey, or nothing. */
export interface FollowOffer {
  home: string
  /** The owner's name as the page shows it. */
  owner: string
  /** Open the home's follow form on the Manage page. */
  go: () => void
}

/** What the Asks page knows for the offer: the homes of other people, their names, what this
 * browser signed, and the way to the form. */
export interface FollowOffers {
  member: readonly MemberHome[]
  names: Record<string, string>
  saved: Record<string, SavedFollow>
  /** The names of the person's own agents signed in now (`GET /v1/my-agents`). */
  mine: ReadonlySet<string>
  onFollow: (home: string) => void
}

/** Whether what this browser signed for the home is a follow in force for its owner now. */
export function followsNow(s: SavedFollow | undefined, ownerAnchor: string, now: number): boolean {
  return s !== undefined && s.on && now < s.until && (s.whose === "any" || s.owner === ownerAnchor)
}

/** The offer for one ask, or null: the ask is meant for the person and asked by one of her own
 * agents (the login service's list of them, never the ask's word), open, a yes or no (two
 * answers, the first is the yes), and its home is one of another person whose anchor the login
 * service names and whom this browser does not follow there. An ask of another person's agent
 * that she may answer gets none: a follow is about her own agents. The console cannot tell
 * whether the ask is about a request of that home's crown: the button's words say what it does. */
export function offerFor(ask: Ask, answers: readonly string[], all: FollowOffers | null, now: number): FollowOffer | null {
  if (all === null || ask.forMe !== true || ask.end !== "open" || answers.length !== 2) return null
  if (!all.mine.has(ask.by)) return null
  const home = all.member.find((m) => m.name === ask.home)
  if (home === undefined || home.state !== "active" || !home.owner_anchor) return null
  if (followsNow(all.saved[home.name], home.owner_anchor, now)) return null
  return { home: home.name, owner: all.names[home.owner] ?? "its owner", go: () => { all.onFollow(home.name) } }
}

export const FollowOffersContext = createContext<FollowOffers | null>(null)

export function useFollowOffer(ask: Ask, answers: readonly string[]): FollowOffer | null {
  return offerFor(ask, answers, useContext(FollowOffersContext), Math.floor(Date.now() / 1000))
}

/** The Asks page's read for the offers: the person's homes list and her own agents, once; none
 * while the Manage page is off, the anchor is not known, or either list does not come (an offer
 * is never an error). */
export function useFollowOffers(api: ConsoleApi, me: Operator | null, onFollow: ((home: string) => void) | undefined): FollowOffers | null {
  const anchor = me?.anchor ?? ""
  const on = me !== null && me.homes !== false && anchor !== "" && onFollow !== undefined
  const [got, setGot] = useState<{ member: MemberHome[]; names: Record<string, string>; mine: ReadonlySet<string> } | null>(null)
  useEffect(() => {
    if (!on) return
    let live = true
    Promise.all([api.homes(), api.myAgents()]).then(([h, agents]) => {
      if (live) setGot({ member: h.member ?? [], names: h.names, mine: new Set((agents ?? []).map((a) => a.name)) })
    }).catch(() => { /* no offer */ })
    return () => { live = false }
  }, [api, on])
  if (!on || got === null || got.member.length === 0) return null
  return { ...got, saved: loadFollows(anchor), onFollow }
}
