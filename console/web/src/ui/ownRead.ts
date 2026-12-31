// The person's own signed settings read back from the bus (#1595, RT-6.52 step 1f): asked of the console's server,
// judged here (trust/ownSettings.ts), and kept in this browser where they are newer than its own copy, so every part
// of the page works from one copy and an older record never takes its place again.
import { useCallback, useEffect, useRef, useState } from "react"
import { SignedOutError } from "../api/http"
import type { ConsoleApi, KeysView, TrustOwn } from "../api/types"
import { loadApprovals, saveApprovals, type SavedApprovals } from "../trust/approvalsStore"
import { followNumber, loadFollows, saveFollow, type SavedFollow } from "../trust/followStore"
import { loadForeign, saveForeign, type SavedForeign } from "../trust/foreignStore"
import { checkSigner, listUsable, parseEnvelope } from "../trust/envelope"
import { ownSettings, patternsOf, requestsAt, type ApprovalsRecord, type Delivered, type FollowRecord, type Found, type HomeKind, type OwnPatterns, type OwnSettings, type RequestsRecord } from "../trust/ownSettings"
import {
  APPROVAL_HOMES_MAX, APPROVAL_LEVELS, b64u, FOREIGN_LEVELS, LIFE, normalAnchor, SignedObjectError, TERM_MAX, unb64u, type ApprovalLevel, type ForeignLevel,
} from "../trust/signedobj"
import { keyState } from "../trust/unsigned"
import { held, type Delivery } from "./approvalsSign"
import { NUMBER_AHEAD_SEC } from "./approvalsState"
import { READING, sideAfter, UNREAD, type Side } from "./standing"
import { loadKey, nowSec } from "./TrustParts"

/** The homes whose newest record is by a key the person removed since, each with its number: nothing holds there. */
export type LostHomes = ReadonlyMap<string, number>

/** What was read of the two whole settings. The follows are only kept; `lost`: of the follows, the patterns and the mandates;
 * no `patterns`: not read; `patternsAt`: when this browser read them (s, `remember`). */
export interface OwnRead { approvals: Side; requests: Side; lost?: Record<HomeKind, LostHomes>; patterns?: OwnPatterns; patternsAt?: number }
export const ALL_READING: OwnRead = { approvals: READING, requests: READING }
export const ALL_UNREAD: OwnRead = { approvals: UNREAD, requests: UNREAD }

type Whole = Found<{ iat: number }>

/** A found record is kept, so a copy below its number says it could not be; one in doubt has no copy at all, not even
 * one of the same number. Only a record of the future that is the kept `copy` itself is no doubt here: this browser
 * signed or judged it before, above a number ahead of its own clock. */
function sideOf(found: Whole, got: TrustOwn, copy: Copy): Side {
  const from = (places: readonly number[]): string[] => places.map((at) => got.records[at].envelope)
  if ("record" in found) return { state: "read", above: found.record.iat, full: false, from: from([found.at]) }
  if (found.state === "doubt") {
    const came = from(found.among ?? []), kept = copy === null ? "" : b64u(new TextEncoder().encode(copy.envelope))
    const itself = found.why === "future" && came.every((e) => e === kept)
    return { state: "read", above: found.iat + (itself ? 0 : 1), full: false, from: came }
  }
  return { state: "read", above: 0, full: found.state === "unknown" }
}

type Copy = { envelope: string; unsigned?: true } | null
const signed = (copy: Copy): copy is NonNullable<Copy> => copy !== null && !copy.unsigned

type Numbered = { at: number; iat: number }

export const highest = (of: readonly Numbered[]): number => Math.max(0, ...of.map((o) => o.iat))

/** The same where one of `others`, which the page cannot show, is newer. */
function raised(side: Side, others: readonly Numbered[], got: TrustOwn): Side {
  const above = highest(others)
  if (above <= side.above) return side
  return { ...side, above, from: others.filter((o) => o.iat === above).map((o) => got.records[o.at].envelope) }
}

export type WholeKind = "chat-approvals" | "foreign-requests"

