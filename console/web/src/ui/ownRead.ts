// The person's own signed settings read back from the bus (#1595, RT-6.52 step 1f): asked of the console's server,
// judged here (trust/ownSettings.ts), and kept in this browser where they are newer than its own copy, so every part
// of the page works from one copy and an older record never takes its place again.
import { useCallback, useEffect, useRef, useState } from "react"
import type { ConsoleApi, KeysView, TrustOwn } from "../api/types"
import { loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { loadFollows, saveFollow, type SavedFollow } from "../trust/followStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { checkSigner, parseEnvelope } from "../trust/envelope"
import { ownSettings, type Delivered, type FollowRecord, type Found, type OwnSettings } from "../trust/ownSettings"
import {
  APPROVAL_HOMES_MAX, APPROVAL_LEVELS, FOREIGN_LEVELS, LIFE, normalAnchor, SignedObjectError, TERM_MAX, unb64u, type ApprovalLevel, type ForeignLevel,
} from "../trust/signedobj"
import { keyState } from "../trust/unsigned"
import { held, type Delivery } from "./approvalsSign"
import { NUMBER_AHEAD_SEC } from "./approvalsState"
import { READING, sideAfter, UNREAD, type Side } from "./standing"
import { loadKey, nowSec } from "./TrustParts"

/** What was read of the two whole settings. The follows are only kept. */
export interface OwnRead { approvals: Side; requests: Side }
export const ALL_READING: OwnRead = { approvals: READING, requests: READING }
export const ALL_UNREAD: OwnRead = { approvals: UNREAD, requests: UNREAD }

type Whole = Found<{ iat: number }>

/** A found record is kept, so a copy below its number says it could not be; one in doubt has no copy at all, not even
 * one of the same number. */
function sideOf(found: Whole, got: TrustOwn): Side {
  const from = (places: readonly number[]): string[] => places.map((at) => got.records[at].envelope)
  if ("record" in found) return { state: "read", above: found.record.iat, full: false, from: from([found.at]) }
  if (found.state === "doubt") return { state: "read", above: found.iat + 1, full: false, from: from(found.among ?? []) }
  return { state: "read", above: 0, full: found.state === "unknown" }
}

type Numbered = { at: number; iat: number }

/** The same where one of `others`, which the page cannot show, is newer. */
function raised(side: Side, others: readonly Numbered[], got: TrustOwn): Side {
  const above = Math.max(0, ...others.map((o) => o.iat))
  if (above <= side.above) return side
  return { ...side, above, from: others.filter((o) => o.iat === above).map((o) => got.records[o.at].envelope) }
}

type WholeKind = "chat-approvals" | "foreign-requests"

/** The records of a kind that a key of the person's signed which they removed since. A host that saw one remembers its
 * number, so no older record holds there (`approvallevel._unlike`), and none is shown here. Nothing but the key's id
 * tells that it was theirs: one numbered after the removal, or further ahead than a stated number may be, is not. So
 * the next signature is always above them. */
const endedByRemoval = (own: OwnSettings, kind: WholeKind): Numbered[] => own.refused.flatMap(({ at, iat, gone, kind: of }) =>
  of === kind && iat !== null && gone !== undefined && iat <= Math.min(gone, nowSec()) + NUMBER_AHEAD_SEC ? [{ at, iat }] : [])

/** The highest number of the refused records of a kind, where none of it counts; nothing where none came. */
function refusedOf(own: OwnSettings, kind: WholeKind, found: Whole): { refused?: number } {
  const iats = own.refused.filter((r) => r.kind === kind).map((r) => r.iat ?? 0)
  return iats.length === 0 || "record" in found || found.state === "doubt" ? {} : { refused: Math.max(...iats) }
}

type Copy = { envelope: string; unsigned?: true } | null

/** Whether the kept copy still verifies against the key list, by its own envelope; one without a signature has none
 * to check (RT-6.64). Throws where the list cannot tell. */
async function lostOf(copy: Copy, anchor: string, keys: KeysView): Promise<{ lost?: string }> {
  if (copy === null || copy.unsigned) return {}
  try {
    await checkSigner(parseEnvelope(new TextEncoder().encode(copy.envelope)), anchor, keys)
    return {}
  } catch (e) {
    if (e instanceof SignedObjectError) return { lost: copy.envelope }
    throw e
  }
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

/** Whether a found record takes the copy's place: only a newer one, also where the copy no longer verifies, and none
 * that something newer stands above (`side`). */
const newer = (r: { iat: number }, last: { iat: number } | null, side: Side): boolean =>
  r.iat > (last?.iat ?? 0) && r.iat >= side.above

/** Keeps the approvals found where they are newer than the copy here. One with a level this release does not know is
 * not kept: the page cannot show it. */
function keepApprovals(anchor: string, records: Delivered[], found: OwnSettings["approvals"], side: Side): void {
  if (!("record" in found)) return
  const { record: r, at } = found, last = loadApprovals(anchor)
  if (!newer(r, last, side) || !levels(APPROVAL_LEVELS, r) || r.homes.length > APPROVAL_HOMES_MAX) return
  saveApprovals(anchor, {
    default: r.default as ApprovalLevel, homes: r.homes as SavedApprovals["homes"], until: r.until,
    ...delivery(records, at, last, r.iat, LIFE["chat-approvals"]),
  })
}

/** The same for the foreign requests. The record does not say which homes have a level of their own: one that differs
 * from the default, or that stands there for nobody, has. */
function keepRequests(anchor: string, records: Delivered[], found: OwnSettings["requests"], side: Side): void {
  if (!("record" in found)) return
  const { record: r, at } = found, last = loadForeign(anchor)
  if (!newer(r, last, side) || !levels(FOREIGN_LEVELS, r)) return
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

/** Judges a complete answer, and the copies kept here, and keeps what is newer. While the person never had a passkey a
 * setting without a signature holds (RT-6.64): one sent in another browser is not shown, but it is not "nothing set"
 * either. Throws where a record cannot be judged: nothing is known then. */
async function judged(api: ConsoleApi, anchor: string, got: TrustOwn): Promise<OwnRead> {
  // before the list is asked for: a copy signed meanwhile may be by a key that this list does not hold yet
  const copies = { approvals: loadApprovals(anchor), requests: loadForeign(anchor) }
  const keys = await api.keysList()
  const records = got.records.map((r) => ({ home: r.home, raw: unb64u(r.envelope) }))
  const own = await ownSettings(records, anchor, keys, nowSec())
  const [a, r] = [await lostOf(copies.approvals, anchor, keys), await lostOf(copies.requests, anchor, keys)]
  // one without a signature holds only while there never was a passkey
  const bare = keyState(keys, loadKey(anchor)?.cred ?? null) === "never" ? own.unsigned.filter((u) => u.kind === "foreign-requests") : []
  const approvals = raised(sideOf(own.approvals, got), endedByRemoval(own, "chat-approvals"), got)
  const requests = raised(sideOf(own.requests, got), [...bare, ...endedByRemoval(own, "foreign-requests")], got)
  keepApprovals(anchor, records, own.approvals, approvals)
  keepRequests(anchor, records, own.requests, requests)
  keepFollows(anchor, own.follow)
  return {
    approvals: { ...approvals, ...a, ...refusedOf(own, "chat-approvals", own.approvals) },
    requests: { ...requests, ...r, ...refusedOf(own, "foreign-requests", own.requests) },
  }
}

/** What each person's readings gave so far, for the page's life: `api` lives as long as the page. */
const known = new WeakMap<ConsoleApi, Map<string, OwnRead>>()

function remember(api: ConsoleApi, anchor: string, got: OwnRead, came: ReadonlySet<string>): OwnRead {
  const people = known.get(api) ?? new Map<string, OwnRead>()
  known.set(api, people)
  const was = people.get(anchor) ?? ALL_READING
  const next = {
    approvals: sideAfter(was.approvals, got.approvals, came), requests: sideAfter(was.requests, got.requests, came),
  }
  people.set(anchor, next)
  return next
}

/** One reading, with what the earlier ones of this person gave. Whatever fails, in the server's answer or here, is
 * "could not be read", never "not set". */
export async function readOwn(api: ConsoleApi, anchor: string): Promise<OwnRead> {
  return (await looked(api, anchor)).read
}

/** The same; `reads`: the server still reads. */
async function looked(api: ConsoleApi, anchor: string): Promise<{ read: OwnRead; reads: boolean }> {
  let got = ALL_UNREAD, came: string[] = []
  try {
    const answer = await api.trustOwn()
    if (answer?.state === "reading") got = ALL_READING
    else if (answer?.state === "complete") {
      got = await judged(api, anchor, answer)
      came = answer.records.map((r) => r.envelope)
    }
  } catch { got = ALL_UNREAD }
  return { read: remember(api, anchor, got, new Set(came)), reads: got === ALL_READING }
}

const EVERY_MS = 30_000    // as the person's agents
const READING_MS = 2_000   // while the server still reads

/** Reads now, every 30 s, and quicker while the server reads, until the returned function is called; an answer that
 * comes after that is not shown. */
export function pollOwn(api: ConsoleApi, anchor: string, show: (read: OwnRead) => void): () => void {
  let gone = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const look = async (): Promise<void> => {
    const { read, reads } = await looked(api, anchor)
    if (gone) return
    show(read)
    timer = setTimeout(() => { void look() }, reads ? READING_MS : EVERY_MS)
  }
  void look()
  return () => { gone = true; clearTimeout(timer) }
}

export const LATER_TEXT = "Try again in 15 minutes."

/** The page's reading. What was read once stays while the server reads anew. `turn` counts the readings, so the copies
 * in this browser are looked at again. `keys`: what the page knows of the key list; a change of it judges the records
 * anew. The page is another one for another person (`Homes`). */
export function useOwnRead(api: ConsoleApi, anchor: string, keys: unknown) {
  const [read, setRead] = useState<OwnRead>(ALL_READING)
  const [turn, setTurn] = useState(0)
  const [asked, setAsked] = useState(0)
  const [later, setLater] = useState(false)
  const trying = useRef(false)

  useEffect(() => anchor === "" ? undefined : pollOwn(api, anchor, (got) => {
    setRead(got)
    setTurn((n) => n + 1)
  }), [api, anchor, keys, asked])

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
