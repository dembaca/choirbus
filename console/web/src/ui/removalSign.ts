// Reading what a passkey signed, and signing it once more with another one before the first is removed (#1768,
// RT-6.55 step 5): every gesture first, the removal last, since a removed key never comes back.
import type { ConsoleApi, HomesAnswer, KeysView, PersonKey } from "../api/types"
import { alone } from "../trust/alone"
import { doubtedWithout } from "../trust/approvalKeys"
import { loadApprovals, saveApprovals } from "../trust/approvalsStore"
import { signedAgain } from "../trust/build"
import { saveFollow } from "../trust/followStore"
import { loadForeign, saveForeign } from "../trust/foreignStore"
import type { ApprovalsRecord, FollowRecord, MandateRecord, PatternRecord, RequestsRecord } from "../trust/ownSettings"
import { noteEnd, saveMandate } from "../trust/mandateStore"
import { NO_ANSWER_TEXT, within } from "../trust/limit"
import { savePattern } from "../trust/patternStore"
import { LIFE, unb64u, type Bytes } from "../trust/signedobj"
import { held, homesFor, NOWHERE, sendRecord, targetsFor, type Delivery, type Targets } from "./approvalsSign"
import { approvalsCopy, followCopy, requestsCopy } from "./ownRead"
import { endsMore, endStands, keptNumber, leftWithout, mustTake, planRemoval, reachesOther, type Again, type RemovalPlan, type Sent } from "./removal"
import { RunStopped, StaleLogin, stops, type SignItem } from "./signRun"
import { CHANGED_TEXT } from "./standing"
import { followSignerOf } from "./TrustFollow"
import { failureText, loadKey, nowSec, sender } from "./TrustParts"
import { mineOf, type Mine } from "./useMyAgents"

/** Beside a row whose setting could not be read again after its gesture. */
const UNREAD_TEXT = "Your settings could not be read"

/** How long one reading may take: `fetch` has no limit of its own, and a reading holds the other tabs up. */
export const READ_MS = 15_000

/** What the dialog knows. `gone`: the key is off the list already. `keys`: the key list, where that much was read. */
export type Reading =
  | { state: "gone" }
  | { state: "reading" | "unread"; keys: KeysView | null }
  | { state: "read"; plan: RemovalPlan; keys: KeysView; data: HomesAnswer; mine: Mine }

type Judged = Extract<Reading, { state: "read" }>
const limited = <T,>(job: Promise<T>): Promise<T> => within(READ_MS, job)

/** Reads the person's own records, keys, homes and agents. Whatever fails, "could not be read", never "nothing ends".
 * `sent`: what this dialog sent itself. */
export async function readRemoval(api: ConsoleApi, anchor: string, key: PersonKey, sent?: Sent): Promise<Reading> {
  const listed = limited(api.keysList()).catch(() => null)
  try {
    const [own, keys, data, mine] = await Promise.all([
      limited(api.trustOwn()), listed, limited(api.homes()), limited(api.myAgents()).then(mineOf)])
    if (keys === null) return { state: "unread", keys }
    if (!isListed(keys, key)) return { state: "gone" }
    if (own?.state !== "complete") return { state: own?.state === "reading" ? "reading" : "unread", keys }
    const records = own.records.map((r) => ({ home: r.home, raw: unb64u(r.envelope) }))
    const plan = await planRemoval({ anchor, key, keys, records, data, mine, now: nowSec(), ...(sent ? { sent } : {}) })
    return { state: "read", plan, keys, data, mine }
  } catch {
    const keys = await listed
    return keys !== null && !isListed(keys, key) ? { state: "gone" } : { state: "unread", keys }
  }
}

const isListed = (keys: KeysView, key: PersonKey): boolean => keys.keys.some((k) => k.credential_id === key.credential_id)
const isWhole = (kind: Again["kind"]): boolean => kind === "chat-approvals" || kind === "foreign-requests"

/** Of `from` the key this browser made, else the first. */
function choice(keys: KeysView, from: PersonKey[], anchor: string, here: string): { key: PersonKey; rp: string } | null {
  const { key, rp } = followSignerOf({ ...keys, keys: from }, loadKey(anchor)?.cred ?? null, here)
  const by = from.find((k) => k.credential_id === key)
  return by === undefined ? null : { key: by, rp }
}

/** The one other key that signs all of `signs`: with an approvals' setting among them one that counts for approvals,
 * the surest first, else any. */
export function otherKey(keys: KeysView, anchor: string, removed: PersonKey, signs: readonly Again[], here: string): { key: PersonKey; rp: string } | null {
  const { left, sure, able } = leftWithout(keys, removed)
  if (!signs.some((a) => isWhole(a.kind))) return choice(keys, left, anchor, here)
  return choice(keys, sure.length > 0 ? sure : able, anchor, here)
}

/** What the key list says of the time after the removal. `last`: no key is left. `lost`: none that counts for
 * approvals. `weak`: those that some hosts may not count. */
export interface Warned { last: boolean; lost: boolean; weak: PersonKey[] }