/** The records of a kind that a key of the person's signed which they removed since. A host that saw one remembers its
 * number, so no older record holds there (`approvallevel._unlike`), and none is shown here. Nothing but the key's id
 * tells that it was theirs: one numbered after the removal is not. The removal's time is the login service's, not this
 * browser's, whose clock may be slow; the next number goes above every such record (`Side.ended`). */
export const endedByRemoval = (own: OwnSettings, kind: WholeKind | HomeKind): (Numbered & { home: string })[] => own.refused.flatMap(({ at, home, iat, gone, kind: of }) =>
  of === kind && iat !== null && gone !== undefined && iat <= gone + NUMBER_AHEAD_SEC ? [{ at, home, iat }] : [])

/** The homes where such a record of a follow, a pattern or a mandate sets every older one aside. */
const lostHomes = (own: OwnSettings, kind: HomeKind): LostHomes => {
  const gone = endedByRemoval(own, kind)
  return new Map([...own[kind]].flatMap(([home, found]) =>
    found.state === "doubt" && highest(gone.filter((g) => g.home === home)) >= found.iat ? [[home, found.iat] as const] : []))
}

/** The highest number of the refused records of a kind, where none of it counts; nothing where none came. */
function refusedOf(own: OwnSettings, kind: WholeKind, found: Whole): { refused?: number } {
  const iats = own.refused.filter((r) => r.kind === kind).map((r) => r.iat ?? 0)
  return iats.length === 0 || "record" in found || found.state === "doubt" ? {} : { refused: Math.max(...iats) }
}


/** Whether the kept copy still verifies against the key list, by its own envelope; one without a signature has none
 * to check (RT-6.64). Its envelope where it does not, null where it counts, undefined where that cannot be told. */
async function lostOf(copy: Copy, anchor: string, keys: KeysView): Promise<Side["lost"]> {
  if (!signed(copy)) return null
  if (!listUsable(keys)) return undefined
  try {
    await checkSigner(parseEnvelope(new TextEncoder().encode(copy.envelope)), anchor, keys)
    return null
  } catch (e) { return e instanceof SignedObjectError ? copy.envelope : undefined }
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
  if (!newer(r, last, side)) return
  const copy = approvalsCopy(r, delivery(records, at, last, r.iat, LIFE["chat-approvals"]))
  if (copy !== null) saveApprovals(anchor, copy)
}

/** A record as this browser keeps it; null for one with a level this release does not know. */
export const approvalsCopy = (r: ApprovalsRecord, d: Omit<Delivery, "until">): SavedApprovals | null =>
  !levels(APPROVAL_LEVELS, r) || r.homes.length > APPROVAL_HOMES_MAX ? null
    : { default: r.default as ApprovalLevel, homes: r.homes as SavedApprovals["homes"], until: r.until, ...d }

/** The same for the foreign requests. The record does not say which homes have a level of their own: one that differs
 * from the default, or that stands there for nobody, has. */
function keepRequests(anchor: string, records: Delivered[], found: OwnSettings["requests"], side: Side): void {
  if (!("record" in found)) return
  const { record: r, at } = found, last = loadForeign(anchor)
  if (!newer(r, last, side)) return
  const copy = requestsCopy(r, delivery(records, at, last, r.iat, LIFE["foreign-requests"]))
  if (copy !== null) saveForeign(anchor, copy)
}

/** The same for the foreign requests. */
export function requestsCopy(r: RequestsRecord, d: Omit<Delivery, "until">): SavedForeign | null {
  if (!levels(FOREIGN_LEVELS, r)) return null
  const homes: SavedForeign["homes"] = r.homes.map((h) => ({ home: h.home, level: h.level as ForeignLevel, people: h.people.map(normalAnchor) }))
  return {
    default: r.default as ForeignLevel, homes, until: r.until,
    own: homes.filter((h) => h.level !== r.default || h.people.length === 0).map((h) => h.home), ...d,
  }
}

