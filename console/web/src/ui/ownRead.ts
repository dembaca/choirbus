// The person's own signed settings read back from the bus (#1595, RT-6.52 step 1f): asked of the console's server,
// judged here (trust/ownSettings.ts), and kept in this browser where they are newer than its own copy, so every part
// of the page works from one copy and an older record never takes its place again.
import { useCallback, useEffect, useRef, useState } from "react"
import type { ConsoleApi, TrustOwn } from "../api/types"
import { loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { loadFollows, saveFollow, type SavedFollow } from "../trust/followStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { ownSettings, type Delivered, type FollowRecord, type Found, type OwnSettings } from "../trust/ownSettings"
import {
  APPROVAL_HOMES_MAX, APPROVAL_LEVELS, FOREIGN_LEVELS, LIFE, normalAnchor, TERM_MAX, unb64u, type ApprovalLevel, type ForeignLevel,
} from "../trust/signedobj"
import { keyState } from "../trust/unsigned"
import { held, type Delivery } from "./approvalsSign"
import { READING, UNREAD, type Side } from "./standing"
import { loadKey, nowSec } from "./TrustParts"

/** What was read of the two whole settings. The follows are only kept. */
export interface OwnRead { approvals: Side; requests: Side }
export const ALL_READING: OwnRead = { approvals: READING, requests: READING }
export const ALL_UNREAD: OwnRead = { approvals: UNREAD, requests: UNREAD }

type Whole = Found<{ iat: number }>

/** A found record is kept, so a copy below its number says it could not be; one in doubt has no copy at all, not even
 * one of the same number. */
function sideOf(found: Whole): Side {
  const above = "record" in found ? found.record.iat : found.state === "doubt" ? found.iat + 1 : 0
  return { state: "read", above, full: found.state === "unknown" }
}

/** What a kept copy says of its delivery: the homes whose subject has this very record, and of the homes that ran the
 * copy before, those that do not have it. */
function delivery(records: Delivered[], at: number, last: Delivery | null, iat: number, life: number): Omit<Delivery, "until"> {
  const envelope = new TextDecoder().decode(records[at].raw)
  const took = [...new Set(records.filter((r) => new TextDecoder().decode(r.raw) === envelope).map((r) => r.home))]
  const old = Object.fromEntries(Object.entries(held(last, nowSec())).filter(([home]) => !took.includes(home)))
  return { iat, envelope, exp: iat + life, took, old, failed: [] }
}

const levels = <L extends string>(known: readonly L[], r: { default: string; homes: { level: string }[] }): boolean =>
  [r.default, ...r.homes.map((h) => h.level)].every((l) => known.some((k) => k === l))

/** Keeps the approvals found where they are newer than the copy here. One with a level this release does not know is
 * not kept: the page cannot show it. */
function keepApprovals(anchor: string, records: Delivered[], found: OwnSettings["approvals"]): void {
  if (!("record" in found)) return
  const { record: r, at } = found, last = loadApprovals(anchor)
  if (r.iat <= (last?.iat ?? 0) || !levels(APPROVAL_LEVELS, r) || r.homes.length > APPROVAL_HOMES_MAX) return
  saveApprovals(anchor, {
    default: r.default as ApprovalLevel, homes: r.homes as SavedApprovals["homes"], until: r.until,
    ...delivery(records, at, last, r.iat, LIFE["chat-approvals"]),
  })
}

/** The same for the foreign requests. The record does not say which homes have a level of their own: one that differs
 * from the default, or that stands there for nobody, has. */
function keepRequests(anchor: string, records: Delivered[], found: OwnSettings["requests"]): void {
  if (!("record" in found)) return
  const { record: r, at } = found, last = loadForeign(anchor)
  if (r.iat <= (last?.iat ?? 0) || !levels(FOREIGN_LEVELS, r)) return
  const homes: SavedForeign["homes"] = r.homes.map((h) => ({ home: h.home, level: h.level as ForeignLevel, people: h.people.map(normalAnchor) }))
  saveForeign(anchor, {
    default: r.default as ForeignLevel, homes, until: r.until,
    own: homes.filter((h) => h.level !== r.default || h.people.length === 0).map((h) => h.home),
    ...delivery(records, at, last, r.iat, LIFE["foreign-requests"]),
  })
}

/** A follow as this browser keeps one; null for one that no page made, which the form could not show. */
function followOf(r: FollowRecord): SavedFollow | null {
  if (r.persons.length > 1 || r.until - r.iat !== TERM_MAX) return null
  const any = r.owner === "any"
  return {
    on: any || r.persons.length > 0, whose: any ? "any" : "owner", sandboxed: r.sandboxed === "yes", repo: r.repo,
    hosts: r.hosts.join(", "), until: r.until, owner: r.persons[0] ?? "",
  }
}

function keepFollows(anchor: string, follow: OwnSettings["follow"]): void {
  const here = loadFollows(anchor)
  for (const [home, found] of follow) {
    const s = "record" in found ? followOf(found.record) : null
    if (s !== null && s.until > (here[home]?.until ?? 0)) saveFollow(anchor, home, s)
  }
}

/** Judges a complete answer and keeps what is newer. While the person never had a passkey a setting without a
 * signature holds (RT-6.64): one sent in another browser is not shown, but it is not "nothing set" either. Throws
 * where a record cannot be judged: nothing is known then. */
async function judged(api: ConsoleApi, anchor: string, got: TrustOwn): Promise<OwnRead> {
  const keys = await api.keysList()
  const records = got.records.map((r) => ({ home: r.home, raw: unb64u(r.envelope) }))
  const own = await ownSettings(records, anchor, keys, nowSec())
  keepApprovals(anchor, records, own.approvals)
  keepRequests(anchor, records, own.requests)
  keepFollows(anchor, own.follow)
  const requests = sideOf(own.requests)
  const bare = keyState(keys, loadKey(anchor)?.cred ?? null) !== "never" ? []
    : own.unsigned.filter((u) => u.kind === "foreign-requests").map((u) => u.iat)
  return { approvals: sideOf(own.approvals), requests: { ...requests, above: Math.max(requests.above, ...bare) } }
}

/** One reading. Whatever fails, in the server's answer or here, is "could not be read", never "not set". */
export async function readOwn(api: ConsoleApi, anchor: string): Promise<OwnRead> {
  try {
    const got = await api.trustOwn()
    if (got?.state === "reading") return ALL_READING
    return got?.state === "complete" ? await judged(api, anchor, got) : ALL_UNREAD
  } catch { return ALL_UNREAD }
}

const EVERY_MS = 30_000    // as the person's agents
const READING_MS = 2_000   // while the server still reads

export const LATER_TEXT = "Try again in 15 minutes."

/** The page's reading: now, every 30 s, and quicker while the server reads. What was read once stays while the
 * server reads anew. `turn` counts the readings, so the copies in this browser are looked at again. `keys`: what the
 * page knows of the key list; a change of it judges the records anew. */
export function useOwnRead(api: ConsoleApi, anchor: string, keys: unknown) {
  const [read, setRead] = useState<OwnRead>(ALL_READING)
  const [turn, setTurn] = useState(0)
  const [asked, setAsked] = useState(0)
  const [later, setLater] = useState(false)
  const trying = useRef(false)

  useEffect(() => {
    if (anchor === "") return
    let gone = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const look = async (): Promise<void> => {
      const got = await readOwn(api, anchor)
      if (gone) return
      const reads = got.approvals.state === "reading"
      setRead((was) => (reads && was.approvals.state === "read" ? was : got))
      setTurn((n) => n + 1)
      timer = setTimeout(() => { void look() }, reads ? READING_MS : EVERY_MS)
    }
    void look()
    return () => { gone = true; clearTimeout(timer) }
  }, [api, anchor, keys, asked])

  const again = useCallback(async (): Promise<void> => {
    if (trying.current) return
    trying.current = true
    setLater(false)
    setRead(ALL_READING)
    const did = await api.trustOwnRetry().catch(() => "failed" as const)
    trying.current = false
    setLater(did === "later")
    setAsked((n) => n + 1)
  }, [api])
  return { read, turn, later, again: () => { void again() } }
}

/** What the two settings take of the page's reading. */
export interface Own { side: Side; turn: number; later: boolean; again: () => void }