/** `last`: as the page's own list says it, where this reading has none. */
export function warnedOf(reading: Reading, key: PersonKey, anchor: string, last: boolean): Warned {
  if (reading.state === "gone" || reading.keys === null) return { last, lost: last, weak: [] }
  const { left, able } = leftWithout(reading.keys, key)
  return { last: left.length === 0, lost: able.length === 0, weak: doubtedWithout(reading.keys, key.credential_id) }
}

const isWorse = (now: Warned, shown: Warned): boolean => (now.last && !shown.last) || (now.lost && !shown.lost)
  || (!shown.lost && now.weak.some((k) => !shown.weak.some((w) => w.credential_id === k.credential_id)))

/** `key`: the one that goes. `sent`: the numbers of what a send was tried of, by the `Again`'s id. */
interface By {
  api: ConsoleApi; anchor: string; key: PersonKey; reading: Judged; signer: PersonKey; rp: string
  sent: Map<string, number>; still: () => boolean
}

/** Whether a setting's highest number is the shown record's, or that of its successor from here. */
const isKnown = ({ sent }: Pick<By, "sent">, a: Again, iat: number): boolean => iat <= a.record.iat || iat === sent.get(a.id)

/** Whether the signatures no longer hold what the dialog showed: something else ends, a setting is newer, another home
 * takes a record or takes none, or the key that signs does not count any more. */
function isOther({ anchor, key, reading, signer, sent }: Pick<By, "anchor" | "key" | "reading" | "signer" | "sent">, now: Judged): boolean {
  const { left, able } = leftWithout(now.keys, key), { signs } = reading.plan
  const counts = signs.some((a) => isWhole(a.kind)) ? able : left
  return !counts.some((k) => k.credential_id === signer.credential_id) || endsMore(now.plan, reading.plan) || reachesOther(now.plan, reading.plan)
    || isWorse(warnedOf(now, key, anchor, false), warnedOf(reading, key, anchor, false))
    || signs.some((a) => !isKnown({ sent }, a, now.plan.top.get(a.id) ?? 0))
}

/** What the dialog showed: its reading, and `last` of the page's own list. `signer`: the key that signed all of it. */
export interface Shown { reading: Reading; last: boolean; sent: Map<string, number>; signer: PersonKey | null }

/** Where the settings cannot be read right before the removal: that is no news only where the dialog says it already. */
const UNREAD_SHOWN = { unread: "go", reading: "unread", read: "changed", gone: "gone" } as const

/** Whether the key may go now, by the settings and the key list read right before: "go", it is "gone" already, or more
 * would end than the dialog said ("changed"). "unread": what was signed cannot be checked, or the dialog has not said
 * anything of the settings yet. */
export async function mayRemove(api: ConsoleApi, anchor: string, key: PersonKey, { reading, last, sent, signer }: Shown): Promise<"go" | "gone" | "changed" | "unread"> {
  const now = await readRemoval(api, anchor, key, sent)
  if (now.state === "gone") return "gone"
  if (signer !== null && now.state !== "read") return "unread"
  if (isWorse(warnedOf(now, key, anchor, last), warnedOf(reading, key, anchor, last))) return "changed"
  if (now.state !== "read") return UNREAD_SHOWN[reading.state]
  if (reading.state !== "read") return now.plan.parts.length > 0 ? "changed" : "go"
  const other = signer === null ? endsMore(now.plan, reading.plan) : isOther({ anchor, key, reading, signer, sent }, now)
  return other ? "changed" : "go"
}

/** A signed envelope on its way: what one gesture gave, sent again without another one where a home lacks it. */
interface Signed { raw: Bytes; iat: number; sent?: Delivery }

/** Keeps the whole setting in this browser as sent, where it could show it. */
function keepWhole({ anchor }: By, { kind, record }: Again, d: Delivery): void {
  if (kind === "chat-approvals") {
    const copy = approvalsCopy(record as unknown as ApprovalsRecord, d)
    if (copy !== null) saveApprovals(anchor, copy)
    return
  }
  const copy = requestsCopy(record as unknown as RequestsRecord, d), last = loadForeign(anchor)
  // which homes the person gave a level themselves only this browser's copy of the same setting says
  const own = last !== null && (last.iat === record.iat || last.envelope === d.envelope) ? last.own : undefined
  if (copy !== null) saveForeign(anchor, { ...copy, ...(own ? { own } : {}) })
}

const lastCopy = (anchor: string, kind: Again["kind"]): Delivery | null => kind === "chat-approvals" ? loadApprovals(anchor) : loadForeign(anchor)

/** To every home of the person's, as "Sign" on the page sends it. Throws while one with an agent of theirs lacks it, and
 * where no home took it: this browser keeps no copy then. */