/** A follow as this browser keeps one; null for one that no page made, which the form could not show. */
export function followCopy(r: FollowRecord): SavedFollow | null {
  if (r.persons.length > 1) return null
  const any = r.owner === "any"
  return {
    on: any || r.persons.length > 0, whose: any ? "any" : "owner", sandboxed: r.sandboxed === "yes", repo: r.repo,
    hosts: r.hosts.join(", "), until: r.until, owner: r.persons[0] ?? "",
    ...(r.until - r.iat === TERM_MAX ? {} : { iat: r.iat }),
  }
}

function keepFollows(anchor: string, follow: OwnSettings["follow"]): void {
  const here = loadFollows(anchor)
  for (const [home, found] of follow) {
    const s = "record" in found ? followCopy(found.record) : null
    if (s !== null && followNumber(s) > followNumber(here[home])) saveFollow(anchor, home, s)
  }
}

interface Copies { approvals: Copy; requests: Copy }

const REMOVED_AHEAD_SEC = 86_400

/** A list with keys, or with removed ones, that does not say what they were made for judges nothing: it counts as not
 * read. So does a removal's time far in the future (RT-6.52 step 1f); a day leaves room for a slow clock here. */
export function listRead(keys: KeysView): void {
  if (!listUsable(keys) && keys.keys.length + keys.removed.length > 0) throw new Error("the list does not say what its keys were made for")
  if (keys.removed.some((k) => k.at > nowSec() + REMOVED_AHEAD_SEC)) throw new Error("a removal's time is far in the future")
}

/** Judges a complete answer against the key list and keeps what is newer than the copies here. While the person never had a passkey a
 * setting without a signature holds (RT-6.64): one sent in another browser is not shown, but it is not "nothing set"
 * either. Throws where a record cannot be judged: nothing is known then. */
async function judged(anchor: string, got: TrustOwn, keys: KeysView, copies: Copies): Promise<OwnRead> {
  listRead(keys)
  const records = got.records.map((r) => ({ home: r.home, raw: unb64u(r.envelope) }))
  const own = await ownSettings(records, anchor, keys, nowSec())
  // one without a signature holds only while there never was a passkey
  const bare = keyState(keys, loadKey(anchor)?.cred ?? null) === "never" ? own.unsigned.filter((u) => u.kind === "foreign-requests") : []
  const gone = { approvals: endedByRemoval(own, "chat-approvals"), requests: endedByRemoval(own, "foreign-requests") }
  const approvals = raised(sideOf(own.approvals, got, copies.approvals), gone.approvals, got)
  const requests = raised(sideOf(own.requests, got, copies.requests), [...bare, ...gone.requests], got)
  keepApprovals(anchor, records, own.approvals, approvals)
  keepRequests(anchor, records, own.requests, requests)
  keepFollows(anchor, own.follow)
  return {
    patterns: patternsOf(own),
    approvals: { ...approvals, ended: highest(gone.approvals), ...refusedOf(own, "chat-approvals", own.approvals) },
    requests: { ...requests, ended: highest(gone.requests), ...refusedOf(own, "foreign-requests", own.requests),
      nobody: records.some((r) => requestsAt(own, r.home)[0] === "nobody") },
    lost: { follow: lostHomes(own, "follow"), pattern: lostHomes(own, "pattern"), mandate: lostHomes(own, "mandate") },
  }
}

/** What each person's readings gave so far, for the page's life: `api` lives as long as the page. */
const known = new WeakMap<ConsoleApi, Map<string, { read: OwnRead; turn: number }>>()
let asked = 0

function remember(api: ConsoleApi, anchor: string, got: OwnRead, came: ReadonlySet<string>, turn: number): OwnRead {
  const people = known.get(api) ?? new Map<string, { read: OwnRead; turn: number }>()
  known.set(api, people)
  const kept = people.get(anchor)
  if (kept && kept.turn > turn) return kept.read // an older, slower answer replaces no newer one
  const was = kept?.read ?? ALL_READING
  const next = {
    approvals: sideAfter(was.approvals, got.approvals, came), requests: sideAfter(was.requests, got.requests, came),
    lost: got.lost ?? was.lost,
    patterns: got.approvals.state === "reading" ? was.patterns : got.patterns, // kept while it reads anew
    patternsAt: got.approvals.state === "reading" ? was.patternsAt : nowSec(),
  }
  people.set(anchor, { read: next, turn })
  for (const heard of hearing) heard()
  return next
}