async function sendWhole(by: By, a: Again, s: Signed, now: Judged): Promise<void> {
  const { anchor } = by, targets = targetsOfReading(now, anchor)
  const runs = Object.fromEntries(a.homes.map((h) => [h, a.record.until]))
  s.sent ??= {
    envelope: new TextDecoder().decode(s.raw), iat: s.iat, until: a.record.until, exp: s.iat + LIFE[a.kind], took: [], failed: [],
    old: { ...held(lastCopy(anchor, a.kind), nowSec()), ...runs },
  }
  const { took } = s.sent
  const got = await sendRecord({
    api: by.api, record: s.sent, homes: homesFor(targets, s.sent.old).filter((h) => !took.includes(h)), required: targets.required,
    keep: (d) => { s.sent = d; if (d.took.length > 0) keepWhole(by, a, d) },
  })
  if (got.login !== null || got.end === "login_stale") throw new StaleLogin()
  if (got.end === "no-answer" || got.end === "rate") throw new RunStopped(got.problem ?? NO_ANSWER_TEXT)
  if (got.problem !== null) throw new Error(got.problem)
  if (s.sent.took.length === 0) throw new Error(NOWHERE)
}

/** To the one home it names. Every refusal counts: without the record there the setting would end with the key. */
async function sendHome(by: By, a: Again, s: Signed): Promise<void> {
  const [home] = a.homes, { anchor } = by
  await sender(by.api)(home, s.raw)
  const record = { ...a.record, iat: s.iat }
  if (a.kind === "pattern") {
    // the record as it stands, signed anew: its `reviewers` (RT-6.70 step 8) too, here as on the bus
    const { pattern, reviewers } = record as unknown as PatternRecord
    savePattern(anchor, home, { pattern, iat: s.iat, until: record.until, ...(reviewers === "designated" ? { reviewers: true } : {}) })
    return
  }
  if (a.kind === "mandate") {
    const { coordinator, note } = record as unknown as MandateRecord
    saveMandate(anchor, home, { coordinator, note, iat: s.iat, until: record.until })
    // as `signMandate`; but an end tried in another tab during this sending is still to sign
    if (!endStands(anchor, home, s.iat, nowSec())) noteEnd(anchor, home, null)
    return
  }
  const copy = followCopy(record as unknown as FollowRecord)
  if (copy !== null) saveFollow(anchor, home, copy)
}

/** Reads everything anew, the homes and the agents too, between the gesture and the sending; throws where it is not what
 * the dialog showed, or cannot be read, which ends the run. */
async function mustStillHold(by: By): Promise<Judged> {
  const now = await readRemoval(by.api, by.anchor, by.key, by.sent)
  if (now.state === "gone" || (now.state === "read" && isOther(by, now))) throw new RunStopped(CHANGED_TEXT)
  if (now.state !== "read") throw new RunStopped(UNREAD_TEXT)
  return now
}

/** What a further gesture would only run into again ends the run: another tab that still sends, no answer, the
 * console's limit (#1910, `signRun.stops` — the same rule the dialog that signs all settings uses). */
const stopping = (e: unknown): unknown => stops(e) ? new RunStopped(failureText(e)) : e

/** The rows of the run: one gesture each, over the record as it is but for its number and the key. */
export function itemsOf(by: By): SignItem[] {
  const { plan, keys } = by.reading
  return plan.signs.map((a): SignItem => {
    let signed: Signed | null = null
    // this browser's own copies: another tab keeps what it sent there at once
    const mustHold = (): void => {
      if (!by.still() || !isKnown(by, a, keptNumber(by.anchor, a.kind, a.homes[0] ?? "", keys))) throw new RunStopped(CHANGED_TEXT)
    }
    return {
      id: a.id, what: isWhole(a.kind) ? a.label : `${a.label}: ${a.homes[0]}`, lines: [], on: true, until: a.record.until, seen: a.id,
      sign: async () => {
        if (signed === null) {
          mustHold()
          const iat = Math.max(nowSec(), a.record.iat + 1)
          if (a.record.until <= iat) throw new RunStopped(CHANGED_TEXT) // it ended while the dialog stood open
          // nothing is awaited before the gesture: the browser asks for the passkey only right after a click
          signed = { raw: await signedAgain(a.kind, a.record, { signerKey: by.signer.credential_id, now: iat, rp: by.rp }), iat }
        }
        const ready = signed
        await alone(by.anchor, async () => {
          mustHold() // a dialog that was closed while it waited reads nothing
          const now = await mustStillHold(by)
          mustHold()
          by.sent.set(a.id, ready.iat)
          await (isWhole(a.kind) ? sendWhole : sendHome)(by, a, ready, now)
        }).catch((e: unknown) => { throw stopping(e) })
        return a.record.until
      },
    }
  })
}

/** Where a whole setting goes. A refusal counts in every home but a halted one and one known to have no agent of the
 * person's where the login is known not to write without one (a login service before 0.134.0, `waitsIn`): a record that
 * waits in a home for an agent would end with the key too (#1902), and so would one in a home without an agent where
 * the login's right is not known (`mustTake`, the rule of the page's Save too). */
function targetsOfReading({ data, mine }: Judged, anchor: string): Targets {
  const { required, other, gone } = targetsFor(data, mine.agents, anchor)
  const all = [...required, ...other]
  const must = (home: string): boolean => mustTake(data, mine, home)
  return { required: all.filter(must), other: all.filter((home) => !must(home)), gone }
}