const hearing = new Set<() => void>()

/** What the page's readings of this person gave so far (`remember`), drawn anew with each one; it asks for nothing
 * itself: undefined until the Manage page, or another view that reads, has read once. */
export function useKnownOwn(api: ConsoleApi, anchor: string): OwnRead | undefined {
  const [, setHeard] = useState(0)
  useEffect(() => {
    const heard = (): void => { setHeard((n) => n + 1) }
    hearing.add(heard)
    return () => { hearing.delete(heard) }
  }, [])
  return known.get(api)?.get(anchor)?.read
}

/** One reading, with what the earlier ones of this person gave. Whatever fails, in the server's answer or here, is
 * "could not be read", never "not set". */
export async function readOwn(api: ConsoleApi, anchor: string): Promise<OwnRead> {
  return (await looked(api, anchor)).read
}

/** The own `pattern` records of this very reading only (the switch's second read, RT-6.70 step 8): judged from a
 * complete answer to this call, undefined where the server still reads, the read failed or could not be judged,
 * never what an earlier reading gave. `keys`: the key list the caller read after the gesture, which judges it instead
 * of a list read anew (the switch reads it once, `PatternSwitch.afterGesture`). Throws SignedOutError where the
 * console session ended. */
export async function readOwnPatterns(api: ConsoleApi, anchor: string, keys?: KeysView | null): Promise<OwnPatterns | undefined> {
  const got = await looked(api, anchor, keys)
  if (got.signedOut) throw new SignedOutError()
  return got.fresh
}

/** The same; `reads`: the server still reads; `fresh`: this call's own patterns (`readOwnPatterns`); `signedOut`:
 * the console session ended; `given`: a key list read already. */
async function looked(api: ConsoleApi, anchor: string, given?: KeysView | null): Promise<{ read: OwnRead; reads: boolean; fresh?: OwnPatterns; signedOut: boolean }> {
  const turn = ++asked
  let signedOut = false
  const answer = await api.trustOwn().catch((e: unknown) => { signedOut = e instanceof SignedOutError; return null })
  // before the list is asked for: a copy signed meanwhile may be by a key that this list does not hold yet
  const copies = { approvals: loadApprovals(anchor), requests: loadForeign(anchor) }
  const wanted = answer?.state === "complete" || signed(copies.approvals) || signed(copies.requests)
  const keys = !wanted ? null : given !== undefined ? given : await api.keysList().catch(() => null)
  // whatever became of the records; without the list nothing is said of a copy
  const lost = keys && { approvals: await lostOf(copies.approvals, anchor, keys), requests: await lostOf(copies.requests, anchor, keys) }
  const { got, came } = await recordsOf(anchor, answer, keys, copies)
  const next = {
    approvals: { ...got.approvals, lost: lost?.approvals }, requests: { ...got.requests, lost: lost?.requests }, lost: got.lost,
    patterns: got.patterns,
  }
  return { read: remember(api, anchor, next, new Set(came), turn), reads: got === ALL_READING, fresh: got.patterns, signedOut }
}

/** What the server's answer says of the records; `came`: those that were judged. */
async function recordsOf(anchor: string, answer: TrustOwn | null, keys: KeysView | null, copies: Copies): Promise<{ got: OwnRead; came: string[] }> {
  if (answer?.state === "reading") return { got: ALL_READING, came: [] }
  if (answer?.state !== "complete" || keys === null) return { got: ALL_UNREAD, came: [] }
  try {
    return { got: await judged(anchor, answer, keys, copies), came: answer.records.map((r) => r.envelope) }
  } catch { return { got: ALL_UNREAD, came: [] } }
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
